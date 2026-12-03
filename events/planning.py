"""Reusable scheduling built on the existing duty and signup models."""
from datetime import date, datetime, timedelta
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


def schedule_initials(duties):
    """Anfangswerte für das Bearbeiten eines Rasters, abgeleitet aus den
    vorhandenen Diensten: Zeitspanne, Stunden je Zeitraum, Aufgaben und ob es
    einen Springer-Dienst gibt."""
    duties = list(duties)
    slots = sorted({(d.start_time, d.end_time) for d in duties if d.start_time and d.end_time})
    hours = None
    if slots:
        start, stop = slots[0]
        hours = round((_minutes(stop) - _minutes(start)) / 60, 2)
    needed = {duty.needed_people for duty in duties}
    return {
        "day": next((duty.day for duty in duties if duty.day_id), None),
        "start_time": slots[0][0] if slots else None,
        "end_time": slots[-1][1] if slots else None,
        "slot_hours": hours,
        "titles": "\n".join(dict.fromkeys(duty.title for duty in duties if duty.title != RESERVE_TITLE)),
        "needed_people": needed.pop() if len(needed) == 1 else None,
        "create_reserve": any(duty.title == RESERVE_TITLE for duty in duties),
    }


@transaction.atomic
def update_duty_grid(*, schedule, duties, day, start_time, end_time, slot_hours, titles,
                     needed_people=None, create_reserve=True, reserve_title=RESERVE_TITLE):
    """Ein bestehendes Zeitraster zuschneiden, statt es zu verdoppeln.

    Die Zeiträume werden aus Beginn, Ende und Stunden je Zeitraum neu berechnet.
    Jeder Dienst behält seinen Platz in der Reihe seiner Aufgabe: der erste
    Dienst einer Aufgabe erhält den ersten Zeitraum, der zweite den zweiten und
    so fort. Überzählige Dienste entfallen samt Eintragungen, fehlende Zeiträume
    kommen hinzu. So lässt sich ein Raster auch auf einen Zeitraum je Tag
    zusammenziehen; Einzeldienste außerhalb des Rasters bleiben unberührt."""
    duties = list(duties)
    if not duties:
        raise ValidationError("Dieses Raster enthält keine Dienste mehr.")
    event = duties[0].event
    category = duties[0].category
    wanted = list(dict.fromkeys(title for title in titles if title))
    if not wanted:
        raise ValidationError("Mindestens ein Dienst ist erforderlich.")
    if create_reserve and reserve_title not in wanted:
        wanted.append(reserve_title)
    slots = slot_bounds(start_time, end_time, slot_hours)
    by_title = {}
    for duty in sorted(duties, key=lambda item: (item.start_time or datetime.min.time(), item.pk)):
        by_title.setdefault(duty.title, []).append(duty)
    for title in wanted:
        series = by_title.pop(title, [])
        for index, (slot_start, slot_stop) in enumerate(slots):
            if index < len(series):
                duty = series[index]
                duty.day = day
                duty.start_time = slot_start
                duty.end_time = slot_stop
                duty.needed_people = needed_people
                duty.save(update_fields=["day", "start_time", "end_time", "needed_people"])
                continue
            Duty.objects.create(
                event=event, category=category, title=title, day=day, start_time=slot_start,
                end_time=slot_stop, needed_people=needed_people, schedule=schedule,
            )
        for duty in series[len(slots):]:
            duty.delete()
    for series in by_title.values():
        for duty in series:
            duty.delete()
    return event


def _minutes(value):
    return value.hour * 60 + value.minute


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
