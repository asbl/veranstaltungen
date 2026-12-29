from django.contrib import admin
from django.contrib import messages
from django.shortcuts import redirect
from django.urls import include, path

from events import account_views


def _passwordless_notice(request, *args, **kwargs):
    """Diese App kennt keine Passwörter (Login per E-Mail-Code) - die
    entsprechenden allauth-Routen (Reset/Ändern/Setzen) werden hier
    abgefangen, bevor sie allauth erreichen, damit niemand in eine
    funktionslose Sackgasse läuft."""
    messages.info(request, "Diese Seite ist passwortlos: Melde dich einfach mit deiner E-Mail-Adresse an.")
    return redirect("account_login")


def _signup_via_login_code(request, *args, **kwargs):
    """Registrierung läuft über denselben Anmeldecode wie der Login (siehe
    events.account_forms) - eine separate Signup-Seite mit eigenem
    Bestätigungslink würde wieder zwei getrennte Schritte (Link bestätigen,
    danach erneut Code anfordern) einführen, statt in einem Schritt
    anzulegen, zu bestätigen und einzuloggen."""
    messages.info(request, "Diese Seite ist passwortlos: Gib deine E-Mail-Adresse ein, beim ersten Mal zusammen mit deinem Veranstaltungscode.")
    return redirect("account_login")


urlpatterns = [
    path("admin/", admin.site.urls),
    # Anmeldung mit Passwort und zweitem Faktor, dazu die Kontoeinstellungen.
    # Müssen vor dem allauth-Include stehen, damit sie nicht dort landen.
    path("accounts/anmelden/", account_views.password_login, name="account_password_login"),
    path("accounts/2fa/", account_views.second_factor_verify, name="account_second_factor"),
    path("konto/", account_views.account_settings, name="account_settings"),
    path("konto/name/", account_views.display_name, name="account_display_name"),
    path("accounts/password/reset/", _passwordless_notice),
    path("accounts/password/change/", _passwordless_notice),
    path("accounts/password/set/", _passwordless_notice),
    path("accounts/signup/", _signup_via_login_code),
    path("accounts/", include("allauth.urls")),
    path("", include("events.urls")),
]
