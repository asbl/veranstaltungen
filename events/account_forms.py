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
from django.contrib.auth.hashers import make_password
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.mail import send_mail
from django.template.loader import render_to_string
from django.utils import timezone

from .account_auth import (
    check_second_factor,
    clear_login_failures,
    code_login_allowed,
    password_login_only,
    register_login_failure,
    too_many_login_failures,
)
from .models import LOGIN_MODE_CHOICES, Event, SiteSettings, is_known_person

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
ASK_NAME_SESSION_KEY = "ask_display_name"
REMEMBER_LABEL = "30 Tage auf diesem Gerät eingeloggt bleiben"
# Beim Code per E-Mail vorausgewählt: Sonst braucht man nach jedem Schließen des
# Browsers eine neue Mail.
REMEMBER_PRESELECTED_LABEL = f"{REMEMBER_LABEL} (auf fremden Geräten abwählen)"


def _event_code_field():
    return forms.CharField(
        label="Veranstaltungscode (nur beim ersten Mal)",
        required=False,
        # Bewusst kein Passwortfeld: Browser speichern sonst den Veranstaltungscode
        # als Passwort des Kontos und bieten ihn bei der Passwort-Anmeldung an.
        widget=forms.TextInput(attrs={"autocomplete": "off", "autocapitalize": "none", "spellcheck": "false"}),
    )


def _drop_event_code_if_unlocked(form, request):
    """Wer in dieser Sitzung schon eine Veranstaltung freigeschaltet hat, wird
    nicht noch einmal nach ihrem Code gefragt (siehe _has_event_code)."""
    if request is not None and _has_event_code(request, ""):
        del form.fields["event_code"]


def _remember_field(preselected=False):
    return forms.BooleanField(
        label=REMEMBER_PRESELECTED_LABEL if preselected else REMEMBER_LABEL,
        required=False, initial=preselected,
    )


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
    Eintrag bleibt unbestätigt, bis der zugeschickte Code eingegeben wurde.
    allauth findet das Konto nur über diese Adresse (Kontoadresse oder
    vorhandener Eintrag), daher braucht es keine weitere Prüfung."""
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


def notify_password_login_only(user, email):
    """Statt eines Anmeldecodes eine kurze Erklärung schicken.

    Konten mit der Anmeldeart „nur Passwort“ bekommen keinen Code. Damit die
    Person nicht im Nichts landet, geht an dieselbe Adresse eine Mail mit dem
    Weg zur Passwort-Anmeldung. Für Fremde ist das kein Hinweis auf ein Konto:
    Die Mail landet ausschließlich im Postfach der eingetragenen Adresse.
    """
    if not code_login_allowed(user):
        send_mail(
            subject=f"Anmeldung bei {settings.SITE_DOMAIN} nur mit Passwort",
            message=render_to_string(
                "account/email/password_login_only_message.txt",
                {
                    "email": email,
                    "login_url": f"https://{settings.SITE_DOMAIN}/accounts/anmelden/",
                    "site_name": SiteSettings.load().name,
                },
            ),
            from_email=settings.DEFAULT_FROM_EMAIL,
            recipient_list=[email],
            fail_silently=True,
        )
        logger.info("Anmeldecode an Konto mit Anmeldeart „nur Passwort“ nicht verschickt (pk=%s)", user.pk)
    return not code_login_allowed(user)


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
    remember = _remember_field(preselected=True)
    hp_feld = _honeypot_field()

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        _drop_event_code_if_unlocked(self, context.request)

    def clean_email(self):
        _reject_bots(self.data)
        email = super().clean_email()
        if not email:
            return email
        if self._user and notify_password_login_only(self._user, email):
            # Konto will nur Passwort und zweiten Faktor: kein Code, kein Login.
            self._user = None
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

    remember = _remember_field(preselected=True)

    def clean(self):
        cleaned = super().clean()
        context.request.session[REMEMBER_SESSION_KEY] = bool(cleaned.get("remember"))
        return cleaned

    def clean_email(self):
        email = super().clean_email()
        if email and getattr(self, "_user", None):
            if notify_password_login_only(self._user, email):
                self._user = None
            elif not is_known_person(self._user):
                # Konto existiert, ist aber keine bekannte Person: neutral bleiben
                # und keinen Code verschicken (die View antwortet identisch).
                self._user = None
            else:
                _ensure_email_address(self._user, email)
        return email


def initiate_login_code(request, user, email):
    """Startet den Login-Code-Flow von allauth für eine bekannte Person - wie
    es allauths RequestLoginCodeView.form_valid tut: verschickt den Code per
    E-Mail und hinterlegt die laufende Anmeldung in der Session, sodass die
    Bestätigungsseite von allauth (account_confirm_login_code) ihn abfragt
    und danach zur zurücklegenden „next“-URL (der Veranstaltung) leitet.
    Kapselt allauth-Interna bewusst an einer Stelle."""
    if notify_password_login_only(user, email):
        return False
    LoginCodeVerificationProcess.initiate(request=request, user=user, email=email)
    return True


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
        self.fields["remember"].label = REMEMBER_PRESELECTED_LABEL
        self.fields["remember"].initial = True
        self.order_fields(["login", "event_code", "remember"])
        _drop_event_code_if_unlocked(self, getattr(self, "request", None) or context.request)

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
    prune_unconfirmed_accounts-Management-Command).

    Gelöscht wird nur, was sich nie angemeldet hat und mit keiner
    Veranstaltung verbunden ist (siehe _is_invited). Im Django-Admin
    angelegte oder geänderte Konten tragen oft schon Anmeldungen, ohne dass
    ihre Adresse bestätigt ist - sie bleiben erhalten.
    Gibt die Anzahl der gelöschten Konten zurück."""
    cutoff = timezone.now() - timedelta(days=days)
    candidates = (
        get_user_model()
        .objects.filter(date_joined__lt=cutoff, last_login__isnull=True, is_staff=False, is_superuser=False)
        .exclude(pk__in=EmailAddress.objects.filter(verified=True).values("user_id"))
    )
    doomed = [user.pk for user in candidates if not _is_invited(user)]
    get_user_model().objects.filter(pk__in=doomed).delete()
    return len(doomed)


