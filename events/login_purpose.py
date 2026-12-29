"""Ein Satz für die Login-Seite: wofür gerade eingeloggt wird.

Abgeleitet aus dem Rücksprungziel ``next``. Nur Pfade dieser Seite zählen.
"""
from urllib.parse import urlsplit

from django.urls import Resolver404, resolve
from django.utils.http import url_has_allowed_host_and_scheme

from .models import Event, PotluckItem

_BY_VIEW = {
    "attendance_rsvp": "um zuzusagen",
    "decline_create": "um abzusagen",
}
# Anker der Einträge (siehe login-return.js)
_BY_ANCHOR = {
    "duty": "um dich für einen Dienst einzutragen",
    "potluck": "um etwas mitzubringen",
    "game": "um bei den Spielen mitzumachen",
    "games": "um bei den Spielen mitzumachen",
    "question": "um bei den Fragen mitzumachen",
    "questions": "um eine Frage zu stellen",
    "idea": "um bei den Ideen mitzumachen",
    "ideas": "um eine Idee einzubringen",
    "slot": "um an einem Angebot teilzunehmen",
}
_FALLBACK = "um mitzumachen"


def login_purpose(request):
    next_url = request.POST.get("next") or request.GET.get("next") or ""
    if not next_url or not url_has_allowed_host_and_scheme(
        next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return ""
    parts = urlsplit(next_url)
    try:
        match = resolve(parts.path)
    except (Resolver404, ValueError):
        return ""
    if match.namespace != "events":
        return ""
    kwargs = match.kwargs
    event = None
    if "slug" in kwargs:
        event = Event.objects.filter(slug=kwargs["slug"]).first()
    elif "pk" in kwargs:
        event = Event.objects.filter(pk=kwargs["pk"]).first()
    elif "item_id" in kwargs and match.url_name.startswith("potluck_"):
        item = PotluckItem.objects.select_related("event").filter(pk=kwargs["item_id"]).first()
        event = item.event if item else None
    if event is None:
        return ""
    reason = (
        _BY_VIEW.get(match.url_name)
        or _BY_ANCHOR.get(parts.fragment.split("-")[0])
        or ("um etwas mitzubringen" if match.url_name.startswith("potluck_") else _FALLBACK)
    )
    return f"Du loggst dich ein, {reason} – bei „{event.title}“."
