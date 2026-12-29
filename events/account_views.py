"""Anmeldung mit Passwort, zweiter Faktor und die Kontoeinstellungen.

Diese Views ergänzen den passwortlosen E-Mail-Code-Login von allauth (siehe
events/account_forms.py). Verbindliche Regeln stehen in events/account_auth.py:
Der zweite Faktor gilt für Passwort-Anmeldungen, Anmeldecodes verschickt die
Seite nur an Konten, die beides erlauben.
"""
from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth import login, update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme

from . import account_auth, totp
from .account_forms import (
    LoginModeForm,
    PasswordChangeForm,
    PasswordLoginForm,
    SecondFactorCodeForm,
    SecondFactorDisableForm,
)
from .models import SiteSettings
from .qr import qr_svg

# Noch nicht bestätigtes Geheimnis der Authenticator-App. Es liegt in der
# Sitzung, damit ein zweiter Browser-Tab oder ein Neuladen nichts anfängt.
PENDING_SECRET_KEY = "account_totp_pending_secret"
NEXT_FIELD = "next"


def safe_next(request, default="/"):
    """Nur relative Ziele zulassen - sonst wäre die Weiterleitung nach der
    Anmeldung ein offener Redirect."""
    candidate = request.POST.get(NEXT_FIELD) or request.GET.get(NEXT_FIELD) or ""
    if candidate and url_has_allowed_host_and_scheme(
        candidate, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return candidate
    return default


@login_required
def display_name(request):
    """Einmalige Frage nach dem Namen, unter dem jemand in den Listen steht."""
    next_url = safe_next(request)
    name = ""
    error = ""
    if request.method == "POST":
        name = request.POST.get("display_name", "").strip()[:200]
        if name:
            profile = account_auth.ensure_profile(request.user)
            profile.display_name = name
            profile.save(update_fields=["display_name"])
            return redirect(next_url)
        error = "Bitte gib einen Namen an."
    return render(
        request,
        "events/account_display_name.html",
        {"next_url": next_url, "name": name, "error": error},
    )


def _verify_url(next_url):
    return reverse("account_second_factor") + "?" + urlencode({NEXT_FIELD: next_url})


def password_login(request):
    """Anmeldung mit E-Mail-Adresse und Passwort."""
    next_url = safe_next(request)
    if request.user.is_authenticated and not account_auth.needs_second_factor(request, request.user):
        return redirect(next_url)
    form = PasswordLoginForm(request.POST or None, request=request)
    if request.method == "POST" and form.is_valid():
        user = form.user
        login(request, user, backend="django.contrib.auth.backends.ModelBackend")
        account_auth.record_password_login(request, user)
        if account_auth.mfa_active(user):
            messages.info(
                request,
                "Fast geschafft: Bitte gib jetzt den Code aus deiner Authenticator-App ein.",
            )
            return redirect(_verify_url(next_url))
        return redirect(next_url)
    return render(
        request,
        "events/account_password_login.html",
        {"form": form, "next": next_url},
    )


@login_required
def second_factor_verify(request):
    """Zweiten Faktor abfragen, bevor irgendeine andere Seite erreichbar ist."""
    user = request.user
    next_url = safe_next(request)
    if not account_auth.mfa_active(user) or account_auth.second_factor_satisfied(request, user):
        return redirect(next_url)
    form = SecondFactorCodeForm(request.POST or None)
    blocked = account_auth.too_many_failures(user)
    if request.method == "POST" and not blocked and form.is_valid():
        kind = account_auth.check_second_factor(user, form.cleaned_data["code"])
        if kind:
            account_auth.clear_failures(user)
            account_auth.record_second_factor(request, user, kind)
            if kind == "recovery":
                messages.warning(
                    request,
                    "Der Wiederherstellungscode wurde verbraucht. Lege in den Einstellungen "
                    "neue Codes an, solange du Zugriff auf deine App hast.",
                )
            return redirect(next_url)
        account_auth.register_failure(user)
        blocked = account_auth.too_many_failures(user)
        form.add_error("code", "Dieser Code ist falsch oder abgelaufen.")
    return render(
        request,
        "events/account_second_factor.html",
        {
            "form": form,
            "next": next_url,
            "blocked": blocked,
            "recovery_codes_left": account_auth.remaining_recovery_codes(user),
        },
    )


@login_required
def account_settings(request):
    """Passwort, zweiter Faktor und Anmeldeart verwalten."""
    user = request.user
    profile = account_auth.ensure_profile(user)
    password_form = PasswordChangeForm(user=user)
    disable_form = SecondFactorDisableForm(user=user)
    code_form = SecondFactorCodeForm()
    mode_form = LoginModeForm(user=user, initial={"login_mode": profile.login_mode})
    fresh_recovery_codes = None
    pending_secret = request.session.get(PENDING_SECRET_KEY)

    if request.method == "POST":
        action = request.POST.get("action")
        if action == "password":
            password_form = PasswordChangeForm(request.POST, user=user)
            if password_form.is_valid():
                user.set_password(password_form.cleaned_data["new_password1"])
                user.save(update_fields=["password"])
                # Diese Sitzung bleibt angemeldet, andere Geräte müssen sich neu anmelden.
                update_session_auth_hash(request, user)
                messages.success(
                    request,
                    "Passwort gespeichert. Du kannst dich ab jetzt mit E-Mail-Adresse und Passwort einloggen.",
                )
                return redirect("account_settings")
        elif action == "totp_start":
            if not user.has_usable_password():
                messages.error(request, "Bitte lege zuerst ein Passwort fest, dann den zweiten Faktor.")
                return redirect("account_settings")
            pending_secret = totp.new_secret()
            request.session[PENDING_SECRET_KEY] = pending_secret
        elif action == "totp_confirm":
            code_form = SecondFactorCodeForm(request.POST)
            secret = pending_secret or ""
            if not secret:
                messages.error(request, "Die Einrichtung ist abgelaufen. Bitte beginne noch einmal.")
                return redirect("account_settings")
            if account_auth.too_many_failures(user):
                code_form.add_error("code", "Zu viele Fehlversuche. Bitte warte 15 Minuten.")
            elif code_form.is_valid() and (
                (step := totp.matching_step(secret, code_form.cleaned_data["code"])) is not None
            ):
                account_auth.consume_totp_step(user, step)
                fresh_recovery_codes = account_auth.enable_second_factor(user, secret)
                request.session.pop(PENDING_SECRET_KEY, None)
                pending_secret = None
                account_auth.clear_failures(user)
                account_auth.record_second_factor(request, user, "totp")
                messages.success(
                    request,
                    "Zweiter Faktor eingerichtet. Notiere dir die Wiederherstellungscodes - "
                    "sie werden nur jetzt angezeigt.",
                )
            elif code_form.is_valid():
                account_auth.register_failure(user)
                code_form.add_error("code", "Der Code passt nicht. Bitte prüfe die Uhrzeit deines Geräts.")
        elif action == "totp_cancel":
            request.session.pop(PENDING_SECRET_KEY, None)
            pending_secret = None
        elif action == "totp_disable":
            disable_form = SecondFactorDisableForm(request.POST, user=user)
            if disable_form.is_valid():
                account_auth.disable_second_factor(user)
                request.session.pop(PENDING_SECRET_KEY, None)
                pending_secret = None
                messages.success(request, "Zweiter Faktor entfernt. Anmeldungen brauchen nur noch das Passwort.")
                return redirect("account_settings")
        elif action == "recovery_new":
            if not profile.mfa_active:
                messages.error(request, "Der zweite Faktor ist nicht eingerichtet.")
                return redirect("account_settings")
            fresh_recovery_codes = account_auth.regenerate_recovery_codes(user)
            messages.success(request, "Neue Wiederherstellungscodes erzeugt. Die alten sind ungültig.")
        elif action == "login_mode":
            mode_form = LoginModeForm(request.POST, user=user)
            if mode_form.is_valid():
                account_auth.set_login_mode(user, mode_form.cleaned_data["login_mode"])
                messages.success(request, "Anmeldeart gespeichert.")
                return redirect("account_settings")

    profile = account_auth.ensure_profile(user)
    totp_uri = (
        totp.provisioning_uri(pending_secret, user.email or user.get_username(), SiteSettings.load().name)
        if pending_secret
        else ""
    )
    totp_qr = ""
    if totp_uri:
        try:
            totp_qr = qr_svg(totp_uri, "QR-Code für die Authenticator-App")
        except ValueError:
            # Sehr lange Adressen sprengen den eingebauten Encoder; dann bleibt
            # das Geheimnis zum Abtippen.
            totp_qr = ""
    context = {
        "profile": profile,
        "password_form": password_form,
        "disable_form": disable_form,
        "code_form": code_form,
        "mode_form": mode_form,
        "mfa_active": profile.mfa_active,
        "has_password": user.has_usable_password(),
        "recovery_codes_left": account_auth.remaining_recovery_codes(user),
        "fresh_recovery_codes": fresh_recovery_codes,
        "pending_secret": pending_secret,
        "totp_uri": totp_uri,
        "totp_qr": totp_qr,
    }
    return render(request, "events/account_settings.html", context)
