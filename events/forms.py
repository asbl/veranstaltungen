from datetime import timedelta

from django import forms
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.forms import inlineformset_factory
from django.utils import timezone
from django.utils.functional import cached_property

from .attachments import AttachmentField, validate_attachment
from . import bgg
from .clone import PARTS
from .models import (
    Answer,
    Attendance,
    BroughtPerson,
    Decline,
    Duty,
    Event,
    EventDay,
    ListAttachment,
    GAME_TYPE_CHOICES,
    GameEntry,
    GameComment,
    Idea,
    IdeaComment,
    PlanningItem,
    PotluckClaim,
    PotluckItem,
    Question,
    Slot,
    SlotComment,
    get_display_name,
)


class UserDisplayChoiceField(forms.ModelMultipleChoiceField):
    def label_from_instance(self, obj):
        name = get_display_name(obj)
        return name if name == obj.username else f"{name} ({obj.username})"


class OptionalAccentColorInput(forms.TextInput):
    class Media:
        js = ("events/js/optional-accent-color.js",)

    def __init__(self):
        super().__init__(attrs={
            "placeholder": "#1f5f96",
            "size": 8,
            "spellcheck": "false",
            "data-optional-accent-color": "",
        })


class EventForm(forms.ModelForm):
    list_order = forms.CharField(required=False, widget=forms.HiddenInput)
    lists_configured = forms.BooleanField(required=False, widget=forms.HiddenInput, initial=True)

    def clean_list_order(self):
        from .list_settings import LISTS
        value = self.cleaned_data["list_order"]
        if not self.data.get(self.add_prefix("lists_configured")):
            return value
        keys = value.split(",")
        if len(keys) != len(LISTS) or set(keys) != {key for key, _, _ in LISTS}:
            raise ValidationError("Ungültige Listenreihenfolge. Bitte die Seite neu laden.")
        return value

    # Kein Model-Feld: der Klartext wird nie gespeichert, sondern in save()
    # sofort gehasht (Event.set_access_password). Leer lassen behält beim
    # Bearbeiten das bestehende Passwort bei, statt es zu löschen.
    access_password = forms.CharField(
        label="Veranstaltungscode",
        required=False,
        widget=forms.PasswordInput(render_value=False),
        help_text="Muss beim ersten Aufruf der Veranstaltung einmalig eingegeben werden und dient als Einladungscode.",
    )

    class Meta:
        model = Event
        fields = ["title", "description", "location", "accent_color", "planning_enabled", "allow_known_persons_signup", "allow_code_login", "auto_readonly", "allow_surprise_guests", "attendance_roles", "feedback_url"]
        widgets = {"accent_color": OptionalAccentColorInput}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["allow_known_persons_signup"].label = "Bekannte Personen brauchen keinen Veranstaltungscode"
        self.fields["allow_known_persons_signup"].help_text = (
            "Wer schon an einer beendeten Veranstaltung teilgenommen hat, kann sich am Zugang "
            "einen Code per E-Mail schicken lassen; eingeloggt ist kein Veranstaltungscode mehr nötig."
        )
        self.fields["allow_code_login"].help_text = (
            "Wer den Veranstaltungscode kennt, loggt sich mit seinem Namen ein – ohne E-Mail. "
            "Persönliche Codes für einzelne Personen vergibt die Orga unter „Persönliche Codes“."
        )
        # Neue Veranstaltungen starten mit der Voreinstellung der Instanz
        # (ENV ATTENDANCE_ROLES_DEFAULT), bestehende behalten ihren Wert.
        if not self.is_bound and not self.instance.pk:
            self.initial.setdefault("attendance_roles", settings.ATTENDANCE_ROLES_DEFAULT)
        from .list_settings import configured_lists
        rows = list(configured_lists(self.instance.list_settings))
        self.fields["list_order"].initial = ",".join(row["key"] for row in rows)
        if self.is_bound:
            order = self.data.get(self.add_prefix("list_order"), "").split(",")
            rows.sort(key=lambda row: order.index(row["key"]) if row["key"] in order else len(order))
        self.list_rows = []
        attachments = list(self.instance.list_attachments.all()) if self.instance.pk else []
        for row in rows:
            key = row["key"]
            enabled = f"list_{key}_enabled"
            description = f"list_{key}_description"
            self.fields[enabled] = forms.BooleanField(label=row["label"], required=False, initial=row["enabled"])
            self.fields[description] = forms.CharField(label="Beschreibung", required=False, initial=row["description"], max_length=10000, widget=forms.Textarea(attrs={"rows": 3}))
            status_field = None
            if key == "orga":
                status_name = f"list_{key}_show_status"
                self.fields[status_name] = forms.BooleanField(label="Status anzeigen", required=False, initial=row["show_status"])
                status_field = self[status_name]
            uploads = f"list_{key}_uploads"
            removals = f"list_{key}_remove"
            self.fields[uploads] = AttachmentField(label="Bilder und PDFs hinzufügen", required=False,
                validators=[validate_attachment], widget=AttachmentField.widget(attrs={"accept": ".png,.jpg,.jpeg,.gif,.webp,.pdf"}))
            existing = [file for file in attachments if file.list_key == key]
            self.fields[removals] = forms.MultipleChoiceField(label="Anhänge entfernen", required=False,
                choices=[(str(file.pk), file.original_name) for file in existing], widget=forms.CheckboxSelectMultiple)
            self.list_rows.append({**row, "enabled_field": self[enabled], "description_field": self[description],
                "status_field": status_field, "uploads_field": self[uploads], "removals_field": self[removals], "attachments": existing})
        # Pflicht, solange noch keines gesetzt ist; sonst heißt "leer" unverändert.
        has_password = bool(self.instance.pk and self.instance.has_access_password)
        self.fields["access_password"].required = not has_password
        if has_password:
            self.fields["access_password"].help_text = (
                "Es ist bereits ein Passwort gesetzt. Leer lassen, um es beizubehalten, "
                "oder ein neues eingeben, um es zu ersetzen."
            )

    def save(self, commit=True):
        event = super().save(commit=False)
        if self.cleaned_data.get("lists_configured"):
            event.list_settings = [
                {"key": key, "enabled": self.cleaned_data[f"list_{key}_enabled"],
                 "description": self.cleaned_data[f"list_{key}_description"],
                 **({"show_status": self.cleaned_data["list_orga_show_status"]} if key == "orga" else {})}
                for key in self.cleaned_data["list_order"].split(",")
            ]
        new_password = self.cleaned_data.get("access_password")
        if new_password:
            event.set_access_password(new_password)
        if commit:
            event.save()
            self.save_m2m()
        return event

    def save_attachments(self):
        """Call after the event and all formsets have successfully saved."""
        from pathlib import Path
        for row in self.list_rows:
            key = row["key"]
            self.instance.list_attachments.filter(pk__in=self.cleaned_data[f"list_{key}_remove"]).delete()
            for upload in self.cleaned_data[f"list_{key}_uploads"]:
                ListAttachment.objects.create(event=self.instance, list_key=key, file=upload,
                    original_name=Path(upload.name).name)


