from datetime import date
from io import BytesIO

import openpyxl
from django.contrib.auth import get_user_model
from django.contrib.admin.sites import site
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from .forms import EventForm
from .models import (
    Attendance, BroughtPerson, Duty, DutySignup, Event, EventDay, EventVisit, GameBringClaim, GameEntry,
    GameExplainClaim, GameInterest, IdeaComment, Idea, PotluckClaim, PotluckItem, Slot, SlotSignup, UserProfile,
)

LABEL = "Überraschungsgast"
SECRET = "Geheimgard"


class SurpriseGuestTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.orga = User.objects.create_user(username="orga")
        self.other = User.objects.create_user(username="andere")
        self.guest = User.objects.create_user(username=SECRET.lower())
        UserProfile.objects.create(user=self.guest, display_name=SECRET)
        self.event = Event.objects.create(title="Feier", created_by=self.orga, allow_surprise_guests=True)
        self.day = EventDay.objects.create(event=self.event, date=date(2030, 1, 1))
        self.detail = reverse("events:event_detail", args=[self.event.pk])

    def rsvp(self, **extra):
        self.client.force_login(self.guest)
        data = {
            "role": "guest", "days": [self.day.pk], "invited_by": "", "comment": "",
            "brought_people-TOTAL_FORMS": "0", "brought_people-INITIAL_FORMS": "0", **extra,
        }
        return self.client.post(reverse("events:attendance_rsvp", args=[self.event.pk]), data)

    def surprise(self):
        attendance = Attendance.objects.create(
            event=self.event, user=self.guest, name=SECRET, role="guest", is_surprise=True, surprise_name=SECRET,
            invited_by=SECRET + "freundin", comment=SECRET + "kommentar",
        )
        attendance.days.add(self.day)
        person = BroughtPerson.objects.create(attendance=attendance, name=SECRET + "kind")
        person.days.add(self.day)
        return attendance

    def commit(self):
        item = PotluckItem.objects.create(event=self.event, title="Salat", created_by=self.guest)
        game = GameEntry.objects.create(event=self.event, name="Skat", created_by=self.guest)
        duty = Duty.objects.create(event=self.event, title="Theke", day=self.day, created_by=self.guest)
        slot = Slot.objects.create(event=self.event, day=self.day, title="Workshop", start_time="10:00", end_time="11:00", max_participants=5)
        return [
            PotluckClaim.objects.create(item=item, user=self.guest),
            GameBringClaim.objects.create(game=game, user=self.guest),
            GameExplainClaim.objects.create(game=game, user=self.guest),
            GameInterest.objects.create(game=game, user=self.guest),
            DutySignup.objects.create(duty=duty, user=self.guest),
            SlotSignup.objects.create(slot=slot, user=self.guest),
        ]

    def test_option_is_off_by_default_and_can_be_set_in_event_form(self):
        self.assertFalse(Event.objects.create(title="Neu").allow_surprise_guests)
        self.assertIn("allow_surprise_guests", EventForm().fields)
        self.event.allow_surprise_guests = False
        self.event.save()
        self.client.force_login(self.guest)
        page = self.client.get(reverse("events:attendance_rsvp", args=[self.event.pk]))
        self.assertNotContains(page, 'name="is_surprise"')
        self.rsvp(is_surprise="on", surprise_name=SECRET)
        self.assertFalse(Attendance.objects.get().is_surprise)

    def test_announcing_requires_name_and_can_be_withdrawn(self):
        self.client.force_login(self.guest)
        page = self.client.get(reverse("events:attendance_rsvp", args=[self.event.pk]))
        self.assertContains(page, f'value="{SECRET}"')
        self.assertContains(self.rsvp(is_surprise="on", surprise_name=" "), "deinen Namen an")
        self.assertFalse(Attendance.objects.exists())
        self.rsvp(is_surprise="on", surprise_name=SECRET)
        attendance = Attendance.objects.get()
        self.assertTrue(attendance.is_surprise)
        self.assertEqual(attendance.surprise_name, SECRET)
        self.rsvp()
        attendance.refresh_from_db()
        self.assertFalse(attendance.is_surprise)
        self.assertEqual(attendance.surprise_name, "")
        self.assertEqual(attendance.display_name, SECRET)

    def test_hidden_from_everyone_on_all_pages(self):
        self.surprise()
        self.commit()
        before = timezone.now() - timezone.timedelta(days=1)
        for user in (self.other, self.orga):
            EventVisit.objects.create(event=self.event, user=user, last_visited_at=before)
            self.client.force_login(user)
            names = ["event_detail", "potluck_print", "duty_print", "game_explain_print"]
            for name in names:
                page = self.client.get(reverse(f"events:{name}", args=[self.event.pk]))
                self.assertEqual(page.status_code, 200)
                self.assertContains(page, LABEL)
                self.assertNotIn(SECRET.lower(), page.content.decode().lower(), (name, user))
                self.assertNotContains(page, f'data-user-profile-id="{self.guest.pk}"')
                if name == "event_detail":
                    self.assertEqual(page.context["event_user_profiles"], {})
                    self.assertTrue(page.context["recent_changes"])
        self.client.logout()
        self.assertNotIn(SECRET.lower(), self.client.get(self.detail).content.decode().lower())

    def test_stays_hidden_after_option_is_switched_off(self):
        self.surprise()
        Event.objects.update(allow_surprise_guests=False)
        self.client.force_login(self.orga)
        self.assertNotIn(SECRET.lower(), self.client.get(self.detail).content.decode().lower())

    def test_hidden_in_explain_response(self):
        self.surprise()
        self.commit()
        self.client.force_login(self.other)
        game = GameEntry.objects.get()
        url = reverse("events:game_explain_claim_set", args=[game.pk])
        response = self.client.post(url, {"explain": "1"}, HTTP_ACCEPT="application/json")
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(SECRET.lower(), response.content.decode().lower())

    def test_comments_keep_the_name_without_linking_commitments(self):
        self.surprise()
        self.commit()
        idea = Idea.objects.create(event=self.event, text="Idee", author=self.orga)
        IdeaComment.objects.create(idea=idea, author=self.guest, text="Hallo")
        page = self.client.get(self.detail)
        self.assertContains(page, SECRET)
        self.assertEqual(page.context["event_user_profiles"], {})

    def test_excel_export_is_hidden(self):
        self.surprise()
        self.client.force_login(self.orga)
        response = self.client.get(reverse("events:day_attendance_export", args=[self.day.pk]))
        sheet = openpyxl.load_workbook(BytesIO(response.content)).active
        text = str(list(sheet.values))
        self.assertIn(LABEL, text)
        self.assertNotIn(SECRET.lower(), text.lower())

    def test_reveal_needs_orga_and_confirmation_and_is_logged(self):
        attendance = self.surprise()
        url = reverse("events:surprise_guest_reveal", args=[attendance.pk])
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(url).status_code, 403)
        self.assertEqual(self.client.post(url).status_code, 403)
        self.client.force_login(self.orga)
        self.assertContains(self.client.get(self.detail), url)
        self.assertNotContains(self.client.get(url), SECRET)
        self.assertEqual(self.event.orga_action_logs.count(), 0)
        page = self.client.post(url)
        self.assertContains(page, SECRET)
        self.assertEqual(page["Cache-Control"], "no-store")
        log = self.event.orga_action_logs.get()
        self.assertEqual(log.actor, self.orga)
        self.assertNotIn(SECRET, log.description)
        self.assertNotContains(self.client.get(self.detail), SECRET)

    def test_orga_cannot_edit_but_delete_without_learning_the_name(self):
        attendance = self.surprise()
        self.commit()
        self.client.force_login(self.orga)
        edit = reverse("events:attendance_edit", args=[attendance.pk])
        self.assertEqual(self.client.get(edit).status_code, 403)
        self.assertEqual(self.client.post(edit, {}).status_code, 403)
        for person in attendance.brought_people.all():
            self.client.post(reverse("events:brought_person_cancel", args=[person.pk]))
        for signup, name in ((DutySignup.objects.get(), "duty_signup_cancel"), (SlotSignup.objects.get(), "slot_signup_cancel")):
            self.client.post(reverse(f"events:{name}", args=[signup.pk]))
        page = self.client.post(reverse("events:attendance_cancel", args=[attendance.pk]), follow=True)
        self.assertFalse(Attendance.objects.exists())
        self.assertNotIn(SECRET.lower(), page.content.decode().lower())
        for log in self.event.orga_action_logs.all():
            self.assertNotIn(SECRET.lower(), log.description.lower())

    def test_orga_cannot_announce_others_as_surprise(self):
        attendance = Attendance.objects.create(event=self.event, user=self.guest)
        self.client.force_login(self.orga)
        page = self.client.get(reverse("events:attendance_edit", args=[attendance.pk]))
        self.assertNotContains(page, 'name="is_surprise"')

    def test_orga_potluck_choice_does_not_list_surprise_guests(self):
        self.surprise()
        item = PotluckItem.objects.create(event=self.event, title="Brot")
        self.client.force_login(self.orga)
        page = self.client.get(reverse("events:potluck_claim_create_for_other", args=[item.pk]))
        self.assertEqual(page.status_code, 200)
        self.assertNotIn(SECRET.lower(), page.content.decode().lower())

    def test_claims_entered_by_orga_by_name_are_not_masked(self):
        self.surprise()
        item = PotluckItem.objects.create(event=self.event, title="Brot")
        claim = PotluckClaim.objects.create(item=item, user=self.guest, entered_by=self.orga)
        self.assertEqual(claim.person_label, SECRET)

    def test_string_representations_and_admin_lists(self):
        attendance = self.surprise()
        for obj in [attendance, attendance.brought_people.get(), *self.commit()]:
            self.assertNotIn(SECRET.lower(), str(obj).lower())
        admin = get_user_model().objects.create_superuser(username="admin")
        self.client.force_login(admin)
        for model in (Attendance, BroughtPerson, PotluckClaim, GameBringClaim, DutySignup, SlotSignup):
            self.assertIn(model, site._registry)
            page = self.client.get(reverse(f"admin:events_{model._meta.model_name}_changelist"))
            self.assertNotIn(SECRET.lower(), page.content.decode().lower(), model)
