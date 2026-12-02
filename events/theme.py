"""Akzentfarbe der Instanz: eine Farbe einstellen, alles andere ableiten.

Eingestellt wird genau eine Farbe - im Admin unter „Betreiber-Einstellungen“
oder vorbelegt über die Umgebungsvariable ``THEME_ACCENT_COLOR``. Hover- und
Aktiv-Zustand, Flächen und Linien leitet
``events/static/events/css/style.css`` daraus mit ``color-mix()`` ab; hier
stehen nur die beiden Dinge, die CSS nicht selbst entscheiden kann: die
Prüfung der Eingabe und die Textfarbe auf der Akzentfarbe.
"""

import re

from django.core.exceptions import ValidationError

DEFAULT_ACCENT_COLOR = "#009a38"

# Nur Hex-Farben: der Wert landet unverändert in einer CSS-Custom-Property im
# HTML, ein freier String wäre eine Lücke für eingeschleustes CSS.
HEX_COLOR = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")

LIGHT_ON_ACCENT = "#ffffff"
DARK_ON_ACCENT = "#1c1c1c"

# Ab dieser relativen Helligkeit (WCAG, 0 = schwarz, 1 = weiß) wird die Schrift
# auf der Akzentfarbe dunkel statt weiß. Rechnerisch wäre dunkle Schrift schon ab
# etwa 0,20 kontrastreicher (dort liegen Weiß und Dunkel gleichauf); die Schwelle
# liegt bewusst höher, damit kräftige Farben wie der Standard #009a38 (Helligkeit
# 0,23) wie bisher weiße Schrift behalten und erst helle Akzente (z. B. Gelb mit
# 0,66) umschalten. Weiß auf #009a38 ergibt 3,7:1 - das ist der bisherige Stand,
# keine Folge dieser Aenderung.
LUMINANCE_THRESHOLD = 0.32


class InvalidAccentColor(ValueError):
    """Die Eingabe ist keine Hex-Farbe."""


def normalize(value):
    """Gibt eine Hex-Farbe klein und in der Form ``#rrggbb`` zurück."""
    color = (value or "").strip()
    if not HEX_COLOR.match(color):
        raise InvalidAccentColor(f"Keine Hex-Farbe: {value!r}")
    color = color.lower()
    if len(color) == 4:
        color = "#" + "".join(character * 2 for character in color[1:])
    return color


def luminance(color):
    """Relative Helligkeit einer Hex-Farbe nach WCAG."""
    channels = []
    for index in (1, 3, 5):
        value = int(color[index:index + 2], 16) / 255
        channels.append(value / 12.92 if value <= 0.03928 else ((value + 0.055) / 1.055) ** 2.4)
    red, green, blue = channels
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def on_accent(color):
    """Textfarbe für die Akzentfarbe: weiß oder fast schwarz, je nach Helligkeit.

    Ein unbrauchbarer Wert in der Datenbank darf die Seite nicht aufhalten -
    dann gilt die Standardfarbe und es bleibt bei weißer Schrift.
    """
    try:
        accent = normalize(color)
    except InvalidAccentColor:
        accent = DEFAULT_ACCENT_COLOR
    return DARK_ON_ACCENT if luminance(accent) > LUMINANCE_THRESHOLD else LIGHT_ON_ACCENT


def validate_accent_color(value):
    """Formular-/Modellprüfung: nur Hex-Farben zulassen."""
    try:
        normalize(value)
    except InvalidAccentColor as error:
        raise ValidationError(
            "Bitte eine Hex-Farbe angeben, z. B. #009a38.", code="invalid"
        ) from error