class EventCodeLoginForm(forms.Form):
    """Anmeldung mit Code an der Zugangsseite einer Veranstaltung.

    Ein Feld für beides: den persönlichen Code der Person oder den gemeinsamen
    Veranstaltungscode (Zugangspasswort). Nur beim gemeinsamen Code wird ein
    Name gebraucht - er benennt das Konto, das dabei ohne E-Mail-Adresse
    entsteht. Ist kein Zugangspasswort gesetzt, hilft der gemeinsame Code
    nicht weiter; dann bleibt es beim persönlichen Code.
    """

    code = forms.CharField(
        label="Code",
        help_text="Dein persönlicher Code – oder der Veranstaltungscode.",
        widget=forms.PasswordInput(attrs={"autocomplete": "off"}),
    )
    name = forms.CharField(
        label="Dein Name",
        max_length=200,
        required=False,
        help_text="Nur beim Veranstaltungscode nötig: Darunter erscheinst du in den Listen.",
    )

    def __init__(self, *args, event, unlocked=False, **kwargs):
        self.event = event
        self.shared_allowed = event.has_access_password
        # Veranstaltungscode in dieser Sitzung schon eingegeben: Neue brauchen
        # nur noch den Namen, das Codefeld ist für Wiederkehrer.
        self.unlocked = unlocked and self.shared_allowed
        self.entry = None
        self.account_name = ""
        super().__init__(*args, **kwargs)
        if not self.shared_allowed:
            del self.fields["name"]
        if self.unlocked:
            code_field = self.fields["code"]
            code_field.required = False
            code_field.label = "Persönlicher Code"
            code_field.help_text = "Nur falls du schon einen hast."
            self.fields["name"].help_text = "Darunter erscheinst du in den Listen."

    def clean(self):
        from .account_auth import code_login_allowed
        from .code_login import match_code

        cleaned = super().clean()
        code = (cleaned.get("code") or "").strip()
        if not code:
            if self.unlocked:
                self._use_name(cleaned)
            return cleaned
        entry = match_code(self.event, code)
        if entry is not None:
            # django.contrib.auth.login() prüft is_active nicht - ohne diese
            # Sperre käme ein gesperrtes Konto weiterhin mit seinem Code hinein.
            if not entry.user.is_active:
                raise ValidationError("Dieses Konto ist gesperrt.")
            if not code_login_allowed(entry.user):
                raise ValidationError(
                    "Für dieses Konto ist nur die Anmeldung mit Passwort erlaubt."
                )
            if entry.user.is_staff or entry.user.is_superuser:
                # Codes werden an solche Konten nicht mehr ausgegeben (siehe
                # code_login.can_issue_code); ein alter Code darf sie nicht
                # weiter ohne Passwort hereinkommen lassen.
                raise ValidationError(
                    "Für dieses Konto ist die Anmeldung mit Passwort nötig."
                )
            self.entry = entry
            return cleaned
        if self.shared_allowed and self.event.check_access_password(code):
            self._use_name(cleaned)
            return cleaned
        raise ValidationError("Dieser Code passt nicht zu dieser Veranstaltung.")

    def _use_name(self, cleaned):
        name = (cleaned.get("name") or "").strip()
        if not name:
            self.add_error("name", "Bitte gib deinen Namen an.")
            return
        if self._name_taken(name):
            # Ohne diese Bremse entstünde bei jedem Hereinkommen mit dem
            # gemeinsamen Code ein zweites Konto mit demselben Namen - und
            # die Person käme nie wieder in ihren eigenen Eintrag zurück.
            self.add_error(
                "name",
                "Diesen Namen gibt es hier schon. Wenn du das bist, melde dich mit "
                "deinem persönlichen Code an; wenn er weg ist, hilft die Orga. "
                "Sonst ergänze deinen Namen, z. B. „Ada M.“.",
            )
            return
        self.account_name = name

    def _name_taken(self, name):
        """Gibt es in dieser Veranstaltung schon ein Konto ohne E-Mail mit
        diesem Namen? (Nur solche Konten entstehen über den gemeinsamen Code;
        alle anderen Personen haben einen eigenen Weg herein.)"""
        for entry in self.event.login_codes.select_related("user__profile"):
            profile = getattr(entry.user, "profile", None)
            if profile and profile.display_name.casefold() == name.casefold():
                return True
        return False