def _client_ip(request):
    if request is None:
        return "unknown"
    try:
        return get_adapter(request).get_client_ip(request)
    except Exception:  # kein X-Forwarded-For, kein REMOTE_ADDR (z. B. im Test)
        return "unknown"


class PasswordLoginForm(forms.Form):
    """Anmeldung mit E-Mail-Adresse und Passwort.

    Ersetzt für Konten mit Passwort die Anmeldung per E-Mail-Code nicht,
    sondern ergänzt sie (siehe UserProfile.login_mode). Der zweite Faktor
    wird nicht hier, sondern auf der Folgeseite abgefragt - so bleibt der
    Ablauf derselbe, wenn jemand über den Django-Admin hereinkommt.
    """

    login = forms.EmailField(label="E-Mail-Adresse")
    password = forms.CharField(
        label="Passwort", widget=forms.PasswordInput(attrs={"autocomplete": "current-password"})
    )
    remember = _remember_field()
    hp_feld = _honeypot_field()

    def __init__(self, *args, request=None, **kwargs):
        self.request = request
        self.user = None
        super().__init__(*args, **kwargs)

    def clean(self):
        cleaned = super().clean()
        _reject_bots(self.data)
        email = (cleaned.get("login") or "").strip()
        password = cleaned.get("password") or ""
        if not email or not password:
            return cleaned
        ip = _client_ip(self.request)
        if too_many_login_failures(email, ip):
            raise forms.ValidationError(
                "Zu viele Fehlversuche. Bitte warte 15 Minuten und versuche es dann erneut."
            )
        user = self._find_user(email, password)
        if user is None:
            register_login_failure(email, ip)
            raise forms.ValidationError("E-Mail-Adresse oder Passwort ist falsch.")
        clear_login_failures(email, ip)
        self.user = user
        if self.request is not None:
            self.request.session[REMEMBER_SESSION_KEY] = bool(cleaned.get("remember"))
        return cleaned

    @staticmethod
    def _find_user(email, password):
        users = [
            user
            for user in filter_users_by_email(email, is_active=True, prefer_verified=True)
            if user.has_usable_password()
        ]
        if not users:
            # Gleiche Rechenzeit wie bei einem echten Vergleich, damit die
            # Antwortzeit nicht verrät, ob es zur Adresse ein Konto mit
            # Passwort gibt (wie Djangos ModelBackend).
            make_password(password)
            return None
        for user in users:
            if user.check_password(password):
                return user
        return None


