import logging
from urllib.parse import urlencode

from django.conf import settings
from django.contrib import messages
from django.shortcuts import redirect
from django.urls import reverse

from events import account_auth
from events.account_forms import ASK_NAME_SESSION_KEY
from events.app_log import request_info

audit_logger = logging.getLogger("events.audit")


class RequestAuditMiddleware:
    """Protokolliert jede Formular-Absendung und jede Fehlerantwort.

    So lässt sich später nachvollziehen, ob z. B. eine Dienst-Eintragung
    beim Server angekommen ist und was die Person als Antwort bekam.
    404 wird nur bei angemeldeten Personen protokolliert (sonst Bot-Rauschen).
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        status = response.status_code
        # Noch nicht vom MessageMiddleware weggeschrieben, weil es weiter außen sitzt.
        queued = getattr(getattr(request, "_messages", None), "_queued_messages", [])
        user_errors = [str(message) for message in queued if message.level >= messages.ERROR]
        info = request_info(request)

        if status == 404 and not info["user"]:
            return response
        if status >= 500:
            level, text = logging.ERROR, "Serverfehler"
        elif status >= 400:
            level, text = logging.WARNING, "Anfrage abgelehnt"
        elif user_errors:
            level, text = logging.WARNING, "Fehlermeldung angezeigt"
        elif request.method == "POST":
            level, text = logging.INFO, "Absendung verarbeitet"
        else:
            return response

        info["status"] = status
        if response.get("Location"):
            info["location"] = response["Location"][:500]
        if user_errors:
            info["user_messages"] = user_errors
        reason = getattr(response, "reason_phrase", "")
        audit_logger.log(level, "%s: %s %s", text, status, reason, extra={"audit": info})
        return response


class SecondFactorMiddleware:
    """Hält Konten mit zweitem Faktor bis zur Code-Eingabe an der kurzen Leine.

    Die Anmeldung mit Passwort (eigene Maske und Django-Admin) landet sofort in
    der Sitzung; erst die Bestätigung auf /accounts/2fa/ schaltet den Rest der
    Seite frei. Damit gilt der zweite Faktor unabhängig davon, über welche
    Anmeldemaske jemand hereinkommt - auch /admin/ prüft ihn.

    Ausgenommen sind nur die Bestätigungsseite selbst, der Logout (sonst käme
    niemand aus einer Sitzung mit verlorenem Gerät heraus) und statische
    Dateien. Anmeldungen per E-Mail-Code gelten als bestätigt, weil der Code
    bereits aus dem eigenen Postfach stammt (siehe events/account_auth.py).
    """

    VERIFY_URL_NAME = "account_second_factor"
    # Pfade statt URL-Namen: Während die Middleware läuft, hat Django den
    # Resolver noch nicht bemüht (request.resolver_match ist hier None).
    ALLOWED_PATHS = ("/accounts/2fa/", "/accounts/logout/", "/admin/logout/")

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, "user", None)
        if (
            user is not None
            and user.is_authenticated
            and not self._allowed(request)
            and account_auth.needs_second_factor(request, user)
        ):
            target = reverse(self.VERIFY_URL_NAME)
            full_path = request.get_full_path()
            if full_path != target:
                return redirect(f"{target}?{urlencode({'next': full_path})}")
        return self.get_response(request)

    def _allowed(self, request):
        if request.path.startswith(settings.STATIC_URL) or request.path.startswith("/static/"):
            return True
        return request.path.startswith(self.ALLOWED_PATHS)


class CodeLoginRedirectMiddleware:
    """Anmeldung einer Veranstaltung mit „nur mit Code“ bleibt bei der Sache.

    Ohne das landet auch der Anmeldeknopf einer Aktion (``login_required``)
    auf der Adressmaske, obwohl die Veranstaltung die Anmeldung ohne E-Mail
    erlaubt. Der Hinweis ``?email=1`` lässt den E-Mail-Weg bewusst offen.
    """

    URL_NAME = "account_login"

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        match = getattr(request, "resolver_match", None)
        if (
            not match
            or match.url_name != self.URL_NAME
            or request.method != "GET"
            or request.GET.get("email") == "1"
        ):
            return None
        from .login_redirects import event_from_next, remember_target

        next_url = request.GET.get("next", "")
        event = event_from_next(request, next_url)
        if event is None:
            return None
        remember_target(request, event, next_url)
        return redirect(f"{event.get_absolute_url()}#code-login")


class RestartLoginMiddleware:
    """Eine neu abgeschickte Anmeldung ersetzt die offene Code-Anfrage.

    allauth leitet sonst auch eine neue Absendung nur auf die Code-Eingabe um,
    ohne einen Code zu verschicken - etwa nach einem Tippfehler in der Adresse.

    Der bloße Aufruf (GET) verwirft nichts: Wer nach dem Blick ins Postfach
    erneut dem Link zur Anmeldung folgt, landet wieder bei der Code-Eingabe,
    und der zugeschickte Code gilt noch. Neu anfangen geht dort über
    „Andere E-Mail-Adresse verwenden“.
    """

    URL_NAMES = {"account_login", "account_request_login_code"}

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        match = getattr(request, "resolver_match", None)
        if (
            request.method != "POST"
            or not match
            or match.url_name not in self.URL_NAMES
            or request.user.is_authenticated
        ):
            return None
        from allauth.account.internal.stagekit import clear_login, get_pending_stage
        from allauth.account.stages import LoginByCodeStage

        stage = get_pending_stage(request)
        if stage is not None and stage.key == LoginByCodeStage.key:
            clear_login(request)
        return None


class ActionLoginMiddleware:
    """Eine Aktion ohne Konto führt zur sauberen Anmeldeseite.

    Die Knöpfe schicken ihr Formular an ``/accounts/login/?next=...`` (siehe
    action_url). Ohne Umleitung zeigt die Anmeldemaske dafür „Pflichtfeld“-
    Fehler, und die Code-Anmeldung (CodeLoginRedirectMiddleware) greift nicht.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        match = getattr(request, "resolver_match", None)
        if (
            request.method != "POST"
            or not match
            or match.url_name != "account_login"
            or "login" in request.POST
            or "next" not in request.GET
        ):
            return None
        return redirect(request.get_full_path())


