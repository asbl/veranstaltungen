"""Erkennt aus dem ``next``-Ziel einer Anmeldung die Veranstaltung.

Wer auf einer Veranstaltungsseite auf „Anmelden“ klickt (oder dort eine
Aktion ohne Konto absendet), landet bei ``/accounts/login/?next=...``. Ist die
Veranstaltung auf „Anmeldung nur mit Code, ohne E-Mail“ gestellt, gehört dort
das Code-Formular hin - nicht die Frage nach einer Adresse. Die Auflösung
bleibt absichtlich auf Pfade derselben Seite beschränkt (kein offener
Redirect).
"""
from urllib.parse import urlsplit

from django.core.exceptions import PermissionDenied
from django.urls import Resolver404, resolve
from django.utils.http import url_has_allowed_host_and_scheme

from .models import Event


def event_from_next(request, next_url):
    if not next_url:
        return None
    if not url_has_allowed_host_and_scheme(
        next_url,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        return None
    try:
        match = resolve(urlsplit(next_url).path)
    except (Resolver404, ValueError):
        return None
    kwargs = match.kwargs
    if match.url_name == "event_detail_slug":
        event = Event.objects.filter(slug=kwargs.get("slug", "")).first()
    elif "pk" in kwargs:
        event = Event.objects.filter(pk=kwargs["pk"]).first()
    else:
        event = None
    if event is None or not event.allow_code_login:
        return None
    return event


# Wohin jemand wollte, bevor Zugangspasswort oder Code dazwischenkamen.
TARGET_SESSION_KEY = "event_access_target"


class EventAccessRequired(PermissionDenied):
    """Die Veranstaltung ist in dieser Sitzung noch nicht freigeschaltet."""

    def __init__(self, event):
        super().__init__("Zugang zur Veranstaltung fehlt")
        self.event = event


def remember_target(request, event, path):
    request.session[TARGET_SESSION_KEY] = [event.pk, path]


def take_target(request, event):
    """Gemerktes Ziel dieser Veranstaltung (einmalig) oder deren Seite."""
    stored = request.session.get(TARGET_SESSION_KEY)
    if stored and stored[0] == event.pk:
        del request.session[TARGET_SESSION_KEY]
        return stored[1]
    return event.get_absolute_url()
