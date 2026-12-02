from django.db import migrations, models

from events.event_slugs import event_slug_candidates, validate_event_slug


def populate_event_slugs(apps, schema_editor):
    Event = apps.get_model("events", "Event")
    events = Event.objects.using(schema_editor.connection.alias)
    max_length = Event._meta.get_field("slug").max_length
    used = set()
    for pk, title in events.order_by("pk").values_list("pk", "title").iterator():
        slug = next(candidate for candidate in event_slug_candidates(title, max_length)
                    if candidate not in used)
        events.filter(pk=pk).update(slug=slug)
        used.add(slug)


class Migration(migrations.Migration):
    dependencies = [("events", "0051_event_accent_color")]

    operations = [
        migrations.AddField(
            model_name="event",
            name="slug",
            field=models.SlugField(
                "Sprechende URL", max_length=100, unique=True, null=True, blank=True,
                validators=[validate_event_slug],
                help_text="Nur Kleinbuchstaben, Zahlen und Bindestriche. Leer lassen, um die URL aus dem Titel zu erzeugen.",
            ),
        ),
        migrations.RunPython(populate_event_slugs, migrations.RunPython.noop),
    ]