class AskDisplayNameMiddleware:
    """Fragt nach der ersten Anmeldung einmal nach dem Anzeigenamen.

    Sonst stünde der aus der E-Mail-Adresse gebildete Benutzername in den
    Listen. Gefragt wird höchstens einmal je Anmeldung, nichts wird gesperrt.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        match = getattr(request, "resolver_match", None)
        # Nur beim Aufruf einer Seite, nicht bei Formularen, Dateien oder Abfragen.
        if (
            request.method != "GET"
            or not request.user.is_authenticated
            or not match
            or match.namespace != "events"
            or "text/html" not in request.headers.get("Accept", "")
            or not request.session.pop(ASK_NAME_SESSION_KEY, False)
        ):
            return None
        return redirect(f"{reverse('account_display_name')}?{urlencode({'next': request.get_full_path()})}")


class EventAccessMiddleware:
    """Statt „403 Forbidden“ zur Zugangsseite der Veranstaltung.

    Wer sich anmeldet und direkt zu einer Aktion weitergeleitet wird, hat das
    Zugangspasswort in dieser Sitzung oft noch nicht eingegeben. Das Ziel wird
    gemerkt und nach der Freischaltung angesteuert. Absendungen (POST) bleiben
    abgelehnt, weil die Eingaben nicht mitgenommen werden könnten.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_exception(self, request, exception):
        from .login_redirects import EventAccessRequired, remember_target

        if not isinstance(exception, EventAccessRequired) or request.method != "GET":
            return None
        remember_target(request, exception.event, request.get_full_path())
        messages.info(request, "Bitte gib zuerst das Zugangspasswort der Veranstaltung ein.")
        return redirect(exception.event.get_absolute_url())
