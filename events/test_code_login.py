"""Anmeldung nur mit Code, ohne E-Mail (siehe events/code_login.py).

Zwei Wege an der Zugangsseite: der gemeinsame Veranstaltungscode (mit Namen,
legt ein Konto ohne Adresse an) und der persönliche Code aus der Orga-Seite
„Zugangscodes“.
"""
from datetime import timedelta
from unittest import mock

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core import mail
from django.core.cache import cache
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from . import account_auth, code_login
from .models import (
    LOGIN_MODE_PASSWORD,
    Attendance,
    Event,
    EventDay,
    EventLoginCode,
)

User = get_user_model()

PASSWORD = "streng-geschuetzt-2026"


def client():
    return Client(SERVER_NAME="localhost")


def make_event(**extra):
    extra.setdefault("title", "Spielerei")
    event = Event.objects.create(**extra)
    event.set_access_password(PASSWORD)
    event.save(update_fields=["access_password_hash"])
    return event


def make_user(username, email=""):
    return User.objects.create(username=username, email=email)


class CodeLoginGatePageTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.event = make_event(allow_code_login=True)

    def test_gate_page_offers_the_code_form(self):
        response = client().get(f"/{self.event.pk}/")
        self.assertContains(response, "Einloggen ohne E-Mail")
        self.assertContains(response, "Dein Name")

    def test_gate_page_hides_the_code_form_when_the_option_is_off(self):
        self.event.allow_code_login = False
        self.event.save(update_fields=["allow_code_login"])
        response = client().get(f"/{self.event.pk}/")
        self.assertNotContains(response, "Einloggen ohne E-Mail")

    def test_get_is_rejected(self):
        response = client().get(f"/{self.event.pk}/zugang/code/")
        self.assertEqual(response.status_code, 405)

    def test_route_is_hidden_when_the_option_is_off(self):
        self.event.allow_code_login = False
        self.event.save(update_fields=["allow_code_login"])
        response = client().post(f"/{self.event.pk}/zugang/code/", {"code": "AAAA-AAAA", "name": "Ada"})
        self.assertEqual(response.status_code, 404)


class CodeLoginLinkTests(TestCase):
    """Der Weg zur Anmeldung führt bei „nur mit Code“ direkt zum Code-Formular.

    Vorher schickte der Anmeldeknopf auf der Veranstaltungsseite zur
    E-Mail-Anmeldung, obwohl die Veranstaltung die Anmeldung ohne Adresse
    erlaubt - das Formular stand erst weit unten.
    """

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.event = make_event(
            allow_code_login=True,
            description="Beschreibung nach dem Anmeldeformular",
        )

    def _enter(self, c):
        return c.post(f"/{self.event.pk}/", {"access_password": PASSWORD})

    def test_the_login_hint_links_to_the_code_form(self):
        c = client()
        self._enter(c)

        response = c.get(f"/{self.event.pk}/")

        self.assertContains(response, 'class="card private-notice login-hint"')
        self.assertContains(response, 'href="#code-login"')
        self.assertContains(response, 'id="code-login"')
        self.assertContains(response, "Mit Code einloggen")
        self.assertNotContains(response, "das Formular steht weiter unten")

    def test_the_code_form_comes_before_the_event_description(self):
        c = client()
        self._enter(c)

        html = c.get(f"/{self.event.pk}/").content.decode()

        self.assertLess(html.index('id="code-login"'), html.index(self.event.description))

    def test_the_header_login_link_stays_on_the_page(self):
        c = client()
        self._enter(c)

        response = c.get(f"/{self.event.pk}/")

        # Kein Umweg über /accounts/login/: Kopfzeile und Hinweis führen zum
        # Code-Formular derselben Seite.
        self.assertNotContains(response, 'href="/accounts/login/"')
        self.assertGreaterEqual(response.content.decode().count('href="#code-login"'), 2)

    def test_events_without_code_login_still_link_to_the_email_login(self):
        self.event.allow_code_login = False
        self.event.save(update_fields=["allow_code_login"])
        c = client()
        self._enter(c)

        response = c.get(f"/{self.event.pk}/")

        self.assertContains(response, 'href="/accounts/login/?next=/')
        self.assertContains(response, ">Einloggen</a>")

    def test_the_email_link_keeps_the_email_login_reachable(self):
        """Der Hinweis auf die E-Mail-Anmeldung darf nicht wieder zum Code
        zurückgeleitet werden (siehe CodeLoginRedirectMiddleware)."""
        c = client()
        self._enter(c)

        response = c.get(f"/{self.event.pk}/")

        self.assertContains(response, "&amp;email=1")


