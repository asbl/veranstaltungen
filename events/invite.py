"""Einladungslink: öffnet eine Veranstaltung ohne Eintippen des Codes.

Der Link trägt eine signierte Marke, nicht den Veranstaltungscode (von dem ist
nur ein Hashwert gespeichert). Sie steht hinter ``#`` und kommt damit weder in
Server-Protokolle noch zu Linkvorschauen; erst die Seite selbst schickt sie per
POST ab. Ändert die Orga den Code, gilt der Link nicht mehr.

Wer den Link weitergibt, gibt den Zugang weiter - wie beim Code selbst.
"""
import hashlib

from django.core import signing
from django.urls import reverse

SALT = "events.invite"


def password_version(event):
    """Ändert sich das Zugangspasswort, verfallen Freischaltung und Link."""
    return hashlib.sha256(event.access_password_hash.encode()).hexdigest()[:16]


def make_token(event):
    return signing.Signer(salt=SALT).sign_object([event.pk, password_version(event)])


def token_matches(event, token):
    try:
        payload = signing.Signer(salt=SALT).unsign_object(token)
    except (signing.BadSignature, ValueError):
        return False
    return payload == [event.pk, password_version(event)]


def invite_url(request, event):
    path = reverse("events:event_invite", args=[event.pk])
    return f"{request.build_absolute_uri(path)}#{make_token(event)}"
