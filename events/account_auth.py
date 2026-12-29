"""Passwort, zweiter Faktor und Anmeldeart je Konto.

Die Seite ist grundsätzlich passwortlos: Wer will, kann in den Einstellungen
ein Passwort setzen und zusätzlich eine Authenticator-App einrichten. Danach
gilt eine von zwei Anmeldearten (siehe UserProfile.login_mode):

- "both": Anmeldecode per E-Mail oder Passwort (mit zweitem Faktor) - beides
  bleibt möglich.
- "password": nur noch Passwort und zweiter Faktor; Anmeldecodes werden nicht
  mehr verschickt.

Der zweite Faktor gilt für Passwort-Anmeldungen: Der Django-Admin-Login und
die eigene Anmeldemaske setzen die Anmeldung sofort in die Sitzung, die
MFA-Middleware (events.middleware.SecondFactorMiddleware) lässt danach bis zur
Code-Eingabe nur noch die Bestätigungsseite, den Logout und statische Dateien
durch. Anmeldungen per E-Mail-Code gelten als bestätigt: Wer den Code aus dem
eigenen Postfach eingibt, hat den zweiten Faktor bereits erbracht.
"""
import inspect

from allauth.account.authentication import get_authentication_records
from allauth.account.internal.flows.login import record_authentication
from django.core.cache import cache
from django.db import transaction
from django.utils import timezone

from . import totp
from .models import LOGIN_MODE_BOTH, LOGIN_MODE_PASSWORD, UserProfile, safe_get_or_create

# Zähler für falsche Codes: genug Luft für Tippfehler, zu wenig zum Raten.
MAX_SECOND_FACTOR_FAILURES = 8
# Passwort-Anmeldungen je Adresse und IP: bremst das Durchprobieren von
# Passwörtern, ohne eine ganze Familie hinter einem Anschluss auszusperren.
MAX_PASSWORD_LOGIN_FAILURES = 10
FAILURE_WINDOW_SECONDS = 15 * 60

# Sitzungsweg einer Anmeldung mit Veranstaltungs- oder persönlichem Code. Eigene
# Kennung, weil dieser Weg keinen zweiten Faktor ersetzt (siehe
# second_factor_satisfied).
EVENT_CODE_METHOD = "event_code"


def profile_for(user):
    """Profil des Kontos oder None - legt nichts an."""
    if not getattr(user, "is_authenticated", False):
        return None
    return getattr(user, "profile", None)


def ensure_profile(user):
    return safe_get_or_create(UserProfile, user=user)[0]


def login_mode(user):
    profile = profile_for(user)
    return profile.login_mode if profile else LOGIN_MODE_BOTH


def password_login_only(user):
    return login_mode(user) == LOGIN_MODE_PASSWORD


def mfa_active(user):
    profile = profile_for(user)
    return bool(profile and profile.mfa_active)


def code_login_allowed(user):
    """False, wenn das Konto nur noch Passwort und zweiten Faktor zulässt."""
    if user is None:
        return True
    return not password_login_only(user)


# allauth vor 65.20 kennt den Parameter „user“ nicht; dort gehören die Einträge
# ohnehin zur Sitzung. Die Instanzen laufen nicht alle mit derselben Version.
_RECORDS_TAKE_USER = "user" in inspect.signature(get_authentication_records).parameters


def authentication_methods(request, user):
    arguments = (request, user) if _RECORDS_TAKE_USER else (request,)
    return [record.get("method") for record in get_authentication_records(*arguments)]


def second_factor_satisfied(request, user):
    """Wurde in dieser Sitzung ein Faktor erbracht, der als vollständig gilt?

    Das sind der App-Code (``mfa``) und der Anmeldecode per E-Mail (``code``,
    gesetzt von allauth): Er stammt aus dem Postfach der Person, also aus einem
    zweiten Kanal. Der Veranstaltungscode (``event_code``) zählt bewusst nicht
    - er kommt von der Orga, nicht von der Person, und darf einen eingerichteten
    zweiten Faktor nicht ersetzen.
    """
    methods = authentication_methods(request, user)
    if "mfa" in methods:
        return True
    return "code" in methods and code_login_allowed(user)


def needs_second_factor(request, user):
    return bool(
        getattr(user, "is_authenticated", False)
        and mfa_active(user)
        and not second_factor_satisfied(request, user)
    )


def record_password_login(request, user):
    record_authentication(request, user, method="password")