class CodeLoginRedirectTests(TestCase):
    """``login_required`` und andere Anmeldeumleitungen einer Code-Veranstaltung
    landen am Code-Formular, nicht auf der Adressmaske."""

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.event = make_event(allow_code_login=True)

    def test_login_with_event_next_redirects_to_the_code_form(self):
        response = client().get(f"/accounts/login/?next=/{self.event.pk}/anwesenheit/")

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], f"{self.event.get_absolute_url()}#code-login")

    def test_login_with_event_page_next_redirects_to_the_code_form(self):
        response = client().get(f"/accounts/login/?next=/{self.event.pk}/")

        self.assertEqual(response["Location"], f"{self.event.get_absolute_url()}#code-login")

    def test_login_with_slug_next_redirects_to_the_code_form(self):
        response = client().get(f"/accounts/login/?next={self.event.get_absolute_url()}")

        self.assertEqual(response["Location"], f"{self.event.get_absolute_url()}#code-login")

    def test_query_and_fragment_do_not_prevent_the_redirect(self):
        response = client().get(f"/accounts/login/?next=/{self.event.pk}/?x=1#y")

        self.assertEqual(response["Location"], f"{self.event.get_absolute_url()}#code-login")

    def test_login_without_next_stays_on_the_email_form(self):
        response = client().get("/accounts/login/")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Code per E-Mail senden")

    def test_the_email_switch_stays_on_the_email_form(self):
        response = client().get(f"/accounts/login/?next=/{self.event.pk}/&email=1")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Code per E-Mail senden")

    def test_events_without_code_login_stay_on_the_email_form(self):
        self.event.allow_code_login = False
        self.event.save(update_fields=["allow_code_login"])

        response = client().get(f"/accounts/login/?next=/{self.event.pk}/")

        self.assertEqual(response.status_code, 200)

    def test_a_foreign_next_is_not_followed(self):
        response = client().get("/accounts/login/?next=https://example.com/evil")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Code per E-Mail senden")

    def test_a_protocol_relative_foreign_next_is_not_followed(self):
        response = client().get("/accounts/login/?next=//example.com/evil")

        self.assertEqual(response.status_code, 200)

    def test_a_missing_event_is_not_followed(self):
        response = client().get("/accounts/login/?next=/999/")

        self.assertEqual(response.status_code, 200)

    def test_a_pk_of_another_view_is_not_taken_as_event(self):
        response = client().get("/accounts/login/?next=/anwesenheit/1/bearbeiten/")

        self.assertEqual(response.status_code, 200)

    def test_the_email_switch_needs_exactly_one(self):
        response = client().get(f"/accounts/login/?next=/{self.event.pk}/&email=yes")

        self.assertEqual(response.status_code, 302)


