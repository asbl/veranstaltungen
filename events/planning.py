"""Reusable scheduling built on the existing duty and signup models."""
from datetime import date, datetime, timedelta
from hashlib import sha256
from uuid import uuid4

from django.core.exceptions import ValidationError
from django.db import transaction

from .models import Duty

# Aufgabenname des Springer-Dienstes, der je Zeitraum zusätzlich entsteht.
RESERVE_TITLE = "Springer"


def schedule_key():
    """Kennung für ein Zeitraster; sie verbindet die Dienste einer Anlage."""
    return uuid4().hex


def slot_bounds(start_time, end_time, slot_hours):
    """Split the range [start_time, end_time) into consecutive, equally long
    time slots; the last one is clipped to end_time. Returns (start, end)
    time pairs: 10–18 Uhr with 2 hours becomes
    [(10:00, 12:00), (12:00, 14:00), (14:00, 16:00), (16:00, 18:00)]."""
    minutes = float(slot_hours) * 60
    if minutes < 15 or minutes > 1440 or start_time >= end_time:
        raise ValidationError("Ungültige Schichtdauer oder Zeitspanne.")
    start = datetime.combine(date(2000, 1, 1), start_time)
    end = datetime.combine(date(2000, 1, 1), end_time)
    slots = []
    while start < end:
        stop = min(start + timedelta(minutes=minutes), end)
        slots.append((start.time(), stop.time()))
        start = stop
    return slots


@transaction.atomic
def create_duty_schedule(*, event, title, start_time, end_time, slot_hours, day=None,
                         needed_people=None, description="", category="service", created_by=None):
    """Create one duty series (a single title) across all time slots."""
    if day and day.event_id != event.pk:
        raise ValidationError("Der Tag gehört nicht zu dieser Veranstaltung.")
    return [
        Duty.objects.create(
            event=event, title=title, day=day, start_time=start, end_time=stop,
            needed_people=needed_people, description=description, category=category, created_by=created_by,
        )
        for start, stop in slot_bounds(start_time, end_time, slot_hours)
    ]


@transaction.atomic
def create_duty_grid(*, event, titles, start_time, end_time, slot_hours, day=None,
                     needed_people=None, create_reserve=True, reserve_title=RESERVE_TITLE,
                     category="service", created_by=None, schedule=None):
    """Create a full duty grid for a time raster: every duty title is created
    once per time slot (e.g. 10–12, 12–14, ...), plus an additional reserve
    duty per slot ("Springer"). Auf-/Abbau are single duties outside the
    raster and therefore use create_duty_schedule or plain creation instead.

    ``schedule`` ist die Kennung des Rasters; ohne Angabe wird eine neue
    erzeugt. Alle Dienste einer Anlage teilen sie, damit sich das Raster
    später bearbeiten oder entfernen lässt."""
    if day and day.event_id != event.pk:
        raise ValidationError("Der Tag gehört nicht zu dieser Veranstaltung.")
    titles = [title for title in (title.strip() for title in titles) if title]
    if not titles:
        raise ValidationError("Mindestens ein Dienst ist erforderlich.")
    schedule = schedule or schedule_key()
    slots = slot_bounds(start_time, end_time, slot_hours)
    duties = []
    for title in titles:
        for start, stop in slots:
            duties.append(Duty.objects.create(
                event=event, title=title, day=day, start_time=start, end_time=stop,
                needed_people=needed_people, category=category, created_by=created_by,
                schedule=schedule,
            ))
    if create_reserve:
        for start, stop in slots:
            duties.append(Duty.objects.create(
                event=event, title=reserve_title, day=day, start_time=start, end_time=stop,
                needed_people=needed_people, category=category, created_by=created_by,
                schedule=schedule,
            ))
    return duties


def duty_schedules(event):
    """Zeitraster der Veranstaltung für die Dienste-Übersicht: je Anlage ein
    Eintrag mit Tag, Zeitspanne, Anzahl der Zeiträume und Aufgaben.
    Einzeldienste gehören keinem Raster an und erscheinen hier nicht."""
    grouped = {}
    for duty in event.duties.exclude(schedule="").order_by("day__date", "start_time", "title"):
        grouped.setdefault(duty.schedule, []).append(duty)
    schedules = []
    for key, duties in grouped.items():
        slots = sorted({(d.start_time, d.end_time) for d in duties if d.start_time and d.end_time})
        day = next((duty.day for duty in duties if duty.day_id), None)
        schedules.append({
            "key": key,
            "duties": duties,
            "day": day,
            "slot_count": len(slots),
            "label": _schedule_label(day, slots),
            "titles": list(dict.fromkeys(duty.title for duty in duties if duty.title != RESERVE_TITLE)),
        })
    return schedules


def slot_key(start, stop):
    """Zeitraum eines Dienstes als Text, wie ihn das Raster-Formular mitführt."""
    return "-".join(f"{value:%H:%M}" if value else "" for value in (start, stop))