def record_event_code_login(request, user):
    """Merkt die Anmeldung mit einem Veranstaltungscode.

    Eigene Methode statt ``code`` (siehe second_factor_satisfied): Der
    persönliche Code und der gemeinsame Veranstaltungscode werden von der Orga
    vergeben und ersetzen keinen zweiten Faktor.
    """
    record_authentication(request, user, method=EVENT_CODE_METHOD)


def record_second_factor(request, user, kind):
    record_authentication(request, user, method="mfa", type=kind)


def _failure_key(user):
    return f"second-factor-failures:{user.pk}"


def failures(user):
    return cache.get(_failure_key(user), 0)


def too_many_failures(user):
    return failures(user) >= MAX_SECOND_FACTOR_FAILURES


def register_failure(user):
    key = _failure_key(user)
    cache.set(key, failures(user) + 1, FAILURE_WINDOW_SECONDS)


def clear_failures(user):
    cache.delete(_failure_key(user))


def _login_failure_key(email, ip):
    return f"password-login-failures:{email.strip().lower()}:{ip}"


def too_many_login_failures(email, ip):
    return cache.get(_login_failure_key(email, ip), 0) >= MAX_PASSWORD_LOGIN_FAILURES


def register_login_failure(email, ip):
    key = _login_failure_key(email, ip)
    cache.set(key, cache.get(key, 0) + 1, FAILURE_WINDOW_SECONDS)


def clear_login_failures(email, ip):
    cache.delete(_login_failure_key(email, ip))


def _totp_step_key(user):
    return f"second-factor-last-step:{user.pk}"


def consume_totp_step(user, step):
    """Jeder App-Code gilt nur einmal.

    Ohne diese Sperre bliebe ein abgefangener oder über die Schulter
    gelesener Code bis zu 90 Sekunden (aktueller Schritt ±1) wiederholt
    gültig. Gemerkt wird der zuletzt angenommene Zeitschritt; dieser und
    alle früheren werden danach abgelehnt.
    """
    key = _totp_step_key(user)
    last = cache.get(key)
    if last is not None and step <= last:
        return False
    cache.set(key, step, (2 * totp.WINDOW + 2) * totp.PERIOD)
    return True


def check_second_factor(user, raw_code):
    """Prüft Code oder Wiederherstellungscode.

    Liefert "totp", "recovery" oder None. Ein verbrauchter
    Wiederherstellungscode wird sofort aus dem Profil entfernt - die Zeile
    wird dabei gesperrt, damit derselbe Code bei zwei fast gleichzeitigen
    Anfragen nicht zweimal zählt.
    """
    profile = profile_for(user)
    if not profile or not profile.mfa_active:
        return None
    entered = totp.normalize(raw_code)
    if not entered:
        return None
    step = totp.matching_step(profile.totp_secret, entered)
    if step is not None:
        return "totp" if consume_totp_step(user, step) else None
    with transaction.atomic():
        locked = UserProfile.objects.select_for_update().filter(pk=profile.pk).first()
        if locked is None:
            return None
        index = totp.match_recovery_code(locked.recovery_codes, entered)
        if index is None:
            return None
        remaining = list(locked.recovery_codes)
        del remaining[index]
        UserProfile.objects.filter(pk=locked.pk).update(recovery_codes=remaining)
    profile.recovery_codes = remaining
    return "recovery"


def enable_second_factor(user, secret):
    """Übernimmt ein bestätigtes Geheimnis und erzeugt Wiederherstellungscodes."""
    profile = ensure_profile(user)
    codes = totp.new_recovery_codes()
    profile.totp_secret = secret
    profile.totp_confirmed_at = timezone.now()
    profile.recovery_codes = [totp.hash_recovery_code(code) for code in codes]
    profile.save(update_fields=["totp_secret", "totp_confirmed_at", "recovery_codes"])
    return codes


def disable_second_factor(user):
    profile = ensure_profile(user)
    profile.totp_secret = ""
    profile.totp_confirmed_at = None
    profile.recovery_codes = []
    profile.save(update_fields=["totp_secret", "totp_confirmed_at", "recovery_codes"])


def regenerate_recovery_codes(user):
    profile = ensure_profile(user)
    codes = totp.new_recovery_codes()
    profile.recovery_codes = [totp.hash_recovery_code(code) for code in codes]
    profile.save(update_fields=["recovery_codes"])
    return codes


def remaining_recovery_codes(user):
    profile = profile_for(user)
    return len(profile.recovery_codes) if profile else 0


def set_login_mode(user, mode):
    profile = ensure_profile(user)
    profile.login_mode = mode
    profile.save(update_fields=["login_mode"])
    return profile
