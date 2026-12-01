import logging
from datetime import timedelta

from allauth.account.adapter import get_adapter
from allauth.account.forms import LoginForm, RequestLoginCodeForm
from allauth.account.internal.flows.login_by_code import LoginCodeVerificationProcess
from allauth.account.models import EmailAddress
from allauth.account.utils import filter_users_by_email, setup_user_email
from allauth.core import context, ratelimit
from django import forms
from django.conf import settings
from django.contrib.auth import get_user_model
from django.utils import timezone

from .models import Event, is_known_person

logger = logging.getLogger(__name__)

# Unsichtbares Feld gegen Formular-Bots (per CSS in static/events/css/style.css versteckt).
# Menschen lassen es leer.
HONEYPOT_FIELD = "hp_feld"

SIGNUP_BLOCKED_MESSAGE = (
    "Gerade kann kein neues Konto angelegt werden. Bitte versuche es später "
    "noch einmal oder wende dich an das Orga-Team."
)


# Neue Anmeldungen nur auf Einladung: Wer noch zu keiner Veranstaltung gehört,
# braucht den Code (Zugangspasswort) einer Veranstaltung.
REMEMBER_SESSION_KEY = "remember_30_days"
REMEMBER_LABEL = "30 Tage auf diesem Gerät angemeldet bleiben"


def _event_code_field():
    return forms.CharField(
        label="Veranstaltungscode (nur bei der ersten Anmeldung)",
        required=False,
        widget=forms.PasswordInput(attrs={"autocomplete": "off"}),
    )


def _remember_field():
    return forms.BooleanField(label=REMEMBER_LABEL, required=False)


def _is_invited(user):
    """Admins und alle, die schon mit einer Veranstaltung zu tun hatten."""
    return (
        user.is_staff
        or user.attendances.exists()
        or user.declines.exists()
        or user.event_visits.exists()
        or user.editor_of_events.exists()
        or user.created_events.exists()
    )


def _has_event_code(request, code):
    """True, wenn jetzt ein gültiger Veranstaltungscode eingegeben wurde oder
    die Sitzung schon eine Veranstaltung damit freigeschaltet hat."""
    from .views import grant_event_access, has_unlocked_event  # Zirkelimport

    events = Event.objects.exclude(access_password_hash="")
    if not code:
        return any(has_unlocked_event(request, event) for event in events)
    if not ratelimit.consume(request, action="event_code"):
        raise forms.ValidationError("Zu viele Versuche. Bitte versuche es später erneut.")
    matches = [event for event in events if event.check_access_password(code)]
    if not matches:
        raise forms.ValidationError("Dieser Veranstaltungscode ist falsch.")
    for event in matches:
        grant_event_access(request, event)
    return True


def _ensure_email_address(user, email):
    """Konten aus createsuperuser oder dem Django-Admin haben keinen
    EmailAddress-Eintrag. Ohne ihn kann allauth die Adresse beim Eingeben des
    Codes nicht bestätigen und verlangt zusätzlich den Bestätigungslink. Der
    Eintrag bleibt unbestätigt, bis der zugeschickte Code eingegeben wurde."""
    if user.email.lower() != email.lower():
        return
    EmailAddress.objects.get_or_create(
        user=user,
        email=email.lower(),
        defaults={"primary": not EmailAddress.objects.filter(user=user, primary=True).exists()},
    )


def _honeypot_field():
    return forms.CharField(
        label="Bitte leer lassen",
        required=False,
        widget=forms.TextInput(attrs={"class": "hp-feld", "tabindex": "-1", "autocomplete": "off"}),
    )


def _reject_bots(data):
    if data.get(HONEYPOT_FIELD):
        logger.info("Anmeldeformular: Bot am Honeypot abgewiesen")
        raise forms.ValidationError(SIGNUP_BLOCKED_MESSAGE)


def _unconfirmed_signups_since(delta):
    return (
        get_user_model()
        .objects.filter(date_joined__gte=timezone.now() - delta, is_staff=False)
        .exclude(pk__in=EmailAddress.objects.filter(verified=True).values("user_id"))
        .count()
    )