def raster_matrix(duties):
    """Ein Raster als Tabelle: Zeiträume (Zeilen, chronologisch), Aufgaben
    (Spalten, in Anlagereihenfolge, Springer zuletzt) und die Dienste je Feld."""
    cells = {}
    slots = {}
    titles = {}
    for duty in sorted(duties, key=lambda item: item.pk):
        key = slot_key(duty.start_time, duty.end_time)
        slots[key] = (duty.start_time, duty.end_time)
        titles.setdefault(duty.title, []).append(duty)
        cells.setdefault((duty.title, key), []).append(duty)
    ordered_slots = sorted(slots.items(), key=lambda item: item[0] if item[1][0] else "~")
    ordered_titles = sorted(titles.items(), key=lambda item: item[0] == RESERVE_TITLE)
    return ordered_slots, ordered_titles, cells


def raster_version(duties):
    """Prüfsumme des Rasters; erkennt Änderungen seit dem Öffnen des Formulars."""
    state = sorted(
        (d.pk, d.title, slot_key(d.start_time, d.end_time), d.day_id or 0, d.needed_people or 0)
        for d in duties
    )
    return sha256(repr(state).encode()).hexdigest()[:16]


class SignupLoss(Exception):
    """Das Speichern würde Dienste mit Eintragungen löschen."""

    def __init__(self, duties):
        super().__init__(duties)
        self.duties = duties


@transaction.atomic
def update_duty_grid(*, schedule, duties, day, slots, tasks, checked, allow_signup_loss=False):
    """Ein bestehendes Zeitraster Feld für Feld ändern.

    ``slots`` sind die Zeilen (``orig``, ``start_time``, ``end_time``,
    ``remove``), ``tasks`` die Spalten (``orig``, ``title``, ``needed_people``,
    ``mixed``, ``remove``) und ``checked`` die angekreuzten Felder als
    (Zeilen-, Spaltennummer). ``orig`` benennt den bisherigen Zeitraum bzw.
    die bisherige Aufgabe: So bleiben Dienste samt Eintragungen erhalten, wenn
    eine Zeit verschoben oder eine Aufgabe umbenannt wird. Abgewählte Felder
    und entfernte Zeilen oder Spalten löschen ihre Dienste; mit Eintragungen
    nur, wenn ``allow_signup_loss`` gesetzt ist, sonst ``SignupLoss``."""
    duties = list(duties)
    if not duties:
        raise ValidationError("Dieses Raster enthält keine Dienste mehr.")
    event = duties[0].event
    if day and day.event_id != event.pk:
        raise ValidationError("Der Tag gehört nicht zu dieser Veranstaltung.")
    category = duties[0].category
    _, titles, cells = raster_matrix(duties)
    descriptions = {title: series[0].description for title, series in titles}
    changes, creations, deletions = [], [], []
    for row, slot in slots.items():
        for column, task in tasks.items():
            existing = cells.get((task["orig"], slot["orig"]), []) if task["orig"] and slot["orig"] else []
            if slot["remove"] or task["remove"] or (row, column) not in checked:
                deletions.extend(existing)
                continue
            values = {
                "title": task["title"], "day": day,
                "start_time": slot["start_time"], "end_time": slot["end_time"],
            }
            # Unterschiedliche Zielzahlen innerhalb einer Aufgabe bleiben
            # stehen, solange das Feld leer bleibt.
            if task["needed_people"] is not None or not task["mixed"]:
                values["needed_people"] = task["needed_people"]
            if existing:
                changes.extend((duty, values) for duty in existing)
            else:
                creations.append({**values, "description": descriptions.get(task["orig"], "")})
    if not creations and len(deletions) == len(duties):
        raise ValidationError("Das Raster wäre danach leer. Dafür gibt es „Raster entfernen“.")
    lost = [duty for duty in deletions if duty.signups.exists()]
    if lost and not allow_signup_loss:
        raise SignupLoss(lost)
    for duty in deletions:
        duty.delete()
    for duty, values in changes:
        for field, value in values.items():
            setattr(duty, field, value)
        duty.save(update_fields=list(values))
    for values in creations:
        Duty.objects.create(event=event, category=category, schedule=schedule, **values)
    return event


def _schedule_label(day, slots):
    parts = []
    if day is not None:
        parts.append(day.display_label)
    if slots:
        parts.append(f"{slots[0][0]:%H:%M}–{slots[-1][1]:%H:%M} Uhr")
    parts.append(f"{len(slots)} Zeitraum" if len(slots) == 1 else f"{len(slots)} Zeiträume")
    return " · ".join(parts)



def todo_groups(event):
    from .models import PlanningItem

    groups = {key: [] for key, label in PlanningItem.TODO_PERIODS}
    unassigned = []
    for item in event.planning_items.filter(category="members"):
        groups.get(item.todo_period, unassigned).append(item)
    result = [(key, label, groups[key]) for key, label in PlanningItem.TODO_PERIODS]
    if unassigned:
        result.append(("", "Zeitpunkt offen", unassigned))
    return result
