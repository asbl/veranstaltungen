from datetime import date
from io import BytesIO

import openpyxl
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from .forms import AttendanceForm, EventForm
from .models import Attendance, BroughtPerson, Event, EventDay


class AttendanceRolesTests(TestCase):
    """Option „Mitglieder und Nichtmitglieder unterscheiden“ je Veranstaltung."""

    def setUp(self):
        User = get_user_model()
        self.orga = User.objects.create_user(username="orga")
        self.guest = User.objects.create_user(username="gast")
        self.event = Event.objects.create(title="Betriebsfeier", created_by=self.orga)
        self.day = EventDay.objects.create(event=self.event, date=date(2030, 5, 1))
        self.detail = reverse("events:event_detail", args=[self.event.pk])
        self.client.force_login(self.orga)
        self.konten = 0

    def switch_off(self):
        self.event.attendance_roles = False
        self.event.save()

    def announce(self, role="member", invited_by="", name="Testperson"):
        user = get_user_model().objects.create_user(username=f"konto{self.konten}")
        self.konten += 1
        attendance = Attendance.objects.create(
            event=self.event, user=user, name=name, role=role, invited_by=invited_by
        )
        attendance.days.add(self.day)
        return attendance

    def test_option_is_on_by_default_and_can_be_set_in_event_form(self):
        self.assertTrue(Event.objects.create(title="Neu").attendance_roles)
        self.assertIn("attendance_roles", EventForm().fields)

    def test_event_form_saves_the_option(self):
        form = EventForm(
            data={
                "title": "Neu",
                "access_password": "geheim",
                "list_order": "",
                "attendance_roles": "",
            },
            instance=self.event,
        )
        self.assertTrue(form.is_valid(), form.errors)
        self.assertFalse(form.save().attendance_roles)

    def test_instance_default_applies_to_new_events_only(self):
        self.assertTrue(EventForm().initial.get("attendance_roles", True))
        with self.settings(ATTENDANCE_ROLES_DEFAULT=False):
            self.assertFalse(EventForm().initial["attendance_roles"])
            # Eine bestehende Veranstaltung behält ihren gespeicherten Wert.
            self.assertTrue(EventForm(instance=self.event).initial.get("attendance_roles", True))

    def test_attendance_list_separates_roles_by_default(self):
        self.announce(role="member", name="Mitglied A")
        self.announce(role="guest", invited_by="Mitglied A", name="Gast B")

        page = self.client.get(self.detail)

        self.assertContains(page, "1 Mitglieder · 1 Nichtmitglieder")
        self.assertContains(page, "(Mitglied)")
        self.assertContains(page, "(Nichtmitglied, über Mitglied A)", html=False)

    def test_attendance_list_shows_one_list_without_roles(self):
        self.switch_off()
        self.announce(role="member", name="Mitglied A")
        self.announce(role="guest", invited_by="Mitglied A", name="Gast B")

        page = self.client.get(self.detail)

        self.assertContains(page, "2 gesamt")
        self.assertContains(page, "Mitglied A")
        self.assertContains(page, "Gast B")
        self.assertNotContains(page, "Mitglieder")
        self.assertNotContains(page, "Nichtmitglieder")
        self.assertNotContains(page, "(Mitglied)")
        self.assertNotContains(page, "über Mitglied A")

    def test_orga_panel_hides_role_filter_and_status(self):
        self.announce(role="guest", invited_by="Mitglied A", name="Gast B")
        self.assertContains(self.client.get(self.detail), "attendance-role-filter")

        self.switch_off()
        page = self.client.get(self.detail)

        self.assertNotContains(page, "attendance-role-filter")
        self.assertNotContains(page, "Nur Mitglieder")
        self.assertNotContains(page, "Sortieren: Status")
        self.assertNotContains(page, "eingeladen durch Mitglied A")

    def test_rsvp_form_asks_for_status_only_with_roles(self):
        client_form = AttendanceForm(event=self.event)
        self.assertIn("role", client_form.fields)
        self.assertIn("invited_by", client_form.fields)

        self.switch_off()
        form = AttendanceForm(event=self.event)

        self.assertNotIn("role", form.fields)
        self.assertNotIn("invited_by", form.fields)

    def test_single_day_is_hidden_and_assigned_to_the_attendee_and_guests(self):
        self.switch_off()
        url = reverse("events:attendance_rsvp", args=[self.event.pk])
        page = self.client.get(url)
        self.assertNotContains(page, 'name="days"')
        self.assertNotContains(page, 'name="brought_people-0-days"')
        self.assertNotContains(page, 'name="brought_people-__prefix__-days"')
        self.assertContains(page, "Optional: Weitere Gäste/Familienmitglieder")
        self.assertNotContains(page, "trägst du unten jeweils als eigene Person ein")

        response = self.client.post(url, {
            "brought_people-TOTAL_FORMS": "2",
            "brought_people-INITIAL_FORMS": "0",
            "brought_people-1-name": "Begleitung",
        })

        self.assertRedirects(response, self.detail + "#attendance-section")
        attendance = Attendance.objects.get(event=self.event, user=self.orga)
        self.assertEqual(list(attendance.days.all()), [self.day])
        self.assertEqual(list(attendance.brought_people.get().days.all()), [self.day])

    def test_single_day_is_assigned_when_editing_a_guest_with_no_saved_day(self):
        self.switch_off()
        attendance = self.announce()
        person = attendance.brought_people.create(name="Begleitung")
        url = reverse("events:attendance_edit", args=[attendance.pk])

        response = self.client.post(url, {
            "brought_people-TOTAL_FORMS": "1",
            "brought_people-INITIAL_FORMS": "1",
            "brought_people-0-id": str(person.pk),
            "brought_people-0-name": person.name,
        })

        self.assertRedirects(response, self.detail + "#attendance-section")
        self.assertEqual(list(person.days.all()), [self.day])

    def test_multiple_days_stay_visible_for_the_attendee_and_guests(self):
        EventDay.objects.create(event=self.event, date=date(2030, 5, 2))
        page = self.client.get(reverse("events:attendance_rsvp", args=[self.event.pk]))
        self.assertContains(page, 'name="days"')
        self.assertContains(page, 'name="brought_people-0-days"')
        self.assertContains(page, 'name="brought_people-__prefix__-days"')

    def test_rsvp_without_roles_accepts_a_signup_without_status(self):
        self.switch_off()
        response = self.client.post(
            reverse("events:attendance_rsvp", args=[self.event.pk]),
            {
                "days": [self.day.pk],
                "comment": "",
                "brought_people-TOTAL_FORMS": "1",
                "brought_people-INITIAL_FORMS": "0",
                "brought_people-MIN_NUM_FORMS": "0",
                "brought_people-MAX_NUM_FORMS": "1000",
                "brought_people-0-name": "Begleitung",
                "brought_people-0-days": [self.day.pk],
            },
        )

        self.assertEqual(response.status_code, 302)
        attendance = Attendance.objects.get(event=self.event, user=self.orga)
        self.assertEqual(attendance.role, "member")
        person = attendance.brought_people.get()
        self.assertEqual(person.name, "Begleitung")
        # Mitgebrachte Personen tragen ohne die Option keinen Status.
        self.assertEqual(person.role, "guest")

    def test_stored_roles_come_back_when_the_option_is_switched_on_again(self):
        attendance = self.announce(role="guest", invited_by="Mitglied A", name="Gast B")
        self.switch_off()
        self.event.attendance_roles = True
        self.event.save()

        page = self.client.get(self.detail)

        self.assertContains(page, "(Nichtmitglied, über Mitglied A)", html=False)
        self.assertEqual(Attendance.objects.get(pk=attendance.pk).role, "guest")

    def test_excel_export_keeps_status_only_with_roles(self):
        self.announce(role="guest", invited_by="Mitglied A", name="Gast B")
        url = reverse("events:day_attendance_export", args=[self.day.pk])

        sheet = openpyxl.load_workbook(BytesIO(self.client.get(url).content)).active
        self.assertIn("Status", [cell.value for cell in sheet[1]])
        self.assertIn("Nichtmitglied", str(list(sheet.values)))

        self.switch_off()
        sheet = openpyxl.load_workbook(BytesIO(self.client.get(url).content)).active

        self.assertEqual([cell.value for cell in sheet[1]], ["Name", "Eingeladen durch / mitgebracht von", "Kommentar zur Anmeldung"])
        self.assertNotIn("Nichtmitglied", str(list(sheet.values)))

    def test_additional_people_need_no_status_in_the_form(self):
        self.switch_off()
        attendance = self.announce(role="member", name="Mitglied A")
        # Das Formular der Orga zeigt für mitgebrachte Personen keinen Status.
        page = self.client.get(reverse("events:attendance_edit", args=[attendance.pk]))

        self.assertNotContains(page, 'name="brought_people-0-role"')
        self.assertNotContains(page, '<th>Status')

    def test_brought_person_role_is_hidden_in_orga_panel(self):
        attendance = self.announce(role="member", name="Mitglied A")
        person = BroughtPerson.objects.create(attendance=attendance, name="Kind", role="guest")
        person.days.add(self.day)
        self.assertContains(self.client.get(self.detail), "Kind (Nichtmitglied)")

        self.switch_off()

        self.assertNotContains(self.client.get(self.detail), "(Nichtmitglied)")
