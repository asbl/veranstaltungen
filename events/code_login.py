"""Anmeldung mit Code statt per E-Mail.

Bei Veranstaltungen mit ``Event.allow_code_login`` führen zwei Wege hinein,
beide ohne Mail und ohne Anmeldecode:

- der gemeinsame Veranstaltungscode: das Zugangspasswort der Veranstaltung.
  Wer ihn eingibt, nennt zusätzlich seinen Namen, bekommt dafür ein Konto
  ohne E-Mail-Adresse und sieht danach einmalig seinen persönlichen Code.
- ein persönlicher Code: von der Orga unter „Zugangscodes“ vergeben, meldet
  dieselbe Person auch auf einem anderen Gerät an.

Gespeichert wird nur der Hashwert (``EventLoginCode.code_hash``). Die Codes
haben 40 Bit Zufall aus einem Alphabet ohne verwechselbare Zeichen; ein
Wörterbuchangriff auf einen gestohlenen Hash ist damit aussichtslos, und -
anders als bei Passwörtern - muss die Prüfung schnell bleiben, weil jede
Eingabe gegen alle Codes der Veranstaltung verglichen wird.
"""
import hashlib
import hmac
import secrets

from django.conf import settings
from django.contrib.auth import get_user_model, login as django_login
from django.utils import timezone

from . import totp
from .account_auth import record_code_login
from .models import EventLoginCode, UserProfile, safe_get_or_create

# Vier Zeichen je Gruppe, zwei Gruppen: „K3M9-QX7P“ lässt sich vorlesen und
# abtippen, ohne dass jemand I, L, O, 0 oder 1 verwechselt (siehe totp.ALPHABET).
CODE_GROUPS = (4, 4)


def generate_code():
    return "-".join(
        "".join(secrets.choice(totp.ALPHABET) for _ in range(size)) for size in CODE_GROUPS
    )


def normalize_code(raw_code):
    return totp.normalize(raw_code or "").upper()


def hash_code(code):
    return hashlib.sha256(normalize_code(code).encode("utf-8")).hexdigest()


def set_code(event, user, created_by=None):
    """Legt einen neuen Code an (ersetzt einen vorhandenen) und gibt ihn zurück.

    Der Klartext verlässt diese Funktion genau einmal - danach ist nur noch
    der Hashwert gespeichert.
    """
    code = generate_code()
    entry, _ = safe_get_or_create(EventLoginCode, event=event, user=user)
    entry.code_hash = hash_code(code)
    entry.created_by = created_by
    # Auch der Zeitpunkt gehört zum neuen Code: Die Übersicht zeigt „vergeben
    # seit“ und darf dabei nicht den alten Code datieren.
    entry.created_at = timezone.now()
    entry.last_used_at = None
    entry.save(update_fields=["code_hash", "created_by", "created_at", "last_used_at"])
    return code


def clear_code(event, user):
    return EventLoginCode.objects.filter(event=event, user=user).delete()


def match_code(event, raw_code):
    """Eintrag zum eingegebenen Code oder None.

    Geprüft wird gegen alle Codes dieser Veranstaltung und ohne frühen
    Abbruch (hmac.compare_digest), damit die Laufzeit nichts über den Code
    verrät.
    """
    if not normalize_code(raw_code):
        return None
    candidate = hash_code(raw_code)
    matched = None
    for entry in EventLoginCode.objects.filter(event=event).select_related("user"):
        if hmac.compare_digest(entry.code_hash, candidate) and matched is None:
            matched = entry
    return matched


def mark_used(entry):
    entry.last_used_at = timezone.now()
    entry.save(update_fields=["last_used_at"])


def _unique_username():
    User = get_user_model()
    while True:
        username = f"code-{secrets.token_hex(4)}"
        if not User.objects.filter(username=username).exists():
            return username


def create_code_account(name):
    """Konto ohne E-Mail-Adresse für eine Person, die mit Code hereinkommt.

    Ohne Adresse gibt es keinen Anmeldecode und keine „Passwort vergessen“-Mail:
    Der persönliche Code (siehe set_code) ist der einzige Weg zurück, die Orga
    kann ihn jederzeit neu erzeugen.
    """
    User = get_user_model()
    user = User.objects.create(username=_unique_username(), email="")
    user.set_unusable_password()
    user.save(update_fields=["password"])
    profile = safe_get_or_create(UserProfile, user=user)[0]
    profile.display_name = (name or "").strip()[:200]
    profile.save(update_fields=["display_name"])
    return user


def login_with_code(request, user):
    """Meldet die Person an und merkt sich den Weg „Code“ in der Sitzung.

    Der Code ersetzt die Mail: Wie beim Anmeldecode per E-Mail gilt der zweite
    Faktor damit als erbracht (siehe events/account_auth.py), und die Sitzung
    bleibt 30 Tage bestehen - Geräte ohne eigenes Postfach sollen nicht bei
    jedem Besuch einen neuen Code brauchen.
    """
    django_login(request, user, backend="django.contrib.auth.backends.ModelBackend")
    record_code_login(request, user, user.email or "")
    request.session.set_expiry(settings.REMEMBER_LOGIN_SECONDS)
