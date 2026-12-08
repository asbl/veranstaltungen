"""Befunde aus dem Durchspielen beider Anmeldewege (08.12.2026)."""
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from . import code_login
from .models import Event, EventDay


@override_settings(
    SECURE_SSL_REDIRECT=False,
    STORAGES={
        "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    },
)
class LoginWalkthroughTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def _event(self, **fields):
        event = Event(title="Fest", **fields)
        event.set_access_password("geheim")
        event.save()
        EventDay.objects.create(event=event, date=timezone.localdate() + timedelta(days=30))
        return event

    def _user(self):
        return get_user_model().objects.create_user("gast", "gast@example.org")

    def test_action_without_access_leads_to_the_password_and_back(self):
        event = self._event()
        self.client.force_login(self._user())
        action = reverse("events:attendance_rsvp", args=[event.pk])
        response = self.client.get(action)
        self.assertRedirects(response, event.get_absolute_url(), fetch_redirect_response=False)
        response = self.client.post(event.get_absolute_url(), {"access_password": "geheim"})
        self.assertRedirects(response, action)

    def test_post_without_access_shows_a_readable_page(self):
        event = self._event()
        self.client.force_login(self._user())
        response = self.client.post(reverse("events:attendance_rsvp", args=[event.pk]))
        self.assertContains(response, "Das geht hier gerade nicht", status_code=403)

    def test_header_login_returns_to_the_event(self):
        event = self._event()
        response = self.client.get(event.get_absolute_url())
        self.assertContains(response, f'href="/accounts/login/?next={event.get_absolute_url()}"')

    def test_code_login_returns_to_the_requested_action(self):
        event = self._event(allow_code_login=True)
        code = code_login.set_code(event, self._user())
        action = reverse("events:attendance_rsvp", args=[event.pk])
        self.client.get(reverse("account_login"), {"next": action})
        response = self.client.post(reverse("events:event_code_login", args=[event.pk]), {"code": code})
        self.assertRedirects(response, action)

    def test_code_form_comes_first_and_password_does_not_steal_focus(self):
        event = self._event(allow_code_login=True)
        html = self.client.get(event.get_absolute_url()).content.decode()
        self.assertLess(html.index('id="code-login"'), html.index('id="access_password"'))
        self.assertNotIn("autofocus", html)

    def test_login_page_links_code_events_only_when_there_are_any(self):
        self.assertNotContains(self.client.get(reverse("account_login")), "Ohne E-Mail-Adresse")
        event = self._event(allow_code_login=True)
        self.assertContains(self.client.get(reverse("account_login")), f"{event.get_absolute_url()}#code-login")

    def test_code_page_does_not_claim_a_mail_was_sent(self):
        self.client.post(reverse("account_login"), {"login": "fremd@example.org"})
        page = self.client.get(reverse("account_confirm_login_code"))
        self.assertNotContains(page, "Wir haben einen Code")
        self.assertContains(page, "data-submit-once")