class EventOrgaForm(forms.ModelForm):
    editors = UserDisplayChoiceField(
        queryset=None,
        required=False,
        label="Orga",
        widget=forms.CheckboxSelectMultiple(attrs={"class": "orga-editor-list"}),
        help_text="Diese Personen können die Veranstaltung genauso bearbeiten wie du.",
    )

    class Meta:
        model = Event
        fields = ["editors"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["editors"].queryset = get_user_model().objects.order_by("username")


class EventDayForm(forms.ModelForm):
    class Meta:
        model = EventDay
        fields = ["date", "start_time", "end_time"]
        widgets = {
            # format explizit setzen, da sonst das lokalisierte Format
            # (de-de: TT.MM.JJJJ) verwendet wird, das der Browser für
            # <input type="date"> nicht erkennt und das Feld leer anzeigt,
            # obwohl ein Wert gesetzt ist.
            "date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "start_time": forms.TimeInput(attrs={"type": "time"}, format="%H:%M"),
            "end_time": forms.TimeInput(attrs={"type": "time"}, format="%H:%M"),
        }


EventDayFormSet = inlineformset_factory(
    Event, EventDay, form=EventDayForm, extra=1, can_delete=True, min_num=1, validate_min=True
)


class EventCloneForm(forms.Form):
    """Kopie einer Veranstaltung anlegen: Titel, erster Tag und was übernommen wird."""

    title = forms.CharField(label="Titel der neuen Veranstaltung", max_length=200)
    first_day = forms.DateField(
        label="Erster Tag der neuen Veranstaltung",
        required=False,
        widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
        help_text="Alle Tage der Vorlage werden so verschoben, dass der erste Tag auf dieses Datum fällt.",
    )

    def __init__(self, *args, source, **kwargs):
        super().__init__(*args, **kwargs)
        self.source = source
        self.fields["title"].initial = f"{source.title} (Kopie)"[:200]
        last_day = source.days.order_by("-date").first()
        if last_day:
            self.fields["first_day"].initial = last_day.date + timedelta(days=1)
            self.fields["first_day"].help_text = (
                f"Die Vorlage beginnt am {source.days.order_by('date').first().date:%d.%m.%Y}. "
                "Alle Tage werden so verschoben, dass der erste Tag auf dieses Datum fällt."
            )
        for key, label in PARTS:
            self.fields[f"copy_{key}"] = forms.BooleanField(label=label, required=False, initial=True)

    def part_fields(self):
        return [self[f"copy_{key}"] for key, _ in PARTS]

    def changed_parts(self):
        return tuple(key for key, _ in PARTS if self.cleaned_data.get(f"copy_{key}"))

    def clean(self):
        cleaned = super().clean()
        parts = self.changed_parts()
        if "slots" in parts and "days" not in parts:
            self.add_error("copy_slots", "Angebote hängen an Tagen. Übernimm auch die Tage oder lass die Angebote weg.")
        if "days" in parts and not cleaned.get("first_day"):
            self.add_error("first_day", "Bitte den ersten Tag der neuen Veranstaltung angeben.")
        return cleaned


class DayChoiceField(forms.ModelMultipleChoiceField):
    single_day_id = None
    existing_signup = False

    def configure(self, event, instance):
        self.queryset = event.days.all()
        self.single_day_id = event.single_day_id
        self.existing_signup = not instance._state.adding

    def label_from_instance(self, obj):
        return obj.display_label

    def clean(self, value):
        if self.single_day_id is not None:
            value = [self.single_day_id]
        return super().clean(value)

    def has_changed(self, initial, data):
        if self.single_day_id is not None:
            # Empty extra rows stay empty. Existing guests are saved if their
            # old date selection no longer matches the only available day.
            return self.existing_signup and super().has_changed(initial, [self.single_day_id])
        return super().has_changed(initial, data)


class DaySingleChoiceField(forms.ModelChoiceField):
    def label_from_instance(self, obj):
        return obj.display_label


class AttendanceForm(forms.ModelForm):
    days = DayChoiceField(
        queryset=EventDay.objects.none(),
        widget=forms.CheckboxSelectMultiple,
        label="Anwesende Tage",
    )

    class Meta:
        model = Attendance
        # Der Name des angemeldeten Accounts kommt zentral aus UserProfile.
        # Attendance.name bleibt vorerst als Legacy-Feld erhalten, damit alte
        # Datensätze und Migrationen kompatibel bleiben, ist aber nicht mehr
        # parallel im Veranstaltungsformular editierbar.
        fields = ["role", "days", "invited_by", "comment", "is_surprise", "surprise_name"]
        widgets = {
            "role": forms.RadioSelect(attrs={"class": "role-select"}),
            "invited_by": forms.TextInput(attrs={"placeholder": "Name des Mitglieds", "class": "invited-by-field"}),
            "comment": forms.TextInput(attrs={"placeholder": "z. B. Ich bin nur nachmittags da…"}),
        }
        labels = {
            "invited_by": "Eingeladen durch",
            "comment": "Kommentar",
            "is_surprise": "Ich komme als Überraschungsgast",
            "surprise_name": "Dein Name",
        }

    def __init__(self, *args, event=None, editing_other=False, **kwargs):
        super().__init__(*args, **kwargs)
        if event is not None:
            self.fields["days"].configure(event, self.instance)
        # Ohne Mitglied/Nichtmitglied fragt die Anmeldung keinen Status und keine
        # einladende Person ab. Gespeicherte Angaben bleiben erhalten und wirken
        # wieder, sobald die Option eingeschaltet wird.
        if event is not None and not event.attendance_roles:
            del self.fields["role"], self.fields["invited_by"]
        # Nur die Person selbst entscheidet über ihre Ankündigung. Besteht sie
        # schon, bleibt das Feld auch nach Abschalten der Option bearbeitbar.
        if editing_other or event is None or not (event.allow_surprise_guests or self.instance.is_surprise):
            del self.fields["is_surprise"], self.fields["surprise_name"]
        elif not self.instance.surprise_name:
            self.initial["surprise_name"] = get_display_name(self.instance.user)

    def clean(self):
        cleaned = super().clean()
        if "is_surprise" in self.fields:
            if not cleaned.get("is_surprise"):
                # Auch wenn das Feld im POST fehlt (Django behielte sonst den alten Wert).
                cleaned["surprise_name"] = self.instance.surprise_name = ""
            elif not cleaned.get("surprise_name") and "surprise_name" not in self.errors:
                self.add_error("surprise_name", "Bitte gib auch als Überraschungsgast deinen Namen an.")
        return cleaned


class BroughtPersonForm(forms.ModelForm):
    days = DayChoiceField(
        queryset=EventDay.objects.none(),
        widget=forms.CheckboxSelectMultiple,
        label="Anwesende Tage",
        required=True,
        error_messages={"required": "Bitte wähle mindestens einen Anwesenheitstag aus."},
    )

    class Meta:
        model = BroughtPerson
        fields = ["name", "role", "days"]
        widgets = {"role": forms.RadioSelect}

    def __init__(self, *args, event=None, **kwargs):
        super().__init__(*args, **kwargs)
        if event is not None:
            self.fields["days"].configure(event, self.instance)
        # Wie bei der eigenen Anmeldung: ohne Mitglied/Nichtmitglied kein Status.
        if event is not None and not event.attendance_roles:
            del self.fields["role"]


def person_key(name):
    """Namen vergleichen ohne Groß-/Kleinschreibung und Leerzeichen-Varianten."""
    return " ".join((name or "").split()).casefold()


class BaseBroughtPersonFormSet(forms.BaseInlineFormSet):
    """Mitgebrachte Personen brauchen unterschiedliche Namen. Eine Zeile mit
    dem eigenen oder einem schon genannten Namen wird nicht angelegt - als
    wäre sie zum Löschen markiert, also auch ohne Fehlermeldungen."""

    @cached_property
    def duplicates(self):
        """{Formular: Name} aller Zeilen, die eine Person doppelt nennen."""
        user = self.instance.user
        seen = {person_key(get_display_name(user)), person_key(self.instance.name)}
        found = {}
        for form in self.forms:
            name = form["name"].value()
            key = person_key(name)
            removed = self.data.get(form.add_prefix("DELETE")) if self.is_bound else False
            if not key or removed:
                continue
            if key in seen:
                found[form] = name.strip()
            seen.add(key)
        return found

    def _should_delete_form(self, form):
        return form in self.duplicates or super()._should_delete_form(form)


BroughtPersonFormSet = inlineformset_factory(
    Attendance, BroughtPerson, form=BroughtPersonForm, formset=BaseBroughtPersonFormSet,
    extra=1, can_delete=True,
)


class DeclineForm(forms.ModelForm):
    class Meta:
        model = Decline
        fields = ["comment"]
        widgets = {"comment": forms.Textarea(attrs={"rows": 3})}
        labels = {"comment": "Grund (optional)"}


class PotluckItemForm(forms.ModelForm):
    class Meta:
        model = PotluckItem
        fields = ["title", "needed_quantity", "unit", "variable_quantity", "variable_per_persons", "comment"]


def _configure_potluck_quantity(form, item):
    if item is None:
        return
    if item.unit:
        form.fields["quantity"].label = f"Menge ({item.unit})"
    if not form.is_bound and not form.instance.pk:
        remaining = item.remaining
        if remaining:
            form.initial["quantity"] = remaining


class PotluckClaimForm(forms.ModelForm):
    class Meta:
        model = PotluckClaim
        fields = ["quantity", "comment"]

    def __init__(self, *args, item=None, **kwargs):
        super().__init__(*args, **kwargs)
        _configure_potluck_quantity(self, item)


class PersonChoiceField(forms.ModelChoiceField):
    def label_from_instance(self, obj):
        return get_display_name(obj)


class PotluckOrgaClaimForm(forms.ModelForm):
    """Orga trägt ein, dass jemand anderes etwas mitbringt - entweder eine
    Person mit Konto oder (z. B. Gäste) einfach per Namen."""

    user = PersonChoiceField(
        queryset=get_user_model().objects.none(),
        required=False,
        label="Person",
        empty_label="– Person ohne Konto (Name unten eintragen) –",
    )

    class Meta:
        model = PotluckClaim
        fields = ["user", "name", "quantity", "comment"]
        widgets = {"name": forms.TextInput(attrs={"list": "potluck-person-names", "autocomplete": "off"})}
        help_texts = {"name": "Nur nötig, wenn die Person oben nicht auswählbar ist, z. B. Gäste."}

    def __init__(self, *args, people=None, item=None, **kwargs):
        super().__init__(*args, **kwargs)
        _configure_potluck_quantity(self, item)
        people = list(people or [])
        people.sort(key=lambda u: get_display_name(u).lower())
        self.fields["user"].queryset = get_user_model().objects.filter(pk__in=[u.pk for u in people])
        # Sortierung nach Anzeigename statt nach Benutzername beibehalten.
        self.fields["user"].choices = [("", self.fields["user"].empty_label)] + [
            (u.pk, get_display_name(u)) for u in people
        ]

    def clean(self):
        cleaned = super().clean()
        user = cleaned.get("user")
        name = (cleaned.get("name") or "").strip()
        if user and name:
            self.add_error("name", "Bitte entweder eine Person auswählen oder einen Namen eintragen, nicht beides.")
        elif not user and not name:
            self.add_error("user", "Bitte eine Person auswählen oder unten einen Namen eintragen.")
        cleaned["name"] = name
        return cleaned


class IdeaForm(forms.ModelForm):
    class Meta:
        model = Idea
        fields = ["text"]


class IdeaCommentForm(forms.ModelForm):
    class Meta:
        model = IdeaComment
        fields = ["text"]


class QuestionForm(forms.ModelForm):
    class Meta:
        model = Question
        fields = ["text"]
        widgets = {"text": forms.Textarea(attrs={"rows": 3})}
        labels = {"text": "Frage"}


class AnswerForm(forms.ModelForm):
    class Meta:
        model = Answer
        fields = ["text"]
        labels = {"text": "Antwort"}


class SlotForm(forms.ModelForm):
    day = DaySingleChoiceField(queryset=EventDay.objects.none(), label="Tag")

    class Meta:
        model = Slot
        fields = ["day", "title", "description", "start_time", "end_time", "max_participants", "allow_waitlist"]
        widgets = {
            "start_time": forms.TimeInput(attrs={"type": "time"}),
            "end_time": forms.TimeInput(attrs={"type": "time"}),
        }
        labels = {"title": "Was soll angeboten werden?"}

    def __init__(self, *args, event=None, **kwargs):
        super().__init__(*args, **kwargs)
        if event is not None:
            self.fields["day"].queryset = event.days.all()

    def clean(self):
        cleaned_data = super().clean()
        start_time = cleaned_data.get("start_time")
        end_time = cleaned_data.get("end_time")
        if start_time and end_time and start_time >= end_time:
            raise ValidationError("Das Ende muss nach dem Beginn liegen.")
        return cleaned_data


class SlotCommentForm(forms.ModelForm):
    class Meta:
        model = SlotComment
        fields = ["text"]


class DutyForm(forms.ModelForm):
    category = forms.ChoiceField(choices=Duty._meta.get_field("category").choices, required=False, initial="service", label="Bereich")

    def clean_category(self):
        return self.cleaned_data.get("category") or self.instance.category or "service"

    day = DaySingleChoiceField(
        queryset=EventDay.objects.none(), label="Tag", required=False, empty_label="Kein bestimmter Tag"
    )

    class Meta:
        model = Duty
        fields = ["category", "title", "description", "day", "start_time", "end_time", "needed_people"]
        widgets = {
            "start_time": forms.TimeInput(attrs={"type": "time"}),
            "end_time": forms.TimeInput(attrs={"type": "time"}),
        }
        labels = {"title": "Aufgabe"}

    def __init__(self, *args, event=None, **kwargs):
        super().__init__(*args, **kwargs)
        if event is not None:
            self.fields["day"].queryset = event.days.all()

    def clean(self):
        cleaned_data = super().clean()
        start_time = cleaned_data.get("start_time")
        end_time = cleaned_data.get("end_time")
        if start_time and end_time and start_time >= end_time:
            raise ValidationError("Das Ende muss nach dem Beginn liegen.")
        return cleaned_data


class GameEntryForm(forms.ModelForm):
    # Kein Modell-Feld: die Kategorien liegen als Liste im Modell, im Formular
    # werden sie als kommagetrennter Text gepflegt.
    bgg_categories_text = forms.CharField(
        label="Kategorien (BGG)",
        required=False,
        help_text="Kommagetrennt, z. B. „Strategiespiel, Würfelspiel“.",
    )

    class Meta:
        model = GameEntry
        fields = [
            "name",
            "type",
            "description",
            "summary",
            "expansions",
            "bgg_id",
            "min_players",
            "max_players",
            "bgg_rating",
            "complexity",
        ]
        widgets = {"description": forms.Textarea(attrs={"rows": 2}), "summary": forms.Textarea(attrs={"rows": 4})}
        labels = {
            "complexity": "Weight (Komplexität, 1–5)",
            "bgg_rating": "BGG-Wertung (1–10)",
        }
        help_texts = {
            "bgg_id": "Die Zahl aus dem BGG-Link, z. B. 13 aus boardgamegeek.com/boardgame/13/catan.",
        }

    def __init__(self, *args, event=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.event = event or getattr(self.instance, "event", None)
        self._initial_bgg_id = self.instance.bgg_id if self.instance.pk else None
        self.bgg_sync_error = ""
        self.fields["expansions"].widget.attrs["rows"] = 2
        if self.instance.pk:
            self.fields["bgg_categories_text"].initial = ", ".join(self.instance.bgg_categories)
        else:
            # Nur beim Anlegen: später geht das über „Ich kann das Spiel erklären“ in der Liste.
            self.fields["can_explain"] = forms.BooleanField(
                label="Ich kann das Spiel auch erklären (Erklärbär)",
                required=False,
            )

    def save(self, commit=True):
        game = super().save(commit=False)
        game.bgg_categories = [
            part.strip() for part in self.cleaned_data.get("bgg_categories_text", "").split(",") if part.strip()
        ]
        if game.bgg_id != self._initial_bgg_id:
            game.bgg_synced_at = None
        self._sync_bgg_data(game)
        if commit:
            game.save()
            self.save_m2m()
        return game

    def _sync_bgg_data(self, game):
        """Holt die Spieldaten spätestens beim Speichern von BGG nach, damit
        die Felder auch dann befüllt sind, wenn die JavaScript-Vorschläge im
        Browser nicht gegriffen haben. Fehler blockieren das Speichern nicht."""
        if not game.bgg_id:
            return
        fields_complete = all(
            [game.min_players, game.max_players, game.bgg_rating, game.complexity, game.bgg_categories]
        )
        if game.bgg_synced_at and fields_complete:
            return
        try:
            data = bgg.fetch_bgg_game(game.bgg_id)
        except (bgg.BggLookupError, ValueError) as exc:
            self.bgg_sync_error = f"BGG-Daten konnten beim Speichern nicht geladen werden ({exc})."
            return
        game.min_players = data["min_players"]
        game.max_players = data["max_players"]
        game.playtime_minutes = data["playtime_minutes"]
        game.min_age = data["min_age"]
        game.bgg_year = data["year"]
        game.complexity = data["complexity"]
        game.bgg_rating = data["rating"]
        game.bgg_description = data["description"]
        game.bgg_categories = data["categories"]
        game.bgg_mechanics = data["mechanics"]
        game.thumbnail_url = data["thumbnail_url"]
        game.bgg_synced_at = timezone.now()

    def clean_name(self):
        name = self.cleaned_data["name"]
        if self.event is not None:
            qs = GameEntry.objects.filter(event=self.event, name=name)
            if self.instance.pk:
                qs = qs.exclude(pk=self.instance.pk)
            if qs.exists():
                raise ValidationError("Ein Spiel mit diesem Namen ist für diese Veranstaltung bereits eingetragen.")
        return name


class GameBulkForm(forms.Form):
    """Mehrere Spiele auf einmal: Jede Zeile besteht aus einem Titel und
    optional einer BGG-ID. Die Zeilen kommen als gleich lange Listen
    ("name"/"bgg_id") aus dem Formular, leere Zeilen werden ignoriert."""

    MAX_ROWS = 40
    INITIAL_ROWS = 5

    type = forms.ChoiceField(label="Typ", choices=GAME_TYPE_CHOICES, initial="bring")

    def __init__(self, data=None, *, event, **kwargs):
        super().__init__(data, **kwargs)
        self.event = event
        self.rows = []
        self.row_errors = []
        if data is not None:
            names = data.getlist("name")
            bgg_ids = data.getlist("bgg_id")
            # Angehakte Kästchen werden nur mit ihrer Zeilennummer übertragen.
            explain = set(data.getlist("explain"))
            for index, name in enumerate(names):
                bgg_id = bgg_ids[index].strip() if index < len(bgg_ids) else ""
                self.rows.append({"name": " ".join(name.split()), "bgg_id": bgg_id, "explain": str(index) in explain})
        while len(self.rows) < self.INITIAL_ROWS:
            self.rows.append({"name": "", "bgg_id": "", "explain": False})

    def clean(self):
        cleaned = super().clean()
        max_length = GameEntry._meta.get_field("name").max_length
        existing = {
            name.casefold(): pk
            for pk, name in GameEntry.objects.filter(event=self.event).values_list("pk", "name")
        }
        seen = set()
        entries = []
        for row in self.rows:
            name = row["name"]
            if not name:
                continue
            key = name.casefold()
            if key in seen:
                continue
            seen.add(key)
            if len(name) > max_length:
                self.row_errors.append(f"„{name[:40]}…“ ist zu lang (höchstens {max_length} Zeichen).")
                continue
            bgg_id = None
            if row["bgg_id"]:
                if not row["bgg_id"].isdigit() or int(row["bgg_id"]) < 1:
                    self.row_errors.append(f"Die BGG-ID bei „{name}“ ist keine gültige Zahl.")
                    continue
                bgg_id = int(row["bgg_id"])
            entries.append({"name": name, "bgg_id": bgg_id, "explain": row["explain"], "existing_pk": existing.get(key)})
        if len(entries) > self.MAX_ROWS:
            self.row_errors.append(f"Bitte höchstens {self.MAX_ROWS} Spiele auf einmal eintragen.")
        if not entries and not self.row_errors:
            self.row_errors.append("Bitte mindestens einen Spieltitel eintragen.")
        if self.row_errors:
            raise ValidationError(self.row_errors)
        cleaned["entries"] = entries
        return cleaned


class BggTranslationForm(forms.Form):
    bgg_id = forms.IntegerField(min_value=1, widget=forms.HiddenInput)
    revision = forms.IntegerField(min_value=0, widget=forms.HiddenInput)
    text_de = forms.CharField(
        label="Deutsche Beschreibung",
        widget=forms.Textarea(attrs={"rows": 16}),
        help_text="Absätze bleiben erhalten. Änderungen gelten für dieses Spiel in allen Veranstaltungen.",
    )


class GameCommentForm(forms.ModelForm):
    class Meta:
        model = GameComment
        fields = ["text"]


class PlanningItemForm(forms.ModelForm):
    revision = forms.IntegerField(min_value=0, widget=forms.HiddenInput, required=False)
    PRESENTATION = {
        "orga": {
            "name": "Verantwortlichkeit",
            "labels": {"title": "Verantwortlichkeit", "notes": "Hinweise zur Organisation", "reference_url": "Link zur Aufgabe"},
            "example": "z. B. Schilder erstellen oder Material besorgen",
        },
        "advert": {
            "name": "Werbemaßnahme",
            "labels": {"title": "Wo wird Werbung gemacht?", "people": "Verantwortlich für die Werbung", "notes": "Hinweise zur Werbung", "last_done_by": "Wer hat hier zuletzt Werbung gemacht?", "reference_url": "Link"},
            "example": "z. B. Lokalzeitung, im eigenen Signal-Status oder einen Flyer ins Auto hängen",
        },
        "members": {
            "name": "TODO-Aufgabe",
            "labels": {"title": "Aufgabe / Anfrage / Reminder"},
            "example": "z. B. Mitglieder an Kuchenspenden erinnern",
        },
    }

    def __init__(self, *args, category="orga", show_status=True, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["revision"].required = bool(self.instance.pk)
        self.initial["revision"] = self.instance.revision
        if category == "orga" and not show_status:
            del self.fields["status"]
        self.category = category
        self.presentation = self.PRESENTATION[category]
        self.fields["category"].widget = forms.HiddenInput()
        self.fields["category"].disabled = True
        self.initial["category"] = category
        if category != "members":
            del self.fields["todo_period"]
        if category != "advert":
            for name in ("due_date", "published_on", "publication_url", "everyone"):
                del self.fields[name]
        for name, label in self.presentation["labels"].items():
            self.fields[name].label = label
        self.fields["title"].help_text = self.presentation["example"]
        if category == "advert":
            del self.fields["publication_url"]
            self.initial["reference_url"] = self.instance.reference_url or self.instance.publication_url
            self.fields["reference_url"].help_text = "Link zur Veröffentlichung oder zum Werbekanal."
            self.fields["published_on"].label = "Veröffentlicht am"
            self.fields["people"].help_text = "Bei „Alle können mitmachen“ wird automatisch Alle angezeigt; dieses Feld bleibt leer."
            self.fields["status"].help_text = "Aktionen für alle bleiben offen, damit weitere Personen mitmachen können."
            self.fields["last_done_by"].help_text = "Wer diesen Werbekanal bei der letzten Veranstaltung betreut hat."

    @property
    def basic_fields(self):
        advanced = {field.name for field in self.advanced_fields}
        return [field for field in self if not field.is_hidden and field.name not in advanced]

    @property
    def advanced_fields(self):
        names = ["due_date", "published_on", "reference_url", "last_done_by"] if self.category == "advert" else ["last_done_by", "reference_url"]
        return [self[name] for name in names if name in self.fields]

    @property
    def advanced_has_errors(self):
        return any(field.errors for field in self.advanced_fields)

    def save(self, commit=True):
        # Legacy publication links populate the single editable link. Preserve a
        # second, distinct legacy URL until the organizer explicitly handles it.
        if self.category == "advert" and (not self.instance.reference_url or self.instance.publication_url == self.instance.reference_url or self.instance.publication_url == self.initial.get("reference_url")):
            self.instance.publication_url = ""
        return super().save(commit=commit)

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("everyone"):
            cleaned["people"] = ""
            cleaned["status"] = "open"
        return cleaned

    class Meta:
        model = PlanningItem
        # Reihenfolge: Kernfelder zuerst, Spezialfelder (zuletzt erledigt von,
        # Link) zuletzt - das Formular-Template blendet diese unter
        # „Weitere Optionen“ ein.
        fields = ["category", "title", "everyone", "status", "people", "todo_period", "due_date", "published_on", "publication_url", "notes", "last_done_by", "reference_url"]
        labels = {"title": "Aufgabe / Anfrage / Reminder", "people": "Verantwortlich"}
        widgets = {
            "notes": forms.Textarea(attrs={"rows": 3}),
            "due_date": forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}),
            "published_on": forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}),
        }


