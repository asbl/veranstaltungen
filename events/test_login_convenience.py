"""Kein doppelter Code, dauerhafte Freischaltung, Rückweg und Anzeigename."""
import re
from datetime import date, timedelta

from django.contrib.auth import get_user_model
from django.core import mail
from django.core.cache import cache
from django.test import Client, TestCase, override_settings

from .models import Attendance, Decline, Event, EventDay, PotluckItem, UserProfile

User = get_user_model()
HTML = {"HTTP_ACCEPT": "text/html"}


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class Base(TestCase):
    def setUp(self):
        cache.clear()
        self.orga = User.objects.create(username="orga", email="orga@example.org")
        self.event = Event.objects.create(title="Spieltag", created_by=self.orga)
        EventDay.objects.create(event=self.event, date=date.today() + timedelta(days=30))
        self.event.set_access_password("geheim")
        self.event.save(update_fields=["access_password_hash"])
        self.url = f"/{self.event.pk}/"
        self.client = Client(SERVER_NAME="localhost")

    def unlock(self):
        self.client.post(self.url, {"access_password": "geheim"})

    def is_open(self):
        return 'name="access_password"' not in self.client.get(self.url).content.decode()

    def code_from_mail(self):
        return re.search(r"^\s*([A-Z0-9]{4,}-?[A-Z0-9]*)\s*$", mail.outbox[-1].body, re.M).group(1)


class EventCodeFieldTests(Base):
    PAGES = ["/accounts/login/", "/accounts/login/code/"]

    def test_field_is_shown_without_unlock(self):
        for page in self.PAGES:
            self.assertContains(self.client.get(page), 'name="event_code"')

    def test_field_is_hidden_after_unlock(self):
        self.unlock()
        for page in self.PAGES:
            response = self.client.get(page)
            self.assertNotContains(response, 'name="event_code"')
            self.assertNotContains(response, "Beim ersten Mal brauchst du")

    def test_new_address_gets_a_code_without_entering_it_again(self):
        self.unlock()
        self.client.post("/accounts/login/", {"login": "neu@example.org"})
        self.assertEqual(len(mail.outbox), 1)
        self.assertTrue(User.objects.filter(email="neu@example.org").exists())


class UnlockTests(Base):
    def test_unlock_survives_a_cleared_cache(self):
        self.unlock()
        cache.clear()
        self.assertTrue(self.is_open())

    def test_new_password_ends_the_unlock(self):
        self.unlock()
        self.event.set_access_password("anders")
        self.event.save(update_fields=["access_password_hash"])
        self.assertFalse(self.is_open())

    def test_unlock_expires(self):
        self.unlock()
        session = self.client.session
        unlocks = session["event_unlocks"]
        unlocks[str(self.event.pk)][1] = 0
        session["event_unlocks"] = unlocks
        session.save()
        self.assertFalse(self.is_open())

    def test_reply_opens_the_event_without_password(self):
        for model in (Attendance, Decline):
            user = User.objects.create(username=model.__name__, email=f"{model.__name__}@example.org")
            self.client = Client(SERVER_NAME="localhost")
            self.client.force_login(user)
            self.assertFalse(self.is_open())
            model.objects.create(event=self.event, user=user)
            self.assertTrue(self.is_open())

    def test_cancelling_does_not_lead_to_the_password_page(self):
        user = User.objects.create(username="gast", email="gast@example.org")
        attendance = Attendance.objects.create(event=self.event, user=user)
        self.client.force_login(user)
        self.client.post(f"/anwesenheit/{attendance.pk}/absagen/")
        self.assertTrue(self.is_open())


class CodeLoginNameOnlyTests(Base):
    def setUp(self):
        super().setUp()
        self.event.allow_code_login = True
        self.event.save(update_fields=["allow_code_login"])
        self.login = f"/{self.event.pk}/zugang/code/"

    def test_name_is_enough_after_unlock(self):
        self.unlock()
        self.assertContains(self.client.get(self.url), "Dein Name genügt")
        response = self.client.post(self.login, {"name": "Ada"})
        self.assertRedirects(response, f"/{self.event.pk}/zugangscode/")
        self.assertTrue(UserProfile.objects.filter(display_name="Ada").exists())

    def test_name_alone_is_not_enough_without_unlock(self):
        self.client.post(self.login, {"name": "Ada"})
        self.assertFalse(UserProfile.objects.filter(display_name="Ada").exists())


