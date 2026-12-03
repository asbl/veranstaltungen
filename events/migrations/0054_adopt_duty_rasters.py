"""Bestehende Zeitraster als solche kennzeichnen.

Bis 0053 hatten Dienste keine Raster-Kennung: Ein Raster bestand nur aus
Diensten, die gemeinsam angelegt wurden. Damit sich vorhandene Raster
bearbeiten lassen, werden sie hier nachgezogen. Übernommen wird nur, was
eindeutig ein Raster ist: mehrere Aufgaben eines Tages, die sich denselben
vollständigen Satz von Zeiträumen teilen. Einzeldienste wie Aufbau, Abbau oder
ein einzelner Kaffee-Koch-Dienst bleiben unberührt.
"""
from uuid import uuid4

from django.db import migrations


def adopt_rasters(apps, schema_editor):
    Duty = apps.get_model("events", "Duty")
    by_day = {}
    for duty in Duty.objects.filter(schedule="", category="service").exclude(start_time=None).exclude(end_time=None):
        by_day.setdefault((duty.event_id, duty.day_id), []).append(duty)
    for duties in by_day.values():
        slots_by_title = {}
        for duty in duties:
            slots_by_title.setdefault(duty.title, set()).add((duty.start_time, duty.end_time))
        by_slots = {}
        for title, slots in slots_by_title.items():
            by_slots.setdefault(frozenset(slots), set()).add(title)
        for slots, titles in by_slots.items():
            if len(slots) < 2 or len(titles) < 2:
                continue
            key = uuid4().hex
            for duty in duties:
                if duty.title in titles and (duty.start_time, duty.end_time) in slots:
                    duty.schedule = key
                    duty.save(update_fields=["schedule"])


class Migration(migrations.Migration):

    dependencies = [
        ("events", "0053_duty_schedule"),
    ]

    operations = [
        migrations.RunPython(adopt_rasters, migrations.RunPython.noop),
    ]
