from django.test import Client, TestCase

from . import theme
from .models import Event


class ReadableAccentTests(TestCase):
    def test_white_text_surfaces_and_links_reach_aa(self):
        for color in ("#009a38", "#3584e4", "#813d9c", "#ff0000", "#777777", "#000000"):
            with self.subTest(color=color):
                surface = theme.surface_color(color)
                self.assertGreaterEqual(theme.contrast(surface, "#ffffff"), 4.5)
                self.assertGreaterEqual(theme.contrast(theme.readable_text_color(color), "#f7f7f7"), 4.5)

    def test_bright_accent_keeps_its_surface_but_not_as_text(self):
        for color in ("#ffdd00", "#ddbb77", "#ffffff"):
            with self.subTest(color=color):
                self.assertEqual(theme.surface_color(color), color)
                self.assertGreaterEqual(theme.contrast(theme.readable_text_color(color), "#f7f7f7"), 4.5)

    def test_already_readable_color_stays_unchanged(self):
        self.assertEqual(theme.surface_color("#813d9c"), "#813d9c")
        self.assertEqual(theme.readable_text_color("#813d9c"), "#813d9c")


class AccessPageAndHeadTests(TestCase):
    def setUp(self):
        self.event = Event.objects.create(title="Geschützt", location="Vereinsheim")
        self.event.set_access_password("geheim")
        self.event.save()
        self.client = Client(SERVER_NAME="localhost")

    def test_access_page_shows_context_and_marks_wrong_code(self):
        response = self.client.get(f"/{self.event.pk}/")
        self.assertContains(response, "Vereinsheim")
        self.assertContains(response, "Termin noch offen")
        self.assertNotContains(response, 'aria-invalid="true"')

        response = self.client.post(f"/{self.event.pk}/", {"access_password": "falsch"})
        self.assertContains(response, "Falscher Veranstaltungscode.")
        self.assertContains(response, 'aria-invalid="true"')
        self.assertContains(response, 'role="alert"')

    def test_view_only_is_collapsed_behind_code_login_until_an_error(self):
        self.event.allow_code_login = True
        self.event.save()
        closed = '<details class="card access-alternative">'
        self.assertContains(self.client.get(f"/{self.event.pk}/"), closed)
        response = self.client.post(f"/{self.event.pk}/", {"access_password": "falsch"})
        self.assertContains(response, '<details class="card access-alternative" open>')

    def test_favicon_and_link_preview(self):
        icon = self.client.get("/favicon.svg")
        self.assertEqual(icon["Content-Type"], "image/svg+xml")
        self.assertIn(b"<svg", icon.content)
        self.assertRedirects(self.client.get("/favicon.ico"), "/favicon.svg", fetch_redirect_response=False)
        page = self.client.get(f"/{self.event.pk}/")
        self.assertContains(page, '<meta property="og:title" content="Geschützt">')
