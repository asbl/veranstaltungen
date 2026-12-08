from django.utils.functional import SimpleLazyObject

from .models import Event, SiteSettings


def site_settings(request):
    """Betreiber-Branding (Name/Logo aus der Datenbank) in allen Templates."""
    return {"site_settings": SiteSettings.load()}


def code_login_events(request):
    """Laufende „nur mit Code“-Veranstaltungen für den Hinweis der Anmeldeseite."""
    return {
        "code_login_events": SimpleLazyObject(
            lambda: [
                event
                for event in Event.objects.filter(allow_code_login=True).prefetch_related("days")
                if not event.is_readonly
            ]
        )
    }