def _check_signup_limits(request):
    """Jedes neue Konto bedeutet eine Mail an eine beliebige, ungeprüfte
    Adresse. Deshalb begrenzt: je IP (ACCOUNT_RATE_LIMITS["auto_signup"]) und
    insgesamt über die noch unbestätigten Konten (auch gegen verteilte Bots).
    Bestätigte Konten zählen nicht mit."""
    if not ratelimit.consume(request, action="auto_signup"):
        raise forms.ValidationError(SIGNUP_BLOCKED_MESSAGE)
    if (
        _unconfirmed_signups_since(timedelta(hours=1)) >= settings.SIGNUP_MAX_UNCONFIRMED_PER_HOUR
        or _unconfirmed_signups_since(timedelta(days=1)) >= settings.SIGNUP_MAX_UNCONFIRMED_PER_DAY
    ):
        logger.warning("Anmeldeformular: Obergrenze unbestätigter Neukonten erreicht, keine Mail verschickt")
        raise forms.ValidationError(SIGNUP_BLOCKED_MESSAGE)


class _AutoSignupData:
    """Stellt nur das bereit, was adapter.save_user() aus einem echten
    Signup-Formular ausliest (siehe allauth BaseSignupForm.save)."""

    def __init__(self, email):
        self.cleaned_data = {"email": email}
        self._has_phone_field = False


class RequestLoginCodeOrSignupForm(RequestLoginCodeForm):
    """Fordert jemand einen Anmeldecode für eine E-Mail-Adresse ohne Konto an,
    wird das Konto hier sofort mit angelegt statt nur eine separate
    Registrierungs-Mail zu verschicken. Ein einziger Code registriert,
    bestätigt die Adresse und loggt ein - ohne den Umweg "erst registrieren,
    dann noch einmal Code anfordern".
    """

    event_code = _event_code_field()
    remember = _remember_field()
    hp_feld = _honeypot_field()

    def clean_email(self):
        _reject_bots(self.data)
        email = super().clean_email()
        if not email:
            return email
        if self._user and _is_invited(self._user):
            _ensure_email_address(self._user, email)
            return email
        if not _has_event_code(context.request, self.data.get("event_code", "").strip()):
            # Nicht eingeladen: kein Konto, keine Mail, gleiche Antwort wie sonst.
            self._user = None
        elif not self._user:
            _check_signup_limits(context.request)
            self._user = self._get_or_create_user(email)
        else:
            _ensure_email_address(self._user, email)
        return email

    def clean(self):
        cleaned = super().clean()
        context.request.session[REMEMBER_SESSION_KEY] = bool(cleaned.get("remember"))
        return cleaned

    def _get_or_create_user(self, email):
        """User.email/EmailAddress.email sind nicht DB-unique (ACCOUNT_UNIQUE_EMAIL
        prüft nur das hier umgangene normale Signup-Formular) - zwei fast
        gleichzeitige Anfragen für dieselbe neue Adresse könnten also sonst zwei
        Konten anlegen. Deshalb wird nach dem Anlegen erneut nachgeschaut:
        Existieren jetzt mehrere Konten für die Adresse, gewinnt deterministisch
        das zuerst angelegte (kleinste pk) und alle anderen - die zwangsläufig
        ebenfalls gerade erst und ohne bestätigte Mail angelegt wurden, tragen
        also garantiert noch keine Daten - werden sofort wieder gelöscht."""
        request = context.request
        adapter = get_adapter()
        user = adapter.new_user(request)
        adapter.save_user(request, user, _AutoSignupData(email))
        setup_user_email(request, user, [])
        candidates = filter_users_by_email(email, is_active=True, prefer_verified=True)
        survivor = min(candidates, key=lambda u: u.pk) if candidates else user
        for candidate in candidates:
            if candidate.pk != survivor.pk:
                candidate.delete()
        return survivor


