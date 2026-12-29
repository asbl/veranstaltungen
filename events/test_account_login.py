"""Passwort, zweiter Faktor und Anmeldeart (siehe events/account_auth.py)."""
import re
import time

from allauth.account.models import EmailAddress
from django.contrib.auth import get_user_model
from django.core import mail
from django.core.cache import cache
from django.test import Client, SimpleTestCase, TestCase
from django.urls import reverse

from . import account_auth, totp
from .account_forms import PasswordLoginForm
from .models import LOGIN_MODE_BOTH, LOGIN_MODE_PASSWORD, Attendance, Event, UserProfile

User = get_user_model()

PASSWORD = "ein-langes-Passwort-2026"
SECRET = "JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP"


def make_user(email, password=None, **extra):
    user = User.objects.create_user(username=email.split("@")[0], email=email, **extra)
    if password:
        user.set_password(password)
        user.save(update_fields=["password"])
    EmailAddress.objects.create(user=user, email=email, verified=True, primary=True)
    return user


def enable_second_factor(user, secret=SECRET):
    profile = account_auth.ensure_profile(user)
    profile.totp_secret = secret
    profile.totp_confirmed_at = user.date_joined
    profile.recovery_codes = [totp.hash_recovery_code("ABCDE-FGHJK")]
    profile.save()
    return profile


def client():
    return Client(SERVER_NAME="localhost")


class TotpTests(SimpleTestCase):
    def test_rfc_6238_reference_vector(self):
        """Beispiel aus RFC 6238: nach 59 Sekunden 287082 (die letzten 6 der 8 Stellen)."""
        import base64

        secret = base64.b32encode(b"12345678901234567890").decode().rstrip("=")
        self.assertEqual(totp.code_at(secret, timestamp=59), "287082")

    def test_verify_accepts_the_current_step_and_one_neighbour(self):
        now = time.time()
        self.assertTrue(totp.verify(SECRET, totp.code_at(SECRET, now)))
        self.assertTrue(totp.verify(SECRET, totp.code_at(SECRET, now - 30)))
        self.assertFalse(totp.verify(SECRET, totp.code_at(SECRET, now - 300)))

    def test_matching_step_names_the_counter(self):
        self.assertEqual(totp.matching_step(SECRET, totp.code_at(SECRET, 3000), timestamp=3000), 100)
        self.assertEqual(totp.matching_step(SECRET, totp.code_at(SECRET, 2970), timestamp=3000), 99)
        self.assertIsNone(totp.matching_step(SECRET, totp.code_at(SECRET, 2700), timestamp=3000))

    def test_verify_ignores_spaces_and_rejects_junk(self):
        now = time.time()
        code = totp.code_at(SECRET, now)
        self.assertTrue(totp.verify(SECRET, f"{code[:3]} {code[3:]}"))
        self.assertFalse(totp.verify(SECRET, "abcdef"))
        self.assertFalse(totp.verify("", code))

    def test_secrets_are_long_and_unique(self):
        secrets = {totp.new_secret() for _ in range(20)}
        self.assertEqual(len(secrets), 20)
        self.assertGreaterEqual(len(next(iter(secrets))), 32)

    def test_provisioning_uri_carries_secret_and_issuer(self):
        uri = totp.provisioning_uri(SECRET, "test@example.com", "Veranstaltungen")
        self.assertTrue(uri.startswith("otpauth://totp/"))
        self.assertIn(f"secret={SECRET}", uri)
        self.assertIn("issuer=Veranstaltungen", uri)

    def test_recovery_codes_are_distinct_and_match_by_hash(self):
        codes = totp.new_recovery_codes()
        self.assertEqual(len(codes), totp.RECOVERY_CODE_COUNT)
        self.assertEqual(len(set(codes)), len(codes))
        hashes = [totp.hash_recovery_code(code) for code in codes]
        self.assertEqual(totp.match_recovery_code(hashes, codes[3]), 3)
        self.assertIsNone(totp.match_recovery_code(hashes, "ZZZZZ-ZZZZZ"))


class PasswordLoginTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = make_user("mitglied@example.com", PASSWORD)
        self.url = reverse("account_password_login")

    def login(self, email="mitglied@example.com", password=PASSWORD, **extra):
        return client().post(self.url, {"login": email, "password": password, **extra})

    def test_login_with_password(self):
        response = self.login()
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], "/")

    def test_session_is_authenticated_after_login(self):
        c = client()
        c.post(self.url, {"login": "mitglied@example.com", "password": PASSWORD})
        response = c.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertIn("_auth_user_id", c.session)

    def test_wrong_password_is_rejected(self):
        response = self.login(password="falsch-falsch")
        self.assertContains(response, "E-Mail-Adresse oder Passwort ist falsch")
        c = client()
        c.post(self.url, {"login": "mitglied@example.com", "password": "falsch-falsch"})
        self.assertNotIn("_auth_user_id", c.session)

    def test_account_without_password_cannot_use_the_form(self):
        make_user("ohne@example.com")
        response = self.login(email="ohne@example.com", password=PASSWORD)
        self.assertContains(response, "E-Mail-Adresse oder Passwort ist falsch")
        response = self.login(email="unbekannt@example.com")
        self.assertContains(response, "E-Mail-Adresse oder Passwort ist falsch")

    def test_remember_choice_keeps_the_session_for_30_days(self):
        c = client()
        c.post(self.url, {"login": "mitglied@example.com", "password": PASSWORD, "remember": "on"})
        self.assertEqual(c.session.get_expiry_age(), 60 * 60 * 24 * 30)

    def test_without_remember_the_session_ends_with_the_browser(self):
        c = client()
        c.post(self.url, {"login": "mitglied@example.com", "password": PASSWORD})
        self.assertTrue(c.session.get_expire_at_browser_close())

    def test_honeypot_blocks_bots(self):
        response = self.login(hp_feld="http://spam.example")
        self.assertContains(response, "Gerade kann kein neues Konto")
        self.assertEqual(len(mail.outbox), 0)

    def test_too_many_failures_are_throttled(self):
        for _ in range(account_auth.MAX_PASSWORD_LOGIN_FAILURES):
            client().post(self.url, {"login": "mitglied@example.com", "password": "falsch"})
        response = client().post(self.url, {"login": "mitglied@example.com", "password": PASSWORD})
        self.assertContains(response, "Zu viele Fehlversuche")

    def test_next_is_honoured_but_not_offsite(self):
        response = client().post(
            self.url, {"login": "mitglied@example.com", "password": PASSWORD, "next": "/konto/"}
        )
        self.assertEqual(response["Location"], "/konto/")
        response = client().post(
            self.url,
            {"login": "mitglied@example.com", "password": PASSWORD, "next": "https://boese.example/"},
        )
        self.assertEqual(response["Location"], "/")

    def test_login_form_is_reachable_without_password_too(self):
        response = client().get(self.url)
        self.assertContains(response, "Mit Passwort einloggen")
        self.assertContains(response, reverse("account_login"))

    def test_login_page_offers_both_ways(self):
        response = client().get(reverse("account_login"))
        self.assertContains(response, "Code per E-Mail senden")
        self.assertContains(response, "Mit Passwort und zweitem Faktor einloggen")
        self.assertContains(response, reverse("account_password_login"))


class CodeLoginStillWorksTests(TestCase):
    """Ohne Passwort bleibt alles beim E-Mail-Code (Standard-Anmeldeart)."""

    def setUp(self):
        cache.clear()
        self.event = Event.objects.create(title="Feier")
        self.event.set_access_password("feiercode")
        self.event.save()
        stammgast = make_user("stammgast@example.com")
        Attendance.objects.create(event=self.event, user=stammgast)

    def test_code_request_still_sends_a_mail(self):
        response = client().post("/accounts/login/code/", {"email": "stammgast@example.com"})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(len(mail.outbox), 1)


