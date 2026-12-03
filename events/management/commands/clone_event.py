"""Eine Veranstaltung als Kopie anlegen: Aufbau ja, Personen und ihre Beiträge nein."""
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.utils.dateparse import parse_date

from events.clone import PARTS, clone_event
from events.models import Event


class Command(BaseCommand):
    help = (
        "Legt aus einer Veranstaltung eine neue an. Übernommen werden Aufbau und Inhalte "
        "(Tage, Listen, Dienste, Angebote, Spiele, Mitbring- und Planungsaufgaben), nicht die "
        "Beiträge von Personen (Anmeldungen, Absagen, Zusagen, Kommentare, Ideen, Fragen)."
    )

    def add_arguments(self, parser):
        parser.add_argument("source", help="ID oder Titel der Vorlage")
        parser.add_argument("--title", required=True, help="Titel der neuen Veranstaltung")
        parser.add_argument(
            "--first-day",
            help="Erster Tag der neuen Veranstaltung (JJJJ-MM-TT); verschiebt alle Tage der Vorlage",
        )
        parser.add_argument(
            "--without",
            action="append",
            default=[],
            choices=[key for key, _ in PARTS],
            help="Teil nicht übernehmen (mehrfach möglich): " + ", ".join(key for key, _ in PARTS),
        )
        parser.add_argument("--owner", help="Benutzername, der als Ersteller eingetragen wird")

    def handle(self, *args, **options):
        source = self._source(options["source"])
        parts = tuple(key for key, _ in PARTS if key not in options["without"])
        first_day = parse_date(options["first_day"]) if options["first_day"] else None
        if options["first_day"] and first_day is None:
            raise CommandError("--first-day erwartet ein Datum wie 2027-01-02.")
        owner = None
        if options["owner"]:
            owner = get_user_model().objects.filter(username=options["owner"]).first()
            if owner is None:
                raise CommandError(f"Kein Benutzerkonto mit dem Namen „{options['owner']}“.")
        try:
            event, counts = clone_event(
                source,
                title=options["title"],
                parts=parts,
                first_day=first_day,
                created_by=owner,
            )
        except ValueError as error:
            raise CommandError(str(error)) from error
        copied = ", ".join(f"{counts[key]} {key}" for key, _ in PARTS if counts[key])
        self.stdout.write(self.style.SUCCESS(f"„{event.title}“ (ID {event.pk}) aus „{source.title}“ angelegt."))
        self.stdout.write(f"Übernommen: {copied or 'nichts'}.")
        self.stdout.write("Nicht übernommen: Anmeldungen, Absagen, Zusagen, Kommentare, Ideen, Fragen.")

    def _source(self, value):
        if value.isdigit():
            source = Event.objects.filter(pk=int(value)).first()
            if source is None:
                raise CommandError(f"Keine Veranstaltung mit der ID {value}.")
            return source
        matches = list(Event.objects.filter(title__iexact=value))
        if not matches:
            matches = list(Event.objects.filter(title__icontains=value))
        if not matches:
            raise CommandError(f"Keine Veranstaltung mit dem Titel „{value}“.")
        if len(matches) > 1:
            titles = "; ".join(f"{event.pk}: {event.title}" for event in matches[:10])
            raise CommandError(f"Mehrere Veranstaltungen passen zu „{value}“ - bitte eine ID angeben: {titles}")
        return matches[0]