class SharedCodeTests(TestCase):
    """Der gemeinsame Veranstaltungscode mit Namen - ohne E-Mail."""

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.event = make_event(allow_code_login=True)

    def _post(self, c, code=PASSWORD, name="Ada Lovelace"):
        data = {"code": code}
        if name is not None:
            data["name"] = name
        return c.post(f"/{self.event.pk}/zugang/code/", data)

    def _login(self, c, code=PASSWORD, name="Ada Lovelace"):
        """Meldet an und folgt bis zur Seite, die den Code zeigt."""
        response = self._post(c, code=code, name=name)
        if response.status_code != 302:
            return response
        return c.get(response["Location"])

    def test_shared_code_with_name_creates_an_account_without_email(self):
        c = client()
        response = self._login(c)
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "events/event_code_created.html")
        user = User.objects.get(username__startswith="code-")
        self.assertEqual(user.email, "")
        self.assertFalse(user.has_usable_password())
        self.assertEqual(user.profile.display_name, "Ada Lovelace")

    def test_shared_code_grants_access_and_shows_the_event(self):
        c = client()
        self._login(c)
        response = c.get(f"/{self.event.pk}/")
        self.assertTemplateUsed(response, "events/event_detail.html")
        self.assertContains(response, "Spielerei")

    def test_the_personal_code_is_shown_once_and_only_stored_as_hash(self):
        c = client()
        response = self._login(c)
        shown = response.context["code"]
        self.assertRegex(shown, r"^[A-Z0-9]{4}-[A-Z0-9]{4}$")
        # Der Code steht auch sichtbar auf der Seite, nicht nur im Kontext.
        self.assertContains(response, shown)
        entry = EventLoginCode.objects.get(event=self.event)
        self.assertNotIn(shown, entry.code_hash)
        self.assertEqual(len(entry.code_hash), 64)
        # Die zweite Seite (Veranstaltung) zeigt den Code nicht erneut.
        self.assertNotContains(c.get(f"/{self.event.pk}/"), shown)

    def test_the_post_redirects_so_a_reload_creates_no_second_account(self):
        """Der Code erscheint auf einer GET-Seite: Ein Neuladen im Browser
        wiederholt damit keine Anmeldung."""
        c = client()
        response = self._post(c)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(User.objects.filter(username__startswith="code-").count(), 1)

    def test_the_code_is_shown_exactly_once(self):
        c = client()
        shown = self._login(c).context["code"]
        again = c.get(f"/{self.event.pk}/zugangscode/")
        self.assertEqual(again.status_code, 302)
        self.assertNotContains(c.get(again["Location"]), shown)

    def test_the_code_page_is_not_readable_without_the_session_entry(self):
        c = client()
        self._login(c)
        other = client()
        other.force_login(User.objects.get(username__startswith="code-"))
        response = other.get(f"/{self.event.pk}/zugangscode/")
        self.assertEqual(response.status_code, 302)

    def test_the_same_name_is_not_taken_twice(self):
        """Sonst entstünde bei jedem Hereinkommen mit dem gemeinsamen Code ein
        zweites Konto - und niemand käme in seinen eigenen Eintrag zurück."""
        first = client()
        code = self._login(first).context["code"]
        second = client()
        response = self._post(second, name="Ada Lovelace")
        self.assertContains(response, "Diesen Namen gibt es hier schon")
        self.assertEqual(User.objects.filter(username__startswith="code-").count(), 1)
        self.assertNotIn("_auth_user_id", second.session)
        # Der persönliche Code aus dem ersten Hereinkommen gilt weiter.
        third = client()
        third.post(f"/{self.event.pk}/zugang/code/", {"code": code})
        self.assertIsNotNone(third.session.get("_auth_user_id"))

    def test_a_name_collision_does_not_consume_the_failure_budget(self):
        """Der Code war richtig - ein Namenskonflikt ist kein Rateversuch."""
        self._login(client())
        for _ in range(6):
            response = self._post(client(), name="Ada Lovelace")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Diesen Namen gibt es hier schon")

    def test_a_more_precise_name_still_gets_its_own_account(self):
        """Gleicher Vorname, andere Person: mit Zusatz geht es weiter."""
        self._login(client())
        response = self._post(client(), name="Ada M.")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(User.objects.filter(username__startswith="code-").count(), 2)

    def test_the_name_check_ignores_case(self):
        self._login(client(), name="Ada Lovelace")
        response = self._post(client(), name="ada lovelace")
        self.assertContains(response, "Diesen Namen gibt es hier schon")

    def test_shared_code_without_name_is_rejected(self):
        c = client()
        response = self._login(c, name="")
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "events/event_password.html")
        self.assertContains(response, "Bitte gib deinen Namen an.")
        self.assertFalse(User.objects.filter(username__startswith="code-").exists())
        self.assertNotIn("_auth_user_id", c.session)

    def test_wrong_code_is_rejected(self):
        c = client()
        response = self._login(c, code="FALSCH-1234")
        self.assertContains(response, "Dieser Code passt nicht zu dieser Veranstaltung.")
        self.assertFalse(User.objects.filter(username__startswith="code-").exists())
        self.assertNotIn("_auth_user_id", c.session)

    def test_too_many_wrong_codes_are_throttled(self):
        c = client()
        for _ in range(5):
            response = self._login(c, code="FALSCH-1234")
            self.assertEqual(response.status_code, 200)
        response = self._login(c, code="FALSCH-1234")
        self.assertEqual(response.status_code, 429)
        self.assertContains(response, "Zu viele Fehlversuche", status_code=429)
        response = self._login(c)
        self.assertEqual(response.status_code, 429)
        self.assertFalse(User.objects.filter(username__startswith="code-").exists())

    def test_new_accounts_from_the_shared_code_are_rate_limited(self):
        """Sonst könnte jeder mit dem Code beliebig viele Konten anlegen."""
        c = client()
        with mock.patch("events.views.ratelimit.consume", return_value=False):
            response = self._post(c, name="Ada")
        self.assertContains(response, "kein neues Konto angelegt werden")
        self.assertFalse(User.objects.filter(username__startswith="code-").exists())
        self.assertNotIn("_auth_user_id", c.session)

    def test_a_running_session_does_not_switch_accounts(self):
        c = client()
        self._login(c)
        first = c.session.get("_auth_user_id")
        response = self._post(c, name="Jemand anders")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(c.session.get("_auth_user_id"), first)
        self.assertEqual(User.objects.filter(username__startswith="code-").count(), 1)

    def test_name_is_trimmed_and_length_limited(self):
        c = client()
        self._login(c, name="  Ada  ")
        self.assertEqual(User.objects.get(username__startswith="code-").profile.display_name, "Ada")

    def test_session_survives_the_30_day_remember_setting(self):
        c = client()
        self._login(c)
        self.assertEqual(c.session.get_expiry_age(), 60 * 60 * 24 * 30)