class ReturnAfterLoginTests(Base):
    def test_action_without_account_leads_to_a_clean_login_page(self):
        target = f"/accounts/login/?next={self.url}%23duty-1"
        self.assertRedirects(self.client.post(target, {"x": "1"}), target, fetch_redirect_response=False)

    def test_anchor_survives_the_email_code(self):
        self.unlock()
        page = f"/accounts/login/?next=/{self.event.pk}/%23duty-1"
        self.client.post(page, {"login": "neu@example.org", "next": f"{self.url}#duty-1"})
        response = self.client.post(
            "/accounts/login/code/confirm/", {"code": self.code_from_mail(), "next": f"{self.url}#duty-1"}
        )
        self.assertEqual(response["Location"], f"{self.url}#duty-1")

    def test_post_only_potluck_action_without_account_returns_to_event_page(self):
        self.unlock()
        item = PotluckItem.objects.create(event=self.event, title="Salat")
        endpoint = f"/mitbringliste/{item.pk}/nicht-noetig/"

        page = self.client.get(self.url).content.decode()
        self.assertIn(f'action="/accounts/login/?next={self.url}"', page)
        self.assertNotIn(f'action="{endpoint}"', page)

        self.client.post(
            f"/accounts/login/?next={self.url}",
            {"login": "neu@example.org", "next": self.url},
        )
        response = self.client.post(
            "/accounts/login/code/confirm/", {"code": self.code_from_mail(), "next": self.url}
        )
        self.assertEqual(response["Location"], self.url)
        self.assertEqual(self.client.get(self.url).status_code, 200)
        self.assertContains(self.client.get(self.url), f'action="{endpoint}"')


class AskNameTests(Base):
    def email_login(self):
        self.unlock()
        self.client.post("/accounts/login/", {"login": "neu@example.org"})
        self.client.post("/accounts/login/code/confirm/", {"code": self.code_from_mail()})
        return User.objects.get(email="neu@example.org")

    def test_asked_once_after_first_login(self):
        user = self.email_login()
        response = self.client.get(self.url, **HTML)
        self.assertRedirects(response, f"/konto/name/?next=%2F{self.event.pk}%2F", fetch_redirect_response=False)
        self.assertEqual(self.client.get(self.url, **HTML).status_code, 200)
        response = self.client.post("/konto/name/", {"display_name": " Ada ", "next": self.url})
        self.assertRedirects(response, self.url, fetch_redirect_response=False)
        self.assertEqual(UserProfile.objects.get(user=user).display_name, "Ada")

    def test_not_asked_when_a_name_exists(self):
        user = User.objects.create(username="alt", email="neu@example.org", first_name="Ada")
        Attendance.objects.create(event=self.event, user=user)
        self.email_login()
        self.assertEqual(self.client.get(self.url, **HTML).status_code, 200)

    def test_foreign_next_target_is_ignored(self):
        self.client.force_login(self.orga)
        response = self.client.post("/konto/name/", {"display_name": "Ada", "next": "https://example.com/"})
        self.assertRedirects(response, "/", fetch_redirect_response=False)


class LoginTextTests(Base):
    def test_messages_name_neither_code_field_nor_username(self):
        self.unlock()
        sent = self.client.post("/accounts/login/", {"login": "neu@example.org"}, follow=True)
        self.assertNotContains(sent, "brauchst du den Code")
        done = self.client.post("/accounts/login/code/confirm/", {"code": self.code_from_mail()}, follow=True)
        self.assertContains(done, "Du bist jetzt angemeldet.")
        self.assertNotContains(done, "als neu")

    def test_honeypot_is_hidden_on_the_password_page(self):
        self.assertContains(self.client.get("/accounts/anmelden/"), '<p><input type="text" name="hp_feld"')


class ClearWordingTests(Base):
    def request_code(self, address="neu@example.org"):
        self.client.post("/accounts/login/", {"login": address})
        return self.client.get("/accounts/login/code/confirm/")

    def test_code_page_offers_resend_and_the_new_code_works(self):
        self.unlock()
        page = self.request_code()
        self.assertContains(page, "Code aus der E-Mail")
        self.assertContains(page, 'name="action" value="resend"')
        self.client.post("/accounts/login/code/confirm/", {"action": "resend"})
        self.assertEqual(len(mail.outbox), 2)
        response = self.client.post("/accounts/login/code/confirm/", {"code": self.code_from_mail()})
        self.assertEqual(response.status_code, 302)
        self.assertIn("_auth_user_id", self.client.session)

    def test_resend_sends_nothing_to_uninvited_addresses(self):
        page = self.request_code("fremd@example.org")
        self.assertContains(page, 'name="action" value="resend"')
        self.client.post("/accounts/login/code/confirm/", {"action": "resend"})
        self.assertEqual(len(mail.outbox), 0)

    def test_login_and_participation_use_different_words(self):
        self.unlock()
        page = self.client.get(self.url)
        self.assertContains(page, "Ich komme")
        self.assertContains(page, "Einloggen")
        self.assertNotContains(page, ">Anmelden<")
        self.assertNotContains(page, "</i>Anmelden")

    def test_gate_asks_for_the_event_code(self):
        page = self.client.get(self.url)
        self.assertContains(page, "Veranstaltungscode")
        self.assertNotContains(page, "Zugangspasswort")

    def test_event_form_avoids_old_words(self):
        self.client.force_login(self.orga)
        page = self.client.get(f"/{self.event.pk}/bearbeiten/")
        self.assertNotContains(page, "Zugangspasswort")
        self.assertNotContains(page, "Zugangscodes")

    def test_text_forms_can_keep_a_draft(self):
        self.unlock()
        page = self.client.get(self.url)
        for key in ("question", "idea"):
            self.assertContains(page, f'data-draft="{key}"')