class SecondFactorCodeForm(forms.Form):
    """Code aus der Authenticator-App oder ein Wiederherstellungscode."""

    code = forms.CharField(
        label="Code",
        max_length=32,
        widget=forms.TextInput(
            attrs={"autocomplete": "one-time-code", "inputmode": "text", "autofocus": True}
        ),
    )


class PasswordChangeForm(forms.Form):
    """Passwort setzen oder ändern.

    Ein vorhandenes Passwort muss zum Ändern bekannt sein - sonst könnte eine
    fremde Person mit einer offenen Sitzung das Konto übernehmen.
    """

    old_password = forms.CharField(
        label="Aktuelles Passwort",
        required=False,
        widget=forms.PasswordInput(attrs={"autocomplete": "current-password"}),
    )
    new_password1 = forms.CharField(
        label="Neues Passwort", widget=forms.PasswordInput(attrs={"autocomplete": "new-password"})
    )
    new_password2 = forms.CharField(
        label="Neues Passwort wiederholen",
        widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}),
    )

    def __init__(self, *args, user=None, **kwargs):
        self.user = user
        super().__init__(*args, **kwargs)
        self.fields["old_password"].required = bool(user and user.has_usable_password())

    def clean_old_password(self):
        old_password = self.cleaned_data.get("old_password") or ""
        if not self.fields["old_password"].required:
            return old_password
        if not self.user.check_password(old_password):
            raise forms.ValidationError("Das aktuelle Passwort ist falsch.")
        return old_password

    def clean(self):
        cleaned = super().clean()
        first = cleaned.get("new_password1")
        second = cleaned.get("new_password2")
        if not first or not second:
            return cleaned
        if first != second:
            self.add_error("new_password2", "Die beiden Passwörter stimmen nicht überein.")
            return cleaned
        try:
            validate_password(first, self.user)
        except ValidationError as error:
            for message in error.messages:
                self.add_error("new_password1", message)
        return cleaned


class SecondFactorDisableForm(forms.Form):
    password = forms.CharField(
        label="Aktuelles Passwort",
        required=False,
        widget=forms.PasswordInput(attrs={"autocomplete": "current-password"}),
    )

    def __init__(self, *args, user=None, **kwargs):
        self.user = user
        super().__init__(*args, **kwargs)
        self.fields["password"].required = bool(user and user.has_usable_password())

    def clean_password(self):
        password = self.cleaned_data.get("password") or ""
        if self.fields["password"].required and not self.user.check_password(password):
            raise forms.ValidationError("Das aktuelle Passwort ist falsch.")
        return password


class LoginModeForm(forms.Form):
    login_mode = forms.ChoiceField(
        label="Anmeldeart",
        choices=LOGIN_MODE_CHOICES,
        widget=forms.RadioSelect,
    )

    def __init__(self, *args, user=None, **kwargs):
        self.user = user
        super().__init__(*args, **kwargs)

    def clean_login_mode(self):
        mode = self.cleaned_data["login_mode"]
        if mode == "password" and not (self.user and self.user.has_usable_password()):
            raise forms.ValidationError(
                "Diese Anmeldeart braucht ein Passwort. Bitte setze zuerst weiter oben eines."
            )
        return mode