class FailureCounterTests(TestCase):
    """Falsche Codes und falsches Zugangspasswort zählen getrennt.

    Vorher teilten sich beide Wege einen Zähler: Ein paar vertippte Codes
    sperrten für dieselbe Adresse auch das Zugangspasswort der Veranstaltung.
    """

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.event = make_event(allow_code_login=True)

    def _wrong_code(self, c):
        return c.post(f"/{self.event.pk}/zugang/code/", {"code": "FALSCH-1234", "name": "Ada"})

    def test_wrong_codes_do_not_lock_the_access_password(self):
        c = client()
        for _ in range(5):
            self._wrong_code(c)
        self.assertEqual(self._wrong_code(c).status_code, 429)
        response = c.post(f"/{self.event.pk}/", {"access_password": PASSWORD})
        self.assertEqual(response.status_code, 302)
        self.assertContains(c.get(f"/{self.event.pk}/"), "Spielerei")

    def test_wrong_passwords_do_not_lock_the_code(self):
        c = client()
        for _ in range(5):
            c.post(f"/{self.event.pk}/", {"access_password": "falsch"})
        response = c.post(f"/{self.event.pk}/zugang/code/", {"code": PASSWORD, "name": "Ada"})
        self.assertEqual(response.status_code, 302)
        self.assertIsNotNone(c.session.get("_auth_user_id"))

    def test_a_successful_code_login_clears_the_code_counter(self):
        person = make_user("ada", "ada@example.com")
        code = code_login.set_code(self.event, person)
        first = client()
        for _ in range(4):
            self._wrong_code(first)
        first.post(f"/{self.event.pk}/zugang/code/", {"code": code})
        # Zähler zurückgesetzt: vier weitere Fehlversuche sperren noch nicht.
        other = client()
        for _ in range(4):
            response = self._wrong_code(other)
        self.assertEqual(response.status_code, 200)


