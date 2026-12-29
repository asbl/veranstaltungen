import re
import time
from datetime import timedelta
from unittest import mock

from allauth.account.models import EmailAddress
from django.contrib.auth import get_user_model
from django.core import mail
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .account_forms import prune_unconfirmed_accounts
from .models import Attendance, Event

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

    def test_account_without_matching_address_entry(self):
        user = self._admin()
        EmailAddress.objects.create(user=user, email="alt@example.org", verified=True, primary=True)
        self._login("chef@example.org")
        self._assert_logged_in(user, "chef@example.org")

    def test_changing_the_address_in_admin_retires_the_old_one(self):
        user = self._admin("alt@example.org")
        EmailAddress.objects.create(user=user, email="alt@example.org", verified=True, primary=True)
        self.client.force_login(user)
        page = self.client.get(reverse("admin:auth_user_change", args=[user.pk]), secure=True)
        data = {k: v for k, v in page.context["adminform"].form.initial.items() if v is not None and k != "password"}
        data.update(email="Neu@example.org", date_joined_0="2026-12-01", date_joined_1="10:00:00",
                    last_login_0="", last_login_1="", groups=[], user_permissions=[])
        response = self.client.post(reverse("admin:auth_user_change", args=[user.pk]), data, secure=True)
        self.assertEqual(response.status_code, 302, getattr(response, "context", None) and response.context["adminform"].form.errors)
        self.client.logout()
        user.refresh_from_db()
        self.assertEqual(user.email, "neu@example.org")
        self.assertEqual(list(EmailAddress.objects.filter(user=user).values_list("email", "verified", "primary")),
                         [("neu@example.org", False, True)])
        self.client.post(reverse("account_login"), {"login": "alt@example.org"}, secure=True)
        self.assertEqual(len(mail.outbox), 0)
        self._login("neu@example.org")
        self._assert_logged_in(user, "neu@example.org")

    def test_typo_in_address_can_be_corrected_in_same_browser(self):
        user = self._admin()
        for path, field in ((reverse("account_login"), "login"), (reverse("account_request_login_code"), "email")):
            mail.outbox.clear()
            self.client.post(path, {field: "tippfehler@example.org"}, secure=True)
            self.client.post(path, {field: "chef@example.org"}, secure=True)
            self.assertEqual(len(mail.outbox), 1)
        response = self.client.post(reverse("account_confirm_login_code"), {"code": re.search(CODE, mail.outbox[0].body, re.M).group(1)}, secure=True)
        self.assertEqual(self.client.session.get("_auth_user_id"), str(user.pk), response)

    def test_opening_the_login_page_again_keeps_the_code(self):
        user = self._admin()
        self.client.post(reverse("account_login"), {"login": "chef@example.org"}, secure=True)
        code = re.search(CODE, mail.outbox[0].body, re.M).group(1)
        for name in ("account_login", "account_request_login_code"):
            page = self.client.get(reverse(name), secure=True, follow=True)
            self.assertEqual(page.redirect_chain[-1][0], reverse("account_confirm_login_code"))
            self.assertContains(page, "Einloggen</button>")
        self.client.post(reverse("account_confirm_login_code"), {"code": code}, secure=True)
        self.assertEqual(self.client.session.get("_auth_user_id"), str(user.pk))

    def test_start_over_from_the_code_page(self):
        self._admin()
        self.client.post(reverse("account_login"), {"login": "tippfehler@example.org"}, secure=True)
        self.client.post(reverse("account_logout"), {"next": reverse("account_login")}, secure=True)
        self.assertEqual(self.client.get(reverse("account_login"), secure=True).status_code, 200)

    def test_new_request_invalidates_the_previous_code(self):
        self._admin()
        self.client.post(reverse("account_login"), {"login": "chef@example.org"}, secure=True)
        first = re.search(CODE, mail.outbox[0].body, re.M).group(1)
        self.client.post(reverse("account_login"), {"login": "chef@example.org"}, secure=True)
        self.client.post(reverse("account_confirm_login_code"), {"code": first}, secure=True)
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_saving_other_fields_keeps_addresses(self):
        user = self._admin()
        EmailAddress.objects.create(user=user, email="zweit@example.org", verified=True)
        user.first_name = "Chef"
        user.save()
        self.assertEqual(EmailAddress.objects.filter(user=user).count(), 1)

    def test_event_page_code_request_confirms_with_one_code(self):
        event = Event(title="Fest", allow_known_persons_signup=True)
        event.set_access_password("geheim")
        event.save()
        user = get_user_model().objects.create_user("stamm", "stamm@example.org")
        with mock.patch("events.account_forms.is_known_person", return_value=True):
            sent = self.client.post(reverse("events:event_access_code_request", args=[event.pk]),
                                    {"email": "stamm@example.org"}, secure=True)
        code = re.search(CODE, mail.outbox[0].body, re.M).group(1)
        response = self.client.post(sent["Location"], {"code": code}, secure=True)
        self.assertEqual(response["Location"], reverse("events:event_detail", args=[event.pk]))
        self._assert_logged_in(user, "stamm@example.org")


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


class PruneKeepsRealAccountsTests(TestCase):
    def _old(self, name, **fields):
        user = get_user_model().objects.create_user(name, f"{name}@example.org", **fields)
        get_user_model().objects.filter(pk=user.pk).update(date_joined=timezone.now() - timedelta(days=30))
        return user

    def test_account_with_attendance_is_kept(self):
        event = Event(title="Fest")
        event.set_access_password("geheim")
        event.save()
        Attendance.objects.create(event=event, user=self._old("dabei"))
        self.assertEqual(prune_unconfirmed_accounts(), 0)
        self.assertEqual(Attendance.objects.count(), 1)

    def test_account_that_logged_in_is_kept(self):
        self._old("aktiv", last_login=timezone.now())
        self.assertEqual(prune_unconfirmed_accounts(), 0)

    def test_ghost_account_is_still_removed(self):
        self._old("geist")
        self.assertEqual(prune_unconfirmed_accounts(), 1)
