import re
import time
from unittest import mock

from allauth.account.models import EmailAddress
from django.contrib.auth import get_user_model
from django.core import mail
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse

from .models import Event

CODE = r"^([A-Z0-9]+(?:-[A-Z0-9]+)+)$"


@override_settings(STORAGES={
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
})
class OneCodeLoginTests(TestCase):
    """Ein Code genügt - auch für Konten, die nicht über die Anmeldeseite
    entstanden sind (createsuperuser, Django-Admin)."""

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def _login(self, email, **extra):
        self.client.post(reverse("account_login"), {"login": email, **extra}, secure=True)
        self.assertEqual(len(mail.outbox), 1)
        code = re.search(CODE, mail.outbox[0].body, re.M).group(1)
        return self.client.post(reverse("account_confirm_login_code"), {"code": code}, secure=True)

    def _assert_logged_in(self, user, email):
        self.assertEqual(self.client.session.get("_auth_user_id"), str(user.pk))
        self.assertEqual(len(mail.outbox), 1)
        self.assertTrue(EmailAddress.objects.get(user=user, email=email).verified)

    def _admin(self, email="chef@example.org"):
        return get_user_model().objects.create_superuser("chef", email, "x")

    def test_superuser_without_email_address(self):
        user = self._admin()
        self._login("chef@example.org")
        self._assert_logged_in(user, "chef@example.org")
        self.assertTrue(EmailAddress.objects.get(user=user).primary)

    def test_mixed_case_account_email(self):
        user = self._admin("Chef@example.org")
        self._login("chef@example.org")
        self._assert_logged_in(user, "chef@example.org")

    def test_account_email_changed_in_admin(self):
        user = self._admin()
        EmailAddress.objects.create(user=user, email="alt@example.org", verified=True, primary=True)
        self._login("chef@example.org")
        self._assert_logged_in(user, "chef@example.org")
        self.assertTrue(EmailAddress.objects.get(user=user, email="alt@example.org").primary)

    def test_unverified_email_address(self):
        user = self._admin()
        EmailAddress.objects.create(user=user, email="chef@example.org", verified=False, primary=True)
        self._login("chef@example.org")
        self._assert_logged_in(user, "chef@example.org")

    def test_requesting_a_code_does_not_verify(self):
        self._admin()
        self.client.post(reverse("account_login"), {"login": "chef@example.org"}, secure=True)
        self.assertFalse(EmailAddress.objects.filter(verified=True).exists())
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_confirmation_message_does_not_ask_for_another_code(self):
        self._admin()
        response = self._login("chef@example.org")
        page = self.client.get(response["Location"], secure=True)
        self.assertContains(page, "Du hast chef@example.org bestätigt.")
        self.assertNotContains(page, "erneut einen Anmeldecode")

    def test_code_is_valid_for_ten_minutes(self):
        self._admin()
        now = time.time()
        for minutes, logged_in in ((9, True), (11, False)):
            cache.clear()
            mail.outbox.clear()
            self.client.logout()
            with mock.patch("time.time", return_value=now):
                self.client.post(reverse("account_login"), {"login": "chef@example.org"}, secure=True)
            code = re.search(CODE, mail.outbox[0].body, re.M).group(1)
            with mock.patch("time.time", return_value=now + minutes * 60):
                self.client.post(reverse("account_confirm_login_code"), {"code": code}, secure=True)
            self.assertEqual("_auth_user_id" in self.client.session, logged_in)

    def test_plain_account_invited_by_event_code(self):
        event = Event(title="Fest")
        event.set_access_password("geheim")
        event.save()
        user = get_user_model().objects.create_user("gast", "gast@example.org")
        self._login("gast@example.org", event_code="geheim")
        self._assert_logged_in(user, "gast@example.org")
