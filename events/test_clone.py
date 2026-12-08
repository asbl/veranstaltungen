import datetime
import tempfile
from io import StringIO

from django.contrib.auth.models import Permission
from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings
from django.urls import reverse

from .clone import clone_event
from .forms import EventCloneForm
from .models import (
    Attendance,
    Duty,
    Event,
    EventDay,
    GameBringClaim,
    GameEntry,
    Idea,
    ListAttachment,
    PlanningItem,
    PotluckClaim,
    PotluckItem,
    Slot,
)


class CloneTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_user(username="orga")
        self.member = get_user_model().objects.create_user(username="mitglied")
        self.event = Event.objects.create(
            title="Sommerspielerei",
            description="Ein Wochenende mit Spielen",
            location="Bürgerhaus",
            allow_surprise_guests=True,
            attendance_roles=False,
            created_by=self.owner,
            list_settings=[{"key": "attendance", "enabled": True, "description": "Wer kommt"}],
        )
        self.event.set_access_password("einladungscode")
        self.event.save()
        self.event.editors.set([self.owner])
        self.day = EventDay.objects.create(
            event=self.event, date=datetime.date(2026, 6, 12), start_time=datetime.time(10), end_time=datetime.time(18)
        )
        EventDay.objects.create(event=self.event, date=datetime.date(2026, 6, 14))
        Duty.objects.create(event=self.event, title="Kasse", day=self.day, needed_people=2, created_by=self.owner)
        Slot.objects.create(
            event=self.event, day=self.day, title="Catan-Turnier",
            start_time=datetime.time(11), end_time=datetime.time(13), max_participants=8, created_by=self.owner,
        )
        self.game = GameEntry.objects.create(event=self.event, name="Catan", type="bring", min_players=3, created_by=self.owner)
        GameBringClaim.objects.create(game=self.game, user=self.member)
        self.item = PotluckItem.objects.create(event=self.event, title="Salat", needed_quantity=4, created_by=self.owner)
        PotluckClaim.objects.create(item=self.item, user=self.member, quantity=1)
        PlanningItem.objects.create(
            event=self.event, category="orga", title="Schlüssel abholen", status="done",
            people="Anna", due_date=datetime.date(2026, 6, 1), published_on=datetime.date(2026, 5, 1),
            publication_url="https://example.org/werbung",
        )
        Attendance.objects.create(event=self.event, user=self.member, role="member")
        Idea(event=self.event, text="Mehr Kartenspiele", author=self.member).save()

    def test_clone_takes_structure_and_leaves_people_behind(self):
        clone, counts = clone_event(self.event, title="Neujahrsspielerei-27", first_day=datetime.date(2027, 1, 2), created_by=self.owner)

        self.assertEqual(clone.title, "Neujahrsspielerei-27")
        self.assertEqual(clone.description, self.event.description)
        self.assertEqual(clone.location, "Bürgerhaus")
        self.assertTrue(clone.allow_surprise_guests)
        self.assertFalse(clone.attendance_roles)
        self.assertEqual(clone.list_settings, self.event.list_settings)
        self.assertTrue(clone.check_access_password("einladungscode"))
        self.assertEqual(list(clone.editors.all()), [self.owner])
        self.assertEqual(clone.created_by, self.owner)

        # Tage: gleicher Abstand, erster Tag verschoben
        self.assertEqual([day.date for day in clone.days.all()], [datetime.date(2027, 1, 2), datetime.date(2027, 1, 4)])
        self.assertEqual(clone.days.first().start_time, datetime.time(10))

        # Inhalte ohne die Zusagen von Personen
        self.assertEqual([duty.title for duty in clone.duties.all()], ["Kasse"])
        self.assertEqual(clone.duties.first().day, clone.days.first())
        self.assertEqual([slot.title for slot in clone.slots.all()], ["Catan-Turnier"])
        self.assertEqual([game.name for game in clone.games.all()], ["Catan"])
        self.assertEqual(clone.games.first().bring_claims.count(), 0)
        self.assertEqual([item.title for item in clone.potluck_items.all()], ["Salat"])
        self.assertEqual(clone.potluck_items.first().claims.count(), 0)

        planning = clone.planning_items.get()
        self.assertEqual(planning.status, "open")
        self.assertEqual(planning.people, "")
        self.assertEqual(planning.last_done_by, "Anna")
        self.assertEqual(planning.due_date, datetime.date(2026, 12, 22))
        self.assertIsNone(planning.published_on)
        self.assertEqual(planning.publication_url, "")

        # Personen und ihre Beiträge bleiben bei der Vorlage
        self.assertEqual(clone.attendances.count(), 0)
        self.assertEqual(clone.ideas.count(), 0)
        self.assertEqual(self.event.attendances.count(), 1)
        self.assertEqual(self.event.ideas.count(), 1)
        self.assertEqual(self.event.games.first().bring_claims.count(), 1)

        self.assertEqual(counts["days"], 2)
        self.assertEqual(counts["games"], 1)
        self.assertEqual(counts["planning"], 1)
        self.assertEqual(clone.orga_action_logs.first().description, 'Als Kopie von „Sommerspielerei“ angelegt')

    def test_parts_are_optional(self):
        clone, counts = clone_event(self.event, title="Nur Spiele", parts=("games",))

        self.assertEqual(clone.days.count(), 0)
        self.assertEqual(clone.duties.count(), 0)
        self.assertEqual(clone.slots.count(), 0)
        self.assertEqual(clone.potluck_items.count(), 0)
        self.assertEqual(clone.planning_items.count(), 0)
        self.assertEqual(clone.editors.count(), 0)
        self.assertEqual(clone.list_settings, [])
        self.assertEqual(clone.games.count(), 1)
        self.assertEqual(counts["games"], 1)
        # Übernommen werden weiterhin Beschreibung, Optionen und Zugangspasswort.
        self.assertTrue(clone.check_access_password("einladungscode"))

    def test_clone_needs_first_day_for_days_and_days_for_slots(self):
        with self.assertRaises(ValueError):
            clone_event(self.event, title="Ohne Tag", parts=("days",))
        with self.assertRaises(ValueError):
            clone_event(self.event, title="Ohne Tage", parts=("slots",), first_day=datetime.date(2027, 1, 2))

    @override_settings(MEDIA_ROOT=tempfile.mkdtemp())
    def test_list_attachments_are_copied(self):
        attachment = ListAttachment(event=self.event, list_key="attendance", original_name="plan.png")
        attachment.file.save("plan.png", ContentFile(b"\x89PNG\r\n\x1a\n"), save=True)

        clone, counts = clone_event(self.event, title="Kopie", parts=("lists",))

        copied = clone.list_attachments.get()
        self.assertEqual(copied.original_name, "plan.png")
        self.assertNotEqual(copied.file.name, attachment.file.name)
        self.assertEqual(copied.file.read(), b"\x89PNG\r\n\x1a\n")
        self.assertEqual(counts["lists"], 1)

    @override_settings(MEDIA_ROOT=tempfile.mkdtemp())
    def test_missing_attachment_file_is_skipped(self):
        attachment = ListAttachment(event=self.event, list_key="attendance", original_name="weg.png")
        attachment.file.save("weg.png", ContentFile(b"\x89PNG\r\n\x1a\n"), save=True)
        attachment.file.storage.delete(attachment.file.name)

        clone, counts = clone_event(self.event, title="Kopie", parts=("lists",))

        self.assertEqual(clone.list_attachments.count(), 0)
        self.assertEqual(counts["lists"], 0)


class CloneViewTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_user(username="orga")
        self.stranger = get_user_model().objects.create_user(username="fremd")
        self.owner.user_permissions.add(Permission.objects.get(content_type__app_label='events', codename='add_event'))
        self.event = Event.objects.create(title="Sommerspielerei", created_by=self.owner)
        self.event.set_access_password("einladungscode")
        self.event.save()
        EventDay.objects.create(event=self.event, date=datetime.date(2026, 6, 12))

    def test_form_page_is_only_for_the_orga(self):
        url = reverse("events:event_clone", args=[self.event.pk])
        self.client.force_login(self.stranger)
        blocked = self.client.get(url)
        # Ohne Freischaltung zur Zugangsseite, mit Freischaltung ohne Orga-Recht 403.
        self.assertIn(blocked.status_code, (302, 403))
        self.assertNotIn(b"Sommerspielerei (Kopie)", blocked.content)
        self.client.force_login(self.owner)
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Sommerspielerei (Kopie)")

    def test_post_creates_the_copy_and_redirects_to_it(self):
        self.client.force_login(self.owner)
        response = self.client.post(
            reverse("events:event_clone", args=[self.event.pk]),
            {"title": "Neujahrsspielerei-27", "first_day": "2027-01-02", "copy_days": "on", "copy_orga": "on"},
        )
        clone = Event.objects.get(title="Neujahrsspielerei-27")
        self.assertRedirects(response, reverse("events:event_detail", args=[clone.pk]))
        self.assertEqual(clone.days.first().date, datetime.date(2027, 1, 2))
        self.assertEqual(clone.created_by, self.owner)

    def test_form_requires_first_day_when_days_are_copied(self):
        form = EventCloneForm({"title": "Kopie", "copy_days": "on"}, source=self.event)
        self.assertFalse(form.is_valid())
        self.assertIn("first_day", form.errors)

    def test_form_rejects_slots_without_days(self):
        form = EventCloneForm(
            {"title": "Kopie", "copy_slots": "on", "first_day": "2027-01-02"}, source=self.event
        )
        self.assertFalse(form.is_valid())
        self.assertIn("copy_slots", form.errors)

    def test_form_proposes_the_day_after_the_source(self):
        form = EventCloneForm(source=self.event)
        self.assertEqual(form.fields["first_day"].initial, datetime.date(2026, 6, 13))
        self.assertEqual(form.fields["title"].initial, "Sommerspielerei (Kopie)")


class CloneCommandTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_user(username="orga")
        self.event = Event.objects.create(title="Sommerspielerei", created_by=self.owner)
        EventDay.objects.create(event=self.event, date=datetime.date(2026, 6, 12))
        GameEntry.objects.create(event=self.event, name="Catan")

    def test_command_finds_the_source_by_title(self):
        out = StringIO()
        call_command(
            "clone_event", "Sommerspielerei", "--title", "Neujahrsspielerei-27",
            "--first-day", "2027-01-02", "--owner", "orga", "--without", "planning", stdout=out,
        )
        clone = Event.objects.get(title="Neujahrsspielerei-27")
        self.assertEqual(clone.days.first().date, datetime.date(2027, 1, 2))
        self.assertEqual(clone.games.count(), 1)
        self.assertEqual(clone.created_by, self.owner)
        self.assertIn("Neujahrsspielerei-27", out.getvalue())

    def test_command_reports_missing_and_ambiguous_sources(self):
        with self.assertRaises(CommandError):
            call_command("clone_event", "Unbekannt", "--title", "Kopie", stdout=StringIO())
        # Gleicher Titel zweimal: die Vorlage ist erst mit einer ID eindeutig.
        Event.objects.create(title="Sommerspielerei")
        with self.assertRaises(CommandError):
            call_command("clone_event", "Sommerspielerei", "--title", "Kopie",
                         "--first-day", "2027-01-02", stdout=StringIO())

    def test_command_needs_a_first_day_for_days(self):
        with self.assertRaises(CommandError):
            call_command("clone_event", str(self.event.pk), "--title", "Kopie", stdout=StringIO())