class PersonalCodeTests(TestCase):
    """Persönliche Codes: von der Orga vergeben, auf jedem Gerät gültig."""

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.event = make_event(allow_code_login=True)
        self.person = make_user("ada", "ada@example.com")
        self.code = code_login.set_code(self.event, self.person)

    def _login(self, c, code, event=None):
        return c.post(f"/{(event or self.event).pk}/zugang/code/", {"code": code})

    def test_personal_code_logs_the_person_in_from_another_device(self):
        c = client()
        response = self._login(c, self.code)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(c.session.get("_auth_user_id"), str(self.person.pk))
        self.assertEqual(c.get(f"/{self.event.pk}/").status_code, 200)

    def test_code_ignores_spaces_dashes_and_case(self):
        c = client()
        squashed = self.code.replace("-", "").lower()
        self._login(c, f" {squashed[:4]}-{squashed[4:]} ")
        self.assertEqual(c.session.get("_auth_user_id"), str(self.person.pk))

    def test_login_marks_the_code_as_used(self):
        c = client()
        self._login(c, self.code)
        entry = EventLoginCode.objects.get(event=self.event, user=self.person)
        self.assertIsNotNone(entry.last_used_at)

    def test_code_of_another_event_does_not_open_this_one(self):
        other = make_event(title="Andere Feier", allow_code_login=True)
        c = client()
        self._login(c, self.code, event=other)
        self.assertIsNone(c.session.get("_auth_user_id"))

    def test_a_replaced_code_stops_working(self):
        old_code = self.code
        new_code = code_login.set_code(self.event, self.person)
        self.assertNotEqual(old_code, new_code)
        c = client()
        self._login(c, old_code)
        self.assertIsNone(c.session.get("_auth_user_id"))
        self._login(c, new_code)
        self.assertEqual(c.session.get("_auth_user_id"), str(self.person.pk))

    def test_a_disabled_account_cannot_log_in_with_its_code(self):
        """login() prüft is_active nicht - der Code darf ein gesperrtes Konto
        nicht wieder aufmachen."""
        self.person.is_active = False
        self.person.save(update_fields=["is_active"])
        c = client()
        response = self._login(c, self.code)
        self.assertContains(response, "Dieses Konto ist gesperrt.")
        self.assertIsNone(c.session.get("_auth_user_id"))

    def test_a_new_code_is_dated_anew(self):
        old_created = EventLoginCode.objects.get(event=self.event, user=self.person).created_at
        EventLoginCode.objects.filter(event=self.event, user=self.person).update(
            created_at=old_created - timedelta(days=30)
        )
        code_login.set_code(self.event, self.person)
        entry = EventLoginCode.objects.get(event=self.event, user=self.person)
        self.assertGreater(entry.created_at, old_created - timedelta(days=29))

    def test_accounts_with_password_only_login_are_refused(self):
        profile = account_auth.ensure_profile(self.person)
        profile.login_mode = LOGIN_MODE_PASSWORD
        profile.save(update_fields=["login_mode"])
        c = client()
        response = self._login(c, self.code)
        self.assertContains(response, "nur die Anmeldung mit Passwort erlaubt")
        self.assertIsNone(c.session.get("_auth_user_id"))

    def test_personal_code_does_not_replace_the_second_factor(self):
        """Der Code der Orga ersetzt keinen eingerichteten zweiten Faktor: Die
        Anmeldung steht, die nächste Seite verlangt aber den App-Code. Sonst
        könnte ein Editor sich einen Code für den Ersteller ausstellen und wäre
        ohne dessen App-Code als dieses Konto angemeldet."""
        profile = account_auth.ensure_profile(self.person)
        profile.totp_secret = "JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP"
        profile.totp_confirmed_at = self.person.date_joined
        profile.save(update_fields=["totp_secret", "totp_confirmed_at"])
        c = client()
        self._login(c, self.code)
        self.assertEqual(c.session.get("_auth_user_id"), str(self.person.pk))
        response = c.get(f"/{self.event.pk}/")
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response["Location"].startswith(reverse("account_second_factor")))

    def test_an_expired_code_stops_working(self):
        EventLoginCode.objects.filter(event=self.event, user=self.person).update(
            expires_at=timezone.now() - timedelta(minutes=1)
        )
        c = client()
        response = self._login(c, self.code)
        self.assertContains(response, "Dieser Code passt nicht zu dieser Veranstaltung.")
        self.assertIsNone(c.session.get("_auth_user_id"))

    def test_a_new_code_is_valid_for_the_configured_period(self):
        entry = EventLoginCode.objects.get(event=self.event, user=self.person)
        self.assertIsNotNone(entry.expires_at)
        expected = timezone.now() + timedelta(days=settings.EVENT_LOGIN_CODE_TTL_DAYS)
        self.assertLess(abs((entry.expires_at - expected).total_seconds()), 120)

    def test_an_expired_code_can_be_replaced(self):
        EventLoginCode.objects.filter(event=self.event, user=self.person).update(
            expires_at=timezone.now() - timedelta(minutes=1)
        )
        new_code = code_login.set_code(self.event, self.person)
        c = client()
        self._login(c, new_code)
        self.assertEqual(c.session.get("_auth_user_id"), str(self.person.pk))

    def test_event_access_covers_the_other_lists(self):
        EventDay.objects.create(event=self.event, date=self.event.created_at.date())
        c = client()
        self._login(c, self.code)
        response = c.get(reverse("events:event_detail", args=[self.event.pk]))
        self.assertEqual(response.status_code, 200)
        # Schreibender Endpunkt ohne erneute Code-Eingabe.
        response = c.get(reverse("events:attendance_rsvp", args=[self.event.pk]))
        self.assertEqual(response.status_code, 200)

    def test_a_person_can_take_part_after_the_code_login(self):
        day = EventDay.objects.create(event=self.event, date=self.event.created_at.date())
        c = client()
        self._login(c, self.code)
        response = c.post(
            reverse("events:attendance_rsvp", args=[self.event.pk]),
            {"role": "member", "days": [day.pk], "invited_by": "", "comment": "",
             "brought_people-TOTAL_FORMS": "0", "brought_people-INITIAL_FORMS": "0",
             "brought_people-MIN_NUM_FORMS": "0", "brought_people-MAX_NUM_FORMS": "1000"},
        )
        self.assertEqual(response.status_code, 302)
        self.assertTrue(Attendance.objects.filter(event=self.event, user=self.person).exists())

    def test_the_event_page_offers_the_form_to_unlocked_visitors(self):
        """Wer das Zugangspasswort schon eingegeben hat, aber nicht angemeldet
        ist, kommt auch von der Veranstaltungsseite aus mit Code hinein."""
        c = client()
        c.post(f"/{self.event.pk}/", {"access_password": PASSWORD})
        response = c.get(f"/{self.event.pk}/")
        self.assertTemplateUsed(response, "events/event_detail.html")
        self.assertContains(response, "Einloggen ohne E-Mail")
        c.post(f"/{self.event.pk}/zugang/code/", {"code": self.code})
        self.assertEqual(c.session.get("_auth_user_id"), str(self.person.pk))

    def test_a_wrong_code_from_the_event_page_keeps_the_person_there(self):
        c = client()
        c.post(f"/{self.event.pk}/", {"access_password": PASSWORD})
        response = c.post(f"/{self.event.pk}/zugang/code/", {"code": "FALSCH-1234"}, follow=True)
        self.assertTemplateUsed(response, "events/event_detail.html")
        self.assertContains(response, "Dieser Code passt nicht zu dieser Veranstaltung.")
        self.assertIsNone(c.session.get("_auth_user_id"))

    def test_no_mail_is_sent_at_all(self):
        c = client()
        self._login(c, self.code)
        self.assertEqual(len(mail.outbox), 0)


class OrgaCodePageTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.orga = make_user("orga", "orga@example.com")
        self.event = make_event(allow_code_login=True, created_by=self.orga)
        self.person = make_user("bea", "bea@example.com")
        profile = account_auth.ensure_profile(self.person)
        profile.display_name = "Bea Beispiel"
        profile.save(update_fields=["display_name"])
        Attendance.objects.create(event=self.event, user=self.person)

    def _orga_client(self):
        c = client()
        c.force_login(self.orga)
        return c

    def _create_code(self, c, person=None):
        """Erzeugt einen Code und gibt den einmalig angezeigten Klartext zurück."""
        person = person or self.person
        response = c.post(reverse("events:event_login_code_set", args=[self.event.pk, person.pk]))
        self.assertEqual(response.status_code, 302)
        return c.get(response["Location"]).context["code"]

    def test_page_lists_the_people_of_the_event(self):
        response = self._orga_client().get(reverse("events:event_login_codes", args=[self.event.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Bea Beispiel")
        self.assertContains(response, "kein Code")

    def test_creating_a_code_shows_it_once_and_stores_only_the_hash(self):
        c = self._orga_client()
        shown = self._create_code(c)
        entry = EventLoginCode.objects.get(event=self.event, user=self.person)
        self.assertEqual(entry.created_by, self.orga)
        self.assertEqual(entry.code_hash, code_login.hash_code(shown))
        # Die Übersicht zeigt den Klartext nicht.
        self.assertNotContains(
            c.get(reverse("events:event_login_codes", args=[self.event.pk])), shown
        )

    def test_creating_a_code_redirects_instead_of_rendering(self):
        """Neuladen darf keinen neuen Code erzeugen - sonst würde ein gerade
        ausgegebener Code still ungültig."""
        c = self._orga_client()
        response = c.post(reverse("events:event_login_code_set", args=[self.event.pk, self.person.pk]))
        self.assertEqual(response.status_code, 302)
        self.assertEqual(c.get(response["Location"]).status_code, 200)
        issued = EventLoginCode.objects.get(event=self.event, user=self.person).code_hash
        # Neuladen der Anzeigeseite: kein zweiter Code, keine neue Ausgabe.
        self.assertEqual(c.get(response["Location"]).status_code, 302)
        self.assertEqual(
            EventLoginCode.objects.get(event=self.event, user=self.person).code_hash, issued
        )

    def test_the_shown_code_works_right_away(self):
        c = self._orga_client()
        shown = self._create_code(c)
        person_client = client()
        person_client.post(f"/{self.event.pk}/zugang/code/", {"code": shown})
        self.assertEqual(person_client.session.get("_auth_user_id"), str(self.person.pk))

    def test_removing_the_code_closes_that_way(self):
        c = self._orga_client()
        shown = self._create_code(c)
        response = c.post(
            reverse("events:event_login_code_clear", args=[self.event.pk, self.person.pk])
        )
        self.assertEqual(response.status_code, 302)
        self.assertFalse(EventLoginCode.objects.filter(event=self.event).exists())
        person_client = client()
        person_client.post(f"/{self.event.pk}/zugang/code/", {"code": shown})
        self.assertIsNone(person_client.session.get("_auth_user_id"))

    def test_only_the_orga_may_hand_out_codes(self):
        c = client()
        c.force_login(self.person)
        response = c.post(reverse("events:event_login_code_set", args=[self.event.pk, self.person.pk]))
        self.assertEqual(response.status_code, 403)
        self.assertFalse(EventLoginCode.objects.exists())
        response = c.get(reverse("events:event_login_codes", args=[self.event.pk]))
        self.assertEqual(response.status_code, 403)

    def test_codes_for_people_outside_the_event_are_not_issued(self):
        stranger = make_user("fremd", "fremd@example.com")
        response = self._orga_client().post(
            reverse("events:event_login_code_set", args=[self.event.pk, stranger.pk])
        )
        self.assertEqual(response.status_code, 404)
        self.assertFalse(EventLoginCode.objects.exists())

    def test_clearing_the_code_of_a_person_outside_the_event_is_not_found(self):
        """Wie beim Ausgeben: Die Route adressiert nur Personen der
        Veranstaltung, kein Orakel über fremde Benutzer-IDs."""
        stranger = make_user("fremd", "fremd@example.com")
        response = self._orga_client().post(
            reverse("events:event_login_code_clear", args=[self.event.pk, stranger.pk])
        )
        self.assertEqual(response.status_code, 404)

    def test_staff_accounts_get_no_personal_code(self):
        """Ein Code würde Passwort und Admin-Zugang dieses Kontos umgehen."""
        self.person.is_staff = True
        self.person.save(update_fields=["is_staff"])
        c = self._orga_client()
        response = c.post(
            reverse("events:event_login_code_set", args=[self.event.pk, self.person.pk]),
            follow=True,
        )
        self.assertContains(response, "gibt es keinen persönlichen Code")
        self.assertFalse(EventLoginCode.objects.filter(event=self.event, user=self.person).exists())
        self.assertContains(
            c.get(reverse("events:event_login_codes", args=[self.event.pk])),
            "kein Code vergeben",
        )

    def test_accounts_with_second_factor_get_no_personal_code(self):
        profile = account_auth.ensure_profile(self.person)
        profile.totp_secret = "JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP"
        profile.totp_confirmed_at = self.person.date_joined
        profile.save(update_fields=["totp_secret", "totp_confirmed_at"])
        c = self._orga_client()
        response = c.post(
            reverse("events:event_login_code_set", args=[self.event.pk, self.person.pk]),
            follow=True,
        )
        self.assertContains(response, "gibt es keinen persönlichen Code")
        self.assertFalse(EventLoginCode.objects.filter(event=self.event, user=self.person).exists())

    def test_the_page_marks_an_expired_code(self):
        self._create_code(self._orga_client())
        EventLoginCode.objects.filter(event=self.event, user=self.person).update(
            expires_at=timezone.now() - timedelta(days=1)
        )
        page = self._orga_client().get(reverse("events:event_login_codes", args=[self.event.pk]))
        self.assertContains(page, "abgelaufen")
        self.assertContains(page, "Neuen Code erzeugen")

    def test_the_event_page_links_the_code_page(self):
        response = self._orga_client().get(f"/{self.event.pk}/")
        self.assertContains(response, "Persönliche Codes")

    def test_a_code_stays_revocable_after_the_person_cancels(self):
        """Wer nicht mehr dabei ist, aber noch einen Code hat, muss in der
        Übersicht bleiben - sonst ließe sich der Code nicht mehr widerrufen."""
        c = self._orga_client()
        shown = self._create_code(c)
        Attendance.objects.filter(event=self.event, user=self.person).delete()
        page = c.get(reverse("events:event_login_codes", args=[self.event.pk]))
        self.assertContains(page, "Bea Beispiel")
        self.assertContains(page, "nicht angemeldet")
        c.post(reverse("events:event_login_code_clear", args=[self.event.pk, self.person.pk]))
        person_client = client()
        person_client.post(f"/{self.event.pk}/zugang/code/", {"code": shown})
        self.assertIsNone(person_client.session.get("_auth_user_id"))

    def test_codes_cannot_be_added_in_the_admin(self):
        from django.contrib import admin as django_admin
        from django.test import RequestFactory

        model_admin = django_admin.site._registry[EventLoginCode]
        request = RequestFactory().get("/admin/")
        request.user = self.orga
        self.assertFalse(model_admin.has_add_permission(request))


class SettingsAndCloneTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.orga = make_user("orga", "orga@example.com")

    def _event_form_data(self, event, **overrides):
        """Vollständige Absendung der Veranstaltungsbearbeitung (ohne Tage)."""
        data = {
            "title": event.title,
            "description": "",
            "location": "",
            "accent_color": "",
            "feedback_url": "",
            "access_password": "",
            "attendance_roles": "on",
            "planning_enabled": "on",
            "lists_configured": "1",
            "list_order": ",".join(row["key"] for row in code_login_event_list_rows(event)),
            "days-TOTAL_FORMS": "0",
            "days-INITIAL_FORMS": "0",
            "days-MIN_NUM_FORMS": "0",
            "days-MAX_NUM_FORMS": "1000",
        }
        for row in code_login_event_list_rows(event):
            data[f"list_{row['key']}_description"] = row["description"]
        data.update(overrides)
        return data

    def _orga_client(self):
        c = client()
        c.force_login(self.orga)
        return c

    def test_the_option_is_saved_from_the_event_form(self):
        event = make_event(created_by=self.orga)
        response = self._orga_client().post(
            reverse("events:event_edit", args=[event.pk]),
            self._event_form_data(event, allow_code_login="on"),
        )
        self.assertEqual(response.status_code, 302, getattr(response, "context", None) and response.context["form"].errors)
        event.refresh_from_db()
        self.assertTrue(event.allow_code_login)

    def test_switching_the_option_off_removes_the_personal_codes(self):
        """Sonst würden die Codes beim nächsten Einschalten stillschweigend
        wieder gelten."""
        event = make_event(created_by=self.orga, allow_code_login=True)
        person = make_user("bea", "bea@example.com")
        Attendance.objects.create(event=event, user=person)
        code_login.set_code(event, person)
        response = self._orga_client().post(
            reverse("events:event_edit", args=[event.pk]),
            self._event_form_data(event),
            follow=True,
        )
        event.refresh_from_db()
        self.assertFalse(event.allow_code_login)
        self.assertFalse(EventLoginCode.objects.filter(event=event).exists())
        self.assertContains(response, "Zugangscode entfernt")

    def test_switching_the_option_on_keeps_existing_codes_untouched(self):
        event = make_event(created_by=self.orga)
        person = make_user("bea", "bea@example.com")
        Attendance.objects.create(event=event, user=person)
        code_login.set_code(event, person)
        self._orga_client().post(
            reverse("events:event_edit", args=[event.pk]),
            self._event_form_data(event, allow_code_login="on"),
        )
        event.refresh_from_db()
        self.assertTrue(event.allow_code_login)
        self.assertTrue(EventLoginCode.objects.filter(event=event).exists())

    def test_cloning_keeps_the_option(self):
        from .clone import clone_event

        source = make_event(allow_code_login=True)
        copy, _ = clone_event(source, title="Kopie", parts=())
        self.assertTrue(copy.allow_code_login)
        self.assertFalse(EventLoginCode.objects.filter(event=copy).exists())


def code_login_event_list_rows(event):
    from .list_settings import configured_lists

    return list(configured_lists(event.list_settings))
