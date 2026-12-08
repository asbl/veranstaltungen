"""Neue Veranstaltungen nur für Admins und vom Admin ausgewählte Konten."""
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import TestCase, override_settings
from django.urls import reverse

from .models import Event


@override_settings(
    SECURE_SSL_REDIRECT=False,
    STORAGES={
        "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    },
)
class EventCreationRightsTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.admin = User.objects.create_superuser("chef", "chef@example.org", "x")
        self.person = User.objects.create_user("gast", "gast@example.org")
        self.event = Event.objects.create(title="Fest", created_by=self.person)
        self.urls = [reverse("events:event_create"), reverse("events:event_clone", args=[self.event.pk])]

    def _links(self):
        return [self.client.get(reverse("events:event_list")), self.client.get(self.event.get_absolute_url())]

    def test_without_permission_no_links_and_no_creation(self):
        self.client.force_login(self.person)
        for page in self._links():
            for url in self.urls:
                self.assertNotContains(page, f'href="{url}"')
        for url in self.urls:
            self.assertEqual(self.client.get(url).status_code, 403)
            self.assertEqual(self.client.post(url, {"title": "Neu"}).status_code, 403)
        self.assertEqual(Event.objects.count(), 1)

    def test_admin_may_create(self):
        self.client.force_login(self.admin)
        for url in self.urls:
            self.assertEqual(self.client.get(url).status_code, 200)

    def test_admin_selects_and_revokes_accounts(self):
        changelist = reverse("admin:auth_user_changelist")
        for action, status in (("allow_event_creation", 200), ("revoke_event_creation", 403)):
            self.client.force_login(self.admin)
            self.client.post(changelist, {"action": action, "_selected_action": [self.person.pk]})
            self.client.force_login(self.person)
            for url in self.urls:
                self.assertEqual(self.client.get(url).status_code, status, (action, url))

    def test_permission_does_not_open_foreign_events_for_cloning(self):
        other = get_user_model().objects.create_user("andere", "andere@example.org")
        other.user_permissions.add(Permission.objects.get(content_type__app_label="events", codename="add_event"))
        self.client.force_login(other)
        self.assertEqual(self.client.get(self.urls[1]).status_code, 403)
