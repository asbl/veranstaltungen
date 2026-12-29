from django.contrib.auth import get_user_model
from django.test import Client, TestCase

from .models import Attendance, BroughtPerson, Event, EventDay, OrgaActionLog, PotluckItem

User = get_user_model()


def client_for(user):
    client = Client(SERVER_NAME="localhost")
    client.force_login(user)
    return client


class DuplicateBroughtPeopleTests(TestCase):
    def setUp(self):
        self.user = User.objects.create(username="andreas", first_name="Andreas", last_name="Siebel")
        self.event = Event.objects.create(title="Testevent", attendance_roles=False)
        self.day = EventDay.objects.create(event=self.event, date="2099-12-31")

    def post(self, *names):
        data = {
            "brought_people-TOTAL_FORMS": len(names), "brought_people-INITIAL_FORMS": 0,
            "brought_people-MIN_NUM_FORMS": 0, "brought_people-MAX_NUM_FORMS": 1000,
            "comment": "",
        }
        for index, name in enumerate(names):
            data[f"brought_people-{index}-name"] = name
        return client_for(self.user).post(f"/{self.event.pk}/anwesenheit/", data, follow=True)

    def test_own_and_repeated_names_are_not_created(self):
        response = self.post("Mirjam", "andreas  siebel", "Felix", "mirjam")

        self.assertEqual(
            sorted(BroughtPerson.objects.values_list("name", flat=True)), ["Felix", "Mirjam"]
        )
        self.assertEqual(Attendance.objects.count(), 1)
        self.assertContains(response, "Nicht doppelt angelegt: andreas  siebel, mirjam.")


class SharedPotluckTests(TestCase):
    def setUp(self):
        self.creator = User.objects.create(username="creator")
        self.other = User.objects.create(username="other")
        self.event = Event.objects.create(title="Testevent", created_by=self.creator)
        self.item = PotluckItem.objects.create(
            event=self.event, title="Salat", needed_quantity=3, created_by=self.creator
        )
        self.client = client_for(self.other)

    def test_anyone_may_rename_and_change_quantity(self):
        response = self.client.post(
            f"/mitbringliste/{self.item.pk}/bearbeiten/", {"title": "Obstsalat", "needed_quantity": 5}
        )

        self.assertEqual(response.status_code, 302)
        self.item.refresh_from_db()
        self.assertEqual((self.item.title, self.item.needed_quantity), ("Obstsalat", 5))
        self.assertTrue(OrgaActionLog.objects.filter(event=self.event, actor=self.other).exists())

    def test_anyone_may_mark_as_not_needed_and_undo(self):
        url = f"/mitbringliste/{self.item.pk}/nicht-noetig/"
        self.client.post(url, {"not_needed": "1"})
        self.item.refresh_from_db()
        self.assertEqual(self.item.not_needed_by, self.other)
        self.assertFalse(self.item.is_missing)
        self.assertContains(self.client.get(f"/{self.event.pk}/"), "Brauchen wir doch")

        self.client.post(url, {"not_needed": "0"})
        self.item.refresh_from_db()
        self.assertIsNone(self.item.not_needed_at)
        self.assertTrue(self.item.is_missing)

    def test_only_orga_deletes_foreign_items(self):
        response = self.client.post(f"/mitbringliste/{self.item.pk}/loeschen/")

        self.assertEqual(response.status_code, 403)
        self.assertTrue(PotluckItem.objects.filter(pk=self.item.pk).exists())