class PasswordOnlyLoginTests(TestCase):
    """Anmeldeart „nur Passwort“: keine Anmeldecodes mehr."""

    def setUp(self):
        cache.clear()
        self.user = make_user("nurpasswort@example.com", PASSWORD)
        self.event = Event.objects.create(title="Feier")
        self.event.set_access_password("feiercode")
        self.event.save()
        account_auth.set_login_mode(self.user, LOGIN_MODE_PASSWORD)

    def test_code_request_sends_an_explanation_instead_of_a_code(self):
        response = client().post("/accounts/login/code/", {"email": "nurpasswort@example.com"})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("nur mit Passwort", mail.outbox[0].subject)
        self.assertIn("/accounts/anmelden/", mail.outbox[0].body)
        self.assertIsNone(re.search(r"\b[A-Z0-9]{3,4}-[A-Z0-9]{3,4}\b", mail.outbox[0].body))

    def test_main_login_form_also_sends_no_code(self):
        response = client().post("/accounts/login/", {"login": "nurpasswort@example.com", "event_code": "feiercode"})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("nur mit Passwort", mail.outbox[0].subject)

    def test_event_access_route_sends_no_code(self):
        self.event.allow_known_persons_signup = True
        self.event.save()
        response = client().post(
            reverse("events:event_access_code_request", args=[self.event.pk]),
            {"email": "nurpasswort@example.com"},
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("nur mit Passwort", mail.outbox[0].subject)

    def test_login_with_password_still_works(self):
        response = client().post(
            reverse("account_password_login"), {"login": "nurpasswort@example.com", "password": PASSWORD}
        )
        self.assertEqual(response["Location"], "/")


class SecondFactorTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = make_user("zwei@example.com", PASSWORD)
        self.url = reverse("account_password_login")
        self.verify_url = reverse("account_second_factor")

    def login(self, c, password=PASSWORD):
        return c.post(self.url, {"login": "zwei@example.com", "password": password})

    def test_password_login_asks_for_the_code_once_2fa_is_active(self):
        enable_second_factor(self.user)
        c = client()
        response = self.login(c)
        self.assertEqual(response.status_code, 302)
        self.assertIn(self.verify_url, response["Location"])
        # Vor der Bestätigung bleibt der Rest gesperrt.
        response = c.get("/")
        self.assertEqual(response.status_code, 302)
        self.assertIn(self.verify_url, response["Location"])

    def test_correct_code_opens_the_page(self):
        enable_second_factor(self.user)
        c = client()
        self.login(c)
        response = c.post(self.verify_url, {"code": totp.code_at(SECRET)})
        self.assertEqual(response["Location"], "/")
        self.assertEqual(c.get("/").status_code, 200)

    def test_a_used_code_is_not_accepted_a_second_time(self):
        """Abgefangene oder mitgelesene Codes dürfen nicht nachgespielt werden."""
        enable_second_factor(self.user)
        code = totp.code_at(SECRET)
        first = client()
        self.login(first)
        self.assertEqual(first.post(self.verify_url, {"code": code})["Location"], "/")
        second = client()
        self.login(second)
        response = second.post(self.verify_url, {"code": code})
        self.assertContains(response, "falsch oder abgelaufen")
        # Auch ein älterer, noch im Fenster liegender Code gilt danach nicht mehr.
        response = second.post(self.verify_url, {"code": totp.code_at(SECRET, time.time() - 30)})
        self.assertContains(response, "falsch oder abgelaufen")
        self.assertIn(self.verify_url, second.get("/")["Location"])

    def test_wrong_code_keeps_the_gate_closed(self):
        enable_second_factor(self.user)
        c = client()
        self.login(c)
        response = c.post(self.verify_url, {"code": "000000"})
        self.assertContains(response, "falsch oder abgelaufen")
        self.assertIn(self.verify_url, c.get("/konto/")["Location"])

    def test_recovery_code_works_once(self):
        enable_second_factor(self.user)
        c = client()
        self.login(c)
        response = c.post(self.verify_url, {"code": "abcde-fghjk"})
        self.assertEqual(response["Location"], "/")
        profile = UserProfile.objects.get(user=self.user)
        self.assertEqual(profile.recovery_codes, [])
        # Zweiter Versuch mit demselben Code scheitert.
        c2 = client()
        self.login(c2)
        response = c2.post(self.verify_url, {"code": "ABCDE-FGHJK"})
        self.assertContains(response, "falsch oder abgelaufen")

    def test_admin_login_is_gated_too(self):
        staff = make_user("admin@example.com", PASSWORD, is_staff=True, is_superuser=True)
        enable_second_factor(staff)
        c = client()
        response = c.post("/admin/login/", {"username": "admin", "password": PASSWORD}, follow=True)
        self.assertContains(response, "Bestätigung")
        self.assertEqual(response.request["PATH_INFO"], self.verify_url)
        response = c.post(self.verify_url, {"code": totp.code_at(SECRET)})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(c.get("/admin/").status_code, 200)

    def test_code_login_counts_as_second_factor(self):
        """Wer den Code aus dem eigenen Postfach eingibt, braucht keinen App-Code."""
        enable_second_factor(self.user)
        event = Event.objects.create(title="Feier")
        event.set_access_password("feiercode")
        event.save()
        c = client()
        c.post("/accounts/login/code/", {"email": "zwei@example.com", "event_code": "feiercode"})
        code = re.search(r"\b[A-Z0-9]{3,4}-[A-Z0-9]{3,4}\b", mail.outbox[-1].body).group()
        c.post("/accounts/login/code/confirm/", {"code": code})
        self.assertEqual(c.get("/").status_code, 200)

    def test_logout_stays_reachable_without_the_code(self):
        enable_second_factor(self.user)
        c = client()
        self.login(c)
        self.assertEqual(c.post(reverse("account_logout")).status_code, 302)
        self.assertNotIn("_auth_user_id", c.session)

    def test_too_many_wrong_codes_block_the_form(self):
        enable_second_factor(self.user)
        c = client()
        self.login(c)
        for _ in range(account_auth.MAX_SECOND_FACTOR_FAILURES):
            c.post(self.verify_url, {"code": "000000"})
        response = c.post(self.verify_url, {"code": totp.code_at(SECRET)})
        self.assertContains(response, "Zu viele Fehlversuche")


class AccountSettingsTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = make_user("konto@example.com", PASSWORD)
        self.url = reverse("account_settings")

    def open(self, c=None):
        c = c or client()
        c.force_login(self.user)
        return c, c.get(self.url)

    def test_page_lists_the_three_areas(self):
        _, response = self.open()
        self.assertContains(response, "Passwort")
        self.assertContains(response, "Zweiter Faktor")
        self.assertContains(response, "Anmeldeart")

    def test_set_password_for_a_passwordless_account(self):
        passwordless = make_user("ohne@example.com")
        c = client()
        c.force_login(passwordless)
        response = c.post(
            self.url, {"action": "password", "new_password1": "neues-langes-Passwort", "new_password2": "neues-langes-Passwort"}
        )
        self.assertEqual(response.status_code, 302)
        passwordless.refresh_from_db()
        self.assertTrue(passwordless.check_password("neues-langes-Passwort"))

    def test_change_password_requires_the_current_one(self):
        c, _ = self.open()
        response = c.post(
            self.url,
            {"action": "password", "old_password": "falsch", "new_password1": "noch-ein-Passwort", "new_password2": "noch-ein-Passwort"},
        )
        self.assertContains(response, "Das aktuelle Passwort ist falsch")
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(PASSWORD))

    def test_weak_password_is_rejected(self):
        c, _ = self.open()
        response = c.post(
            self.url, {"action": "password", "old_password": PASSWORD, "new_password1": "12345678", "new_password2": "12345678"}
        )
        self.assertContains(response, "Zahlen")
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(PASSWORD))

    def test_enable_second_factor_needs_a_password(self):
        passwordless = make_user("ohnezwei@example.com")
        c = client()
        c.force_login(passwordless)
        response = c.post(self.url, {"action": "totp_start"}, follow=True)
        self.assertContains(response, "Bitte lege zuerst ein Passwort fest")

    def test_enable_second_factor_shows_secret_and_codes(self):
        c, _ = self.open()
        response = c.post(self.url, {"action": "totp_start"})
        secret = c.session[account_views_secret_key()]
        self.assertEqual(len(secret), 32)
        self.assertContains(response, secret)
        self.assertContains(response, "otpauth://totp/")
        response = c.post(self.url, {"action": "totp_confirm", "code": totp.code_at(secret)})
        self.user.refresh_from_db()
        self.assertTrue(self.user.profile.mfa_active)
        self.assertEqual(len(self.user.profile.recovery_codes), totp.RECOVERY_CODE_COUNT)
        # Die Codes werden genau einmal angezeigt.
        self.assertEqual(len(re.findall(r"[A-Z2-9]{5}-[A-Z2-9]{5}", response.content.decode())), totp.RECOVERY_CODE_COUNT)

    def test_wrong_code_does_not_enable_the_second_factor(self):
        c, _ = self.open()
        c.post(self.url, {"action": "totp_start"})
        response = c.post(self.url, {"action": "totp_confirm", "code": "000000"})
        self.assertContains(response, "Der Code passt nicht")
        self.user.refresh_from_db()
        self.assertFalse(self.user.profile.mfa_active)

    def test_disable_second_factor_requires_the_password(self):
        enable_second_factor(self.user)
        c = client()
        c.post(reverse("account_password_login"), {"login": "konto@example.com", "password": PASSWORD})
        c.post(reverse("account_second_factor"), {"code": totp.code_at(SECRET)})
        response = c.post(self.url, {"action": "totp_disable", "password": "falsch"})
        self.assertContains(response, "Das aktuelle Passwort ist falsch")
        self.user.refresh_from_db()
        self.assertTrue(self.user.profile.mfa_active)
        c.post(self.url, {"action": "totp_disable", "password": PASSWORD})
        self.user.refresh_from_db()
        self.assertFalse(self.user.profile.mfa_active)

    def test_new_recovery_codes_replace_the_old_ones(self):
        enable_second_factor(self.user)
        c = client()
        c.post(reverse("account_password_login"), {"login": "konto@example.com", "password": PASSWORD})
        c.post(reverse("account_second_factor"), {"code": totp.code_at(SECRET)})
        response = c.post(self.url, {"action": "recovery_new"})
        self.assertContains(response, "Wiederherstellungscodes")
        self.user.refresh_from_db()
        self.assertEqual(len(self.user.profile.recovery_codes), totp.RECOVERY_CODE_COUNT)
        self.assertNotIn(totp.hash_recovery_code("ABCDE-FGHJK"), self.user.profile.recovery_codes)

    def test_login_mode_choice_is_saved(self):
        c, _ = self.open()
        c.post(self.url, {"action": "login_mode", "login_mode": LOGIN_MODE_PASSWORD})
        self.user.refresh_from_db()
        self.assertEqual(self.user.profile.login_mode, LOGIN_MODE_PASSWORD)
        c.post(self.url, {"action": "login_mode", "login_mode": LOGIN_MODE_BOTH})
        self.user.refresh_from_db()
        self.assertEqual(self.user.profile.login_mode, LOGIN_MODE_BOTH)

    def test_password_only_needs_a_password(self):
        passwordless = make_user("nurcode@example.com")
        c = client()
        c.force_login(passwordless)
        response = c.post(self.url, {"action": "login_mode", "login_mode": LOGIN_MODE_PASSWORD})
        self.assertContains(response, "braucht ein Passwort")
        self.assertFalse(UserProfile.objects.filter(user=passwordless, login_mode=LOGIN_MODE_PASSWORD).exists())

    def test_settings_require_login(self):
        response = client().get(self.url)
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("account_login"), response["Location"])

    def test_header_links_to_the_settings(self):
        c, response = self.open()
        self.assertContains(response, reverse("account_settings"))
        self.assertContains(response, "Einstellungen")


