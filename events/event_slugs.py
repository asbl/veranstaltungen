import re
from itertools import count

from django.core.exceptions import ValidationError
from django.utils.text import slugify


# Existing top-level application routes and nginx paths.
RESERVED_SLUGS = frozenset({
    "absage", "accounts", "admin", "antworten", "anwesenheit", "claim", "dienste",
    "dienste-anmeldung", "fragen", "ideen", "konto", "logo", "media", "mitbringliste",
    "neu", "slot-anmeldung", "slots", "spiele", "spiele-erklaeren", "spiele-kommentar",
    "spiele-mitbringen", "static", "tage",
})
GERMAN_LETTERS = str.maketrans({
    "ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss",
    "Ä": "Ae", "Ö": "Oe", "Ü": "Ue", "ẞ": "SS",
})


def validate_event_slug(value):
    if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", value):
        raise ValidationError("Bitte verwende Kleinbuchstaben, Zahlen und einzelne Bindestriche.")
    if value.isdecimal() or value in RESERVED_SLUGS:
        raise ValidationError("Diese URL ist reserviert. Bitte wähle einen anderen Namen.")


def event_slug_candidates(title, max_length):
    base = slugify(title.translate(GERMAN_LETTERS).replace("_", "-")) or "veranstaltung"
    base = base[:max_length].rstrip("-")
    if base.isdecimal() or base in RESERVED_SLUGS:
        suffix = "-veranstaltung"
        base = f"{base[:max_length - len(suffix)].rstrip('-')}{suffix}"
    yield base
    for number in count(2):
        suffix = f"-{number}"
        yield f"{base[:max_length - len(suffix)].rstrip('-')}{suffix}"