class PlanningStatusForm(forms.ModelForm):
    revision = forms.IntegerField(min_value=0, widget=forms.HiddenInput)

    class Meta:
        model = PlanningItem
        fields = ["status"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.initial["revision"] = self.instance.revision


class PlanningPeopleForm(forms.ModelForm):
    revision = forms.IntegerField(min_value=0, widget=forms.HiddenInput)

    class Meta:
        model = PlanningItem
        fields = ["people"]
        labels = {"people": "Verantwortlich"}
        help_texts = {"people": "Ein oder mehrere Namen, mit Komma getrennt. Leer lassen, wenn noch niemand zuständig ist."}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.initial["revision"] = self.instance.revision


class AdvertReportForm(forms.Form):
    title = forms.CharField(label="Werbeort / Aktion", max_length=200, help_text="Zum Beispiel Edeka Neu-Anspach oder Feldbergcenter Neu-Anspach.")
    done = forms.BooleanField(label="Hier wurde bereits Werbung gemacht", required=False, initial=True)
    published_on = forms.DateField(label="Wann?", required=False, widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"))
    include_self = forms.BooleanField(label="Mich selbst als verantwortlich / mitwirkend eintragen", required=False, initial=True)
    collaborators = forms.CharField(label="Verantwortliche / Mitwirkende", max_length=200, required=False, help_text="Trage hier die beteiligten Personen ein, zum Beispiel Alex und Sam. Wenn du nur für andere einträgst, entferne oben das Häkchen. Ohne Häkchen und Namen bleibt die Zuständigkeit offen.")
    notes = forms.CharField(label="Notiz", max_length=2000, required=False, widget=forms.Textarea(attrs={"rows": 3}))
    revision = forms.IntegerField(min_value=0, required=False, widget=forms.HiddenInput)

    def __init__(self, *args, item=None, **kwargs):
        super().__init__(*args, **kwargs)
        if item:
            del self.fields["title"]
            del self.fields["done"]
            self.fields["revision"].required = True
            self.initial["revision"] = item.revision


class DutyScheduleForm(forms.Form):
    """Legt zuerst ein Uhrzeitraster fest (Beginn, Ende, Stunden je Zeitraum)
    und erstellt dann jeden Dienst einmal je Zeitraum – zusätzlich optional
    einen Springer-Dienst je Zeitraum. Auf-/Abbau sind einzelne Dienste außer-
    halb des Rasters und werden über DutyForm angelegt."""

    day = DaySingleChoiceField(
        queryset=EventDay.objects.none(), label="Tag", required=False, empty_label="Kein bestimmter Tag"
    )
    start_time = forms.TimeField(label="Beginn", widget=forms.TimeInput(attrs={"type": "time"}))
    end_time = forms.TimeField(label="Ende", widget=forms.TimeInput(attrs={"type": "time"}))
    slot_hours = forms.DecimalField(
        label="Stunden je Zeitraum", min_value=0.25, max_value=24, decimal_places=2, initial=2,
        help_text="Der letzte Zeitraum endet spätestens zur angegebenen Endzeit.",
    )
    titles = forms.CharField(
        label="Dienste",
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text="Ein Dienst je Zeile; jeder Dienst wird für jeden Zeitraum des Rasters angelegt.",
    )
    needed_people = forms.IntegerField(
        label="Benötigte Personen je Dienst", min_value=1, required=False,
        help_text="Leer lassen, wenn keine feste Zielzahl nötig ist.",
    )
    create_reserve = forms.BooleanField(
        label="Springer-Dienst je Zeitraum anlegen", required=False, initial=True,
    )

    def __init__(self, *args, event=None, **kwargs):
        super().__init__(*args, **kwargs)
        if event is not None:
            self.fields["day"].queryset = event.days.all()

    def clean_titles(self):
        titles = [title for title in (line.strip() for line in self.cleaned_data["titles"].splitlines()) if title]
        if not titles:
            raise ValidationError("Mindestens ein Dienst ist erforderlich.")
        return titles

    def clean(self):
        cleaned_data = super().clean()
        start_time = cleaned_data.get("start_time")
        end_time = cleaned_data.get("end_time")
        if start_time and end_time and start_time >= end_time:
            raise ValidationError("Das Ende muss nach dem Beginn liegen.")
        return cleaned_data


class DutyRasterForm(forms.Form):
    """Kopfdaten beim Bearbeiten eines Rasters; Zeilen und Spalten kommen aus
    RasterSlotFormSet und RasterTaskFormSet."""

    day = DaySingleChoiceField(
        queryset=EventDay.objects.none(), label="Tag", required=False, empty_label="Kein bestimmter Tag"
    )
    version = forms.CharField(widget=forms.HiddenInput)
    confirm_signup_loss = forms.BooleanField(label="Ja, diese Dienste samt Eintragungen löschen", required=False)

    def __init__(self, *args, event=None, **kwargs):
        super().__init__(*args, **kwargs)
        if event is not None:
            self.fields["day"].queryset = event.days.all()


class RasterSlotForm(forms.Form):
    """Eine Zeile des Rasters: ein Zeitraum."""

    orig = forms.CharField(required=False, widget=forms.HiddenInput)
    start_time = forms.TimeField(
        label="Beginn", required=False, widget=forms.TimeInput(attrs={"type": "time"}, format="%H:%M")
    )
    end_time = forms.TimeField(
        label="Ende", required=False, widget=forms.TimeInput(attrs={"type": "time"}, format="%H:%M")
    )
    remove = forms.BooleanField(label="entfernen", required=False)

    def clean(self):
        cleaned = super().clean()
        if not cleaned.get("remove") and not self.errors:
            start, end = cleaned.get("start_time"), cleaned.get("end_time")
            if not start or not end:
                raise ValidationError("Beginn und Ende angeben.")
            if start >= end:
                raise ValidationError("Das Ende muss nach dem Beginn liegen.")
        return cleaned


class RasterTaskForm(forms.Form):
    """Eine Spalte des Rasters: eine Aufgabe."""

    orig = forms.CharField(required=False, widget=forms.HiddenInput)
    title = forms.CharField(label="Aufgabe", max_length=200, required=False)
    needed_people = forms.IntegerField(label="Personen", min_value=1, required=False)
    mixed = forms.BooleanField(required=False, widget=forms.HiddenInput)
    remove = forms.BooleanField(label="entfernen", required=False)

    def clean(self):
        cleaned = super().clean()
        if not cleaned.get("remove") and not cleaned.get("title") and "title" not in self.errors:
            self.add_error("title", "Bitte die Aufgabe benennen.")
        return cleaned


class BaseRasterFormSet(forms.BaseFormSet):
    """Unberührte neue Zeilen oder Spalten zählen nicht; Doppelte sind ein
    Fehler, weil sie im Raster nicht unterscheidbar wären."""

    def entries(self):
        return {
            index: form.cleaned_data for index, form in enumerate(self.forms)
            if form.cleaned_data and (form.cleaned_data.get("orig") or not form.cleaned_data.get("remove"))
        }

    def clean(self):
        if any(self.errors):
            return
        seen, originals = set(), set()
        for entry in self.entries().values():
            if entry["orig"]:
                if entry["orig"] in originals:
                    raise ValidationError("Das Formular ist widersprüchlich. Bitte lade die Seite neu.")
                originals.add(entry["orig"])
            if entry["remove"]:
                continue
            key = self.identity(entry)
            if key in seen:
                raise ValidationError(self.duplicate_message)
            seen.add(key)


class BaseRasterSlotFormSet(BaseRasterFormSet):
    duplicate_message = "Ein Zeitraum steht doppelt im Raster."

    def identity(self, entry):
        return (entry["start_time"], entry["end_time"])


class BaseRasterTaskFormSet(BaseRasterFormSet):
    duplicate_message = "Eine Aufgabe steht doppelt im Raster."

    def identity(self, entry):
        return entry["title"].casefold()


RasterSlotFormSet = forms.formset_factory(RasterSlotForm, formset=BaseRasterSlotFormSet, extra=0, max_num=100, validate_max=True)
RasterTaskFormSet = forms.formset_factory(RasterTaskForm, formset=BaseRasterTaskFormSet, extra=0, max_num=30, validate_max=True)


class AdvertIdentityForm(forms.ModelForm):
    class Meta:
        from .models import AdvertIdentity
        model = AdvertIdentity
        fields = ["name", "aliases"]
        widgets = {"aliases": forms.Textarea(attrs={"rows": 3})}
        help_texts = {"aliases": "Zum Beispiel m.muster; Erika Muster. Ein Alias pro Zeile oder mit Semikolon getrennt. Gilt für diese Veranstaltung."}

    def clean(self):
        from .advert_score import split_names, name_key
        cleaned = super().clean()
        name = cleaned.get("name", "").strip()
        if len(split_names(name)) != 1:
            self.add_error("name", "Bitte genau eine Person angeben.")
        names = {name_key(n) for n in [name, *split_names(cleaned.get("aliases", ""))] if n}
        for identity in self.instance.event.advert_identities.exclude(pk=self.instance.pk):
            other = {name_key(n) for n in [identity.name, *split_names(identity.aliases)]}
            if names & other:
                raise forms.ValidationError("Ein Name ist bereits einer anderen Person zugeordnet. Bitte bearbeite die bestehende Zuordnung.")
        return cleaned