class AuthenticationRecordTests(TestCase):
    """Die Sitzung merkt sich, womit jemand hereingekommen ist."""

    def setUp(self):
        cache.clear()
        self.user = make_user("protokoll@example.com", PASSWORD)

    def test_password_login_is_recorded(self):
        c = client()
        c.post(reverse("account_password_login"), {"login": "protokoll@example.com", "password": PASSWORD})
        request = _request_from(c)
        methods = account_auth.authentication_methods(request, self.user)
        self.assertIn("password", methods)
        self.assertFalse(account_auth.second_factor_satisfied(request, self.user))

    def test_second_factor_is_recorded(self):
        enable_second_factor(self.user)
        c = client()
        c.post(reverse("account_password_login"), {"login": "protokoll@example.com", "password": PASSWORD})
        c.post(reverse("account_second_factor"), {"code": totp.code_at(SECRET)})
        request = _request_from(c)
        self.assertTrue(account_auth.second_factor_satisfied(request, self.user))


class PasswordLoginFormTests(TestCase):
    def test_form_marks_the_user_only_on_success(self):
        make_user("formular@example.com", PASSWORD)
        form = PasswordLoginForm(data={"login": "formular@example.com", "password": "falsch"})
        self.assertFalse(form.is_valid())
        self.assertIsNone(form.user)
        form = PasswordLoginForm(data={"login": "formular@example.com", "password": PASSWORD})
        self.assertTrue(form.is_valid())
        self.assertEqual(form.user.email, "formular@example.com")


    def test_account_without_password_is_rejected_like_an_unknown_one(self):
        make_user("ohne@example.com")
        form = PasswordLoginForm(data={"login": "ohne@example.com", "password": PASSWORD})
        self.assertFalse(form.is_valid())
        self.assertIsNone(form.user)
        form = PasswordLoginForm(data={"login": "niemand@example.com", "password": PASSWORD})
        self.assertFalse(form.is_valid())


def account_views_secret_key():
    from .account_views import PENDING_SECRET_KEY

    return PENDING_SECRET_KEY


def _request_from(client_instance):
    """Request-Objekt mit der Sitzung des Testclients (für die allauth-Einträge)."""
    from django.test import RequestFactory

    request = RequestFactory().get("/")
    request.session = client_instance.session
    return request