class RememberAndPurposeTests(Base):
    def test_remember_is_preselected_for_email_codes_only(self):
        for page in ("/accounts/login/", "/accounts/login/code/"):
            self.assertRegex(self.client.get(page).content.decode(), r'name="remember"[^>]*checked')
            self.assertContains(self.client.get(page), "auf fremden Geräten abwählen")
        self.assertNotRegex(
            self.client.get("/accounts/anmelden/").content.decode(), r'name="remember"[^>]*checked'
        )

    def test_unchecking_remember_still_ends_with_the_browser(self):
        self.unlock()
        self.client.post("/accounts/login/", {"login": "neu@example.org"})
        self.client.post("/accounts/login/code/confirm/", {"code": self.code_from_mail()})
        self.assertTrue(self.client.session.get_expire_at_browser_close())

    def test_login_page_names_event_and_reason(self):
        for target, reason in (
            (f"{self.url}anwesenheit/", "um zuzusagen"),
            (f"{self.url}%23duty-3", "für einen Dienst"),
            (self.url, "um mitzumachen"),
        ):
            page = self.client.get(f"/accounts/login/?next={target}")
            self.assertContains(page, reason)
            self.assertContains(page, "bei „Spieltag“")

    def test_no_purpose_for_foreign_or_missing_target(self):
        for query in ("", "?next=https://example.com/1/", "?next=/accounts/anmelden/"):
            self.assertNotContains(self.client.get(f"/accounts/login/{query}"), "login-purpose")

    def test_password_login_keeps_the_target(self):
        page = self.client.get(f"/accounts/login/?next={self.url}%23duty-3")
        self.assertContains(page, f"/accounts/anmelden/?next=%2F{self.event.pk}%2F%23duty-3")


class InviteLinkTests(Base):
    def token(self):
        self.client.force_login(self.orga)
        page = self.client.get(f"{self.url}einladung/link/")
        self.assertContains(page, "<svg")
        token = re.search(r'value="[^"]*#([^"]+)"', page.content.decode()).group(1)
        self.client = Client(SERVER_NAME="localhost")
        return token

    def test_link_opens_the_event(self):
        token = self.token()  # ersetzt self.client durch einen anonymen
        response = self.client.post(f"{self.url}einladung/", {"token": token})
        self.assertRedirects(response, self.event.get_absolute_url(), fetch_redirect_response=False)
        self.assertTrue(self.is_open())

    def test_invite_page_alone_grants_nothing(self):
        self.assertContains(self.client.get(f"{self.url}einladung/"), "invite-token")
        self.assertFalse(self.is_open())

    def test_new_code_ends_the_link(self):
        token = self.token()
        self.event.set_access_password("anders")
        self.event.save(update_fields=["access_password_hash"])
        self.assertContains(self.client.post(f"{self.url}einladung/", {"token": token}), "gilt nicht mehr")
        self.assertFalse(self.is_open())

    def test_token_of_another_event_or_tampered_is_rejected(self):
        other = Event.objects.create(title="Anderes", created_by=self.orga)
        other.set_access_password("geheim")
        other.save()
        token = self.token()
        for url, value in ((f"/{other.pk}/einladung/", token), (f"{self.url}einladung/", token + "x")):
            self.assertContains(self.client.post(url, {"token": value}), "gilt nicht mehr")
        self.assertFalse(self.is_open())

    def test_only_orga_sees_the_link(self):
        self.client.force_login(User.objects.create(username="gast", email="gast@example.org"))
        self.assertEqual(self.client.get(f"{self.url}einladung/link/").status_code, 403)