class EventAccessLoginCodeForm(RequestLoginCodeForm):
    """Anmeldecode-Anfrage am Zugang einer passwortgeschützten Veranstaltung.

    Anders als beim normalen Login (RequestLoginCodeOrSignupForm) werden hier
    keine Konten für unbekannte Adressen angelegt und es wird nur für
    „bekannte Personen“ (Teilnahme an einer beendeten Veranstaltung, siehe
    is_known_person) tatsächlich ein Code verschickt. Die Antwort fällt für
    alle Adressen identisch aus, damit sich Teilnehmende nicht aufzählen
    lassen (siehe ACCOUNT_PREVENT_ENUMERATION); übernimmt zusätzlich allauths
    Rate-Limit für Code-Anfragen („request_login_code“ je E-Mail und IP)."""

    remember = _remember_field()

    def clean(self):
        cleaned = super().clean()
        context.request.session[REMEMBER_SESSION_KEY] = bool(cleaned.get("remember"))
        return cleaned

    def clean_email(self):
        email = super().clean_email()
        if email and getattr(self, "_user", None) and not is_known_person(self._user):
            # Konto existiert, ist aber keine bekannte Person: neutral bleiben
            # und keinen Code verschicken (die View antwortet identisch).
            self._user = None
        elif email and getattr(self, "_user", None):
            _ensure_email_address(self._user, email)
        return email


def initiate_login_code(request, user, email):
    """Startet den Login-Code-Flow von allauth für eine bekannte Person - wie
    es allauths RequestLoginCodeView.form_valid tut: verschickt den Code per
    E-Mail und hinterlegt die laufende Anmeldung in der Session, sodass die
    Bestätigungsseite von allauth (account_confirm_login_code) ihn abfragt
    und danach zur zurücklegenden „next“-URL (der Veranstaltung) leitet.
    Kapselt allauth-Interna bewusst an einer Stelle."""
    LoginCodeVerificationProcess.initiate(request=request, user=user, email=email)


class LoginOrSignupForm(LoginForm):
    """Ohne Passwortfeld (siehe ACCOUNT_SIGNUP_FIELDS) läuft das normale
    "Anmelden"-Formular auf der Login-Seite intern selbst über eine
    Login-Code-Anfrage (LoginForm._clean_without_password in allauth).
    Dabei verwendet allauth aber fest sein eigenes RequestLoginCodeForm statt
    des über ACCOUNT_FORMS registrierten - hier wird das nachgeholt, damit
    auch der Haupt-Login-Button (nicht nur "Anmeldecode senden") unbekannte
    E-Mail-Adressen direkt registriert statt in die alte Sackgasse zu laufen.
    """

    event_code = _event_code_field()
    hp_feld = _honeypot_field()

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["remember"].label = REMEMBER_LABEL
        self.order_fields(["login", "event_code", "remember"])

    def _clean_without_password(self, email, phone):
        data = {name: self.data.get(name, "") for name in (HONEYPOT_FIELD, "event_code", "remember")}
        if email:
            data["email"] = email
        if phone:
            data["phone"] = phone
        if not (email or phone):
            self.add_error("login", get_adapter().validation_error("invalid_login"))
        else:
            form = RequestLoginCodeOrSignupForm(data)
            if not form.is_valid():
                for field in ["phone", "email"]:
                    errors = form.errors.get(field) or []
                    for error in errors:
                        self.add_error("login", error)
            else:
                self.user = form._user
        return self.cleaned_data


def prune_unconfirmed_accounts(days=7):
    """Löscht Konten, die RequestLoginCodeOrSignupForm beim Anfordern eines
    Anmeldecodes für eine unbekannte Adresse automatisch angelegt hat, bei
    denen aber nie der zugeschickte Code eingegeben wurde (siehe
    prune_unconfirmed_accounts-Management-Command). Ohne bestätigte
    E-Mail-Adresse konnte sich so ein Konto nie einloggen und hat daher
    garantiert keine Daten angelegt - das Löschen ist also unbedenklich.
    Gibt die Anzahl der gelöschten Konten zurück."""
    cutoff = timezone.now() - timedelta(days=days)
    candidates = (
        get_user_model()
        .objects.filter(date_joined__lt=cutoff, is_staff=False, is_superuser=False)
        .exclude(pk__in=EmailAddress.objects.filter(verified=True).values("user_id"))
    )
    count = candidates.count()
    candidates.delete()
    return count
