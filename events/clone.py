"""Eine Veranstaltung als Kopie anlegen: Aufbau und Inhalte ja, Personen nein.

Die neue Veranstaltung übernimmt Titel, Beschreibung, Optionen, Tage, Listen,
Dienste, Angebote, Spiele, Mitbring- und Planungsaufgaben der Vorlage. Was von
Personen stammt, bleibt bei der Vorlage: Anmeldungen, Absagen, Zusagen (Spiele,
Mitbringliste, Dienste, Angebote), Kommentare, Ideen, Fragen, Reaktionen,
Interesse, Besuche und das Protokoll. So beginnt die Kopie mit dem gewohnten
Aufbau, den Inhalt bringen die neuen Leute mit.
"""
from pathlib import Path

from django.core.files.base import File
from django.db import transaction

from .models import Duty, Event, EventDay, GameEntry, ListAttachment, OrgaActionLog, PlanningItem, PotluckItem, Slot

# Was übernommen werden kann - Schlüssel für Formular, View und Management-Command.
PARTS = (
    ("days", "Tage und Zeiten (auf den neuen ersten Tag verschoben)"),
    ("lists", "Listeneinstellungen, Beschreibungen und Anhänge"),
    ("duties", "Dienste, Aufbau und Abbau"),
    ("slots", "Angebote/Workshops"),
    ("games", "Spieleliste (ohne Mitbring- und Erklär-Zusagen)"),
    ("potluck", "Mitbringliste (ohne Zusagen)"),
    ("planning", "Planungsaufgaben (Status offen, Zuständigkeiten geleert)"),
    ("orga", "Orga-Team"),
)
PART_KEYS = tuple(key for key, _ in PARTS)
PART_LABELS = dict(PARTS)
DEFAULT_PARTS = PART_KEYS


@transaction.atomic
def clone_event(source, *, title, parts=DEFAULT_PARTS, first_day=None, created_by=None):
    """Legt aus ``source`` eine neue Veranstaltung an und gibt sie zurück.

    ``parts`` wählt aus, was übernommen wird (siehe ``PARTS``). ``first_day``
    verschiebt alle Tage der Vorlage so, dass der erste Tag auf dieses Datum
    fällt; der Abstand zwischen den Tagen bleibt erhalten. Das Zugangspasswort
    wird immer übernommen (gehasht), damit der Einladungscode der Vorlage gilt.
    """
    parts = tuple(key for key in parts if key in PART_KEYS)
    if "days" in parts and first_day is None:
        raise ValueError("Für die Tage wird der erste Tag der neuen Veranstaltung gebraucht.")
    if "slots" in parts and "days" not in parts:
        raise ValueError("Angebote hängen an Tagen: ohne Tage lassen sie sich nicht übernehmen.")

    event = Event.objects.create(
        title=title.strip()[:200],
        description=source.description,
        location=source.location,
        planning_enabled=source.planning_enabled,
        allow_known_persons_signup=source.allow_known_persons_signup,
        allow_code_login=source.allow_code_login,
        auto_readonly=source.auto_readonly,
        allow_surprise_guests=source.allow_surprise_guests,
        attendance_roles=source.attendance_roles,
        feedback_url=source.feedback_url,
        access_password_hash=source.access_password_hash,
        list_settings=list(source.list_settings) if "lists" in parts else [],
        created_by=created_by or source.created_by,
    )
    counts = {key: 0 for key in PART_KEYS}

    day_map = {}
    offset = None
    if "days" in parts:
        source_days = list(source.days.order_by("date"))
        if source_days:
            offset = first_day - source_days[0].date
        for day in source_days:
            day_map[day.pk] = EventDay.objects.create(
                event=event,
                date=day.date + offset,
                start_time=day.start_time,
                end_time=day.end_time,
            )
            counts["days"] += 1

    if "lists" in parts:
        counts["lists"] = _copy_attachments(source, event)

    if "duties" in parts:
        for duty in source.duties.all():
            Duty.objects.create(
                event=event,
                category=duty.category,
                title=duty.title,
                description=duty.description,
                day=day_map.get(duty.day_id),
                start_time=duty.start_time,
                end_time=duty.end_time,
                needed_people=duty.needed_people,
                schedule=duty.schedule,
                created_by=created_by,
            )
            counts["duties"] += 1

    if "slots" in parts:
        for slot in source.slots.all():
            day = day_map.get(slot.day_id)
            if day is None:
                continue
            Slot.objects.create(
                event=event,
                day=day,
                title=slot.title,
                description=slot.description,
                start_time=slot.start_time,
                end_time=slot.end_time,
                max_participants=slot.max_participants,
                allow_waitlist=slot.allow_waitlist,
                created_by=created_by,
            )
            counts["slots"] += 1

    if "games" in parts:
        for game in source.games.all():
            GameEntry.objects.create(
                event=event,
                name=game.name,
                type=game.type,
                description=game.description,
                summary=game.summary,
                expansions=game.expansions,
                bgg_id=game.bgg_id,
                min_players=game.min_players,
                max_players=game.max_players,
                playtime_minutes=game.playtime_minutes,
                min_age=game.min_age,
                bgg_year=game.bgg_year,
                complexity=game.complexity,
                bgg_rating=game.bgg_rating,
                bgg_description=game.bgg_description,
                bgg_categories=list(game.bgg_categories or []),
                bgg_mechanics=list(game.bgg_mechanics or []),
                thumbnail_url=game.thumbnail_url,
                bgg_synced_at=game.bgg_synced_at,
                created_by=created_by,
            )
            counts["games"] += 1

    if "potluck" in parts:
        for item in source.potluck_items.all():
            PotluckItem.objects.create(
                event=event,
                category=item.category,
                title=item.title,
                needed_quantity=item.needed_quantity,
                unit=item.unit,
                variable_quantity=item.variable_quantity,
                variable_per_persons=item.variable_per_persons,
                comment=item.comment,
                created_by=created_by,
            )
            counts["potluck"] += 1

    if "planning" in parts:
        for item in source.planning_items.all():
            PlanningItem.objects.create(
                event=event,
                category=item.category,
                title=item.title,
                status="open",
                everyone=item.everyone,
                # Wer es beim letzten Mal gemacht hat, bleibt als Orientierung -
                # zuständig ist für die neue Veranstaltung noch niemand.
                last_done_by=item.people or item.last_done_by,
                notes=item.notes,
                reference_url=item.reference_url,
                weeks_before=item.weeks_before,
                todo_period=item.todo_period,
                due_date=item.due_date + offset if item.due_date and offset is not None else None,
                created_by=created_by,
            )
            counts["planning"] += 1

    if "orga" in parts:
        event.editors.set(source.editors.all())

    OrgaActionLog.objects.create(
        event=event,
        actor=created_by,
        description=f'Als Kopie von „{source.title[:150]}“ angelegt',
    )
    return event, counts


def _copy_attachments(source, event):
    """Kopiert die Dateien der Listen. Fehlende Dateien werden übersprungen und
    nicht als übernommen gezählt."""
    copied = 0
    for attachment in source.list_attachments.all():
        try:
            handle = attachment.file.open("rb")
        except FileNotFoundError:
            continue
        with handle:
            ListAttachment.objects.create(
                event=event,
                list_key=attachment.list_key,
                file=File(handle, name=Path(attachment.file.name).name),
                original_name=attachment.original_name,
            )
        copied += 1
    return copied
