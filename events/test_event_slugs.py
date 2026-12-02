from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse
from django.utils.crypto import get_random_string

from .models import Event


class EventSlugTests(TestCase):
    def test_title_generates_a_stable_unique_link(self):
        title = "Frühlings-Umtrunk_26"
        event = Event.objects.create(title=title)
        duplicate = Event.objects.create(title=title)
        self.assertEqual(event.get_absolute_url(), "/fruehlings-umtrunk-26/")
        self.assertEqual(duplicate.get_absolute_url(), "/fruehlings-umtrunk-26-2/")
        event.title = "Frühlingsfest"
        event.save()
        self.assertEqual(event.get_absolute_url(), "/fruehlings-umtrunk-26/")

    def test_titles_that_conflict_with_other_routes_get_a_suffix(self):
        for title in ("neu", "admin", "static", "1"):
            with self.subTest(title=title):
                event = Event.objects.create(title=title)
                self.assertEqual(event.slug, f"{title}-veranstaltung")
                self.assertContains(self.client.get(event.get_absolute_url()), title)

    def test_custom_slug_is_validated(self):
        for slug in ("logo", "42", "Frühling", "fruehling--26"):
            with self.subTest(slug=slug), self.assertRaises(ValidationError):
                Event(title="Frühling", slug=slug).full_clean()

    def test_custom_link_and_numeric_link_share_password_gate(self):
        event = Event(title="Geburtstag-Umtrunk-2026", slug="geburtstags-umtrunk-26")
        access_code = get_random_string(20)
        event.set_access_password(access_code)
        event.save()
        numeric = reverse("events:event_detail", args=[event.pk])
        friendly = event.get_absolute_url()
        self.assertContains(self.client.get("/"), f'href="{friendly}"')
        self.assertRedirects(self.client.get(friendly.rstrip("/")), friendly, status_code=301)
        for url in (numeric, friendly):
            self.assertTemplateUsed(self.client.get(url), "events/event_password.html")
        self.assertRedirects(self.client.post(friendly, {"access_password": access_code}), friendly)
        for url in (numeric, friendly):
            self.assertTemplateUsed(self.client.get(url), "events/event_detail.html")
        self.assertEqual(self.client.get("/unbekannte-veranstaltung/").status_code, 404)
