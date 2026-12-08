from django.contrib import admin
from django.contrib.auth import get_user_model
from django.contrib.auth.admin import UserAdmin
from django.contrib.auth.models import Permission
from django import forms

from .forms import OptionalAccentColorInput
from .models import (
    LOGIN_MODE_BOTH,
    Answer,
    AnswerLike,
    AnswerReaction,
    Attendance,
    BroughtPerson,
    Decline,
    Duty,
    DutySignup,
    Event,
    EventDay,
    EventLoginCode,
    GameBringClaim,
    GameComment,
    GameEntry,
    GameInterest,
    Idea,
    IdeaComment,
    IdeaCommentNotification,
    IdeaLike,
    OrgaActionLog,
    PlanningItem,
    PotluckClaim,
    PotluckItem,
    Question,
    QuestionLike,
    QuestionReaction,
    Slot,
    SlotComment,
    SlotSignup,
    SiteSettings,
    UserProfile,
)


class EventDayInline(admin.TabularInline):
    model = EventDay
    extra = 1


class BroughtPersonInline(admin.TabularInline):
    model = BroughtPerson
    extra = 0


class EventAdminForm(forms.ModelForm):
    """Auch im Admin gibt es keine Veranstaltung ohne Zugangspasswort."""

    access_password = forms.CharField(
        label="Zugangspasswort",
        required=False,
        widget=forms.PasswordInput(render_value=False),
        help_text="Pflicht für neue Veranstaltungen. Beim Bearbeiten leer lassen, um es beizubehalten.",
    )

    class Meta:
        model = Event
        exclude = ["access_password_hash"]
        widgets = {"accent_color": OptionalAccentColorInput}

    def clean(self):
        cleaned = super().clean()
        if not cleaned.get("access_password") and not self.instance.has_access_password:
            self.add_error("access_password", "Jede Veranstaltung braucht ein Zugangspasswort.")
        return cleaned

    def save(self, commit=True):
        if self.cleaned_data.get("access_password"):
            self.instance.set_access_password(self.cleaned_data["access_password"])
        return super().save(commit)


@admin.register(Event)
class EventAdmin(admin.ModelAdmin):
    form = EventAdminForm
    list_display = ("title", "location", "has_access_password", "created_by", "created_at")
    filter_horizontal = ("editors",)
    inlines = [EventDayInline]


@admin.register(Attendance)
class AttendanceAdmin(admin.ModelAdmin):
    list_display = ("event", "display_name", "role", "is_surprise")
    list_filter = ("event", "role", "is_surprise")
    inlines = [BroughtPersonInline]


@admin.register(PotluckItem)
class PotluckItemAdmin(admin.ModelAdmin):
    list_display = ("title", "event", "needed_quantity", "unit", "variable_quantity", "variable_per_persons", "target_quantity", "remaining", "created_by")
    list_filter = ("event",)


@admin.register(PotluckClaim)
class PotluckClaimAdmin(admin.ModelAdmin):
    list_display = ("item", "person_label", "quantity", "entered_by")


@admin.register(Idea)
class IdeaAdmin(admin.ModelAdmin):
    list_display = ("text", "event", "author", "created_at")
    list_filter = ("event",)


admin.site.register(IdeaComment)
admin.site.register(IdeaLike)


@admin.register(IdeaCommentNotification)
class IdeaCommentNotificationAdmin(admin.ModelAdmin):
    list_display = ("recipient", "comment", "created_at", "sent_at")
    list_filter = ("sent_at",)


@admin.register(Slot)
class SlotAdmin(admin.ModelAdmin):
    list_display = ("title", "event", "day", "start_time", "end_time", "max_participants", "signup_count")
    list_filter = ("event", "day")


admin.site.register(SlotSignup)
admin.site.register(SlotComment)


@admin.register(GameEntry)
class GameEntryAdmin(admin.ModelAdmin):
    list_display = ("name", "event", "type", "bgg_id", "min_players", "max_players", "bgg_rating", "bgg_synced_at", "created_by")
    list_filter = ("event", "type")


admin.site.register(GameComment)
admin.site.register(GameInterest)
admin.site.register(GameBringClaim)
admin.site.register(EventDay)
admin.site.register(BroughtPerson)


@admin.register(UserProfile)
class UserProfileAdmin(admin.ModelAdmin):
    """Konten mit Passwort und zweitem Faktor.

    Das Geheimnis der Authenticator-App und die Hashwerte der
    Wiederherstellungscodes werden hier bewusst nicht angezeigt - sie
    ermöglichen sonst die Anmeldung. Wer Gerät und Codes verloren hat, wendet
    sich an die Orga; die Aktion setzt beides zurück.
    """

    list_display = ("user", "display_name", "login_mode", "has_password", "second_factor")
    list_filter = ("login_mode",)
    search_fields = ("user__username", "user__email", "display_name")
    exclude = ("totp_secret", "recovery_codes")
    readonly_fields = ("totp_confirmed_at",)
    actions = ("reset_second_factor",)

    @admin.display(description="Passwort", boolean=True)
    def has_password(self, obj):
        return obj.user.has_usable_password()

    @admin.display(description="Zweiter Faktor", boolean=True)
    def second_factor(self, obj):
        return obj.mfa_active

    @admin.action(description="Zweiten Faktor zurücksetzen (Gerät verloren)")
    def reset_second_factor(self, request, queryset):
        for profile in queryset:
            profile.totp_secret = ""
            profile.totp_confirmed_at = None
            profile.recovery_codes = []
            profile.login_mode = LOGIN_MODE_BOTH
            profile.save(update_fields=["totp_secret", "totp_confirmed_at", "recovery_codes", "login_mode"])
        self.message_user(request, f"Zweiter Faktor für {queryset.count()} Konto/Konten zurückgesetzt.")


@admin.register(EventLoginCode)
class EventLoginCodeAdmin(admin.ModelAdmin):
    """Persönliche Zugangscodes (ohne E-Mail).

    Der Code selbst ist nur als Hashwert gespeichert und wird hier nicht
    angezeigt - er lässt sich nicht zurückrechnen. Neue Codes vergibt die Orga
    unter „Zugangscodes“ in der Veranstaltung, wo der Klartext einmal
    erscheint; hier ist nur zu sehen, wer einen Code hat.
    """

    list_display = ("event", "user", "created_at", "expires_at", "created_by", "last_used_at")
    list_filter = ("event",)
    search_fields = ("user__username", "user__email")
    exclude = ("code_hash",)
    readonly_fields = ("created_at", "expires_at", "last_used_at")

    def has_add_permission(self, request):
        """Codes entstehen in der Veranstaltung, wo der Klartext einmal
        erscheint - hier ließe sich nur ein Hashwert eintippen."""
        return False


@admin.register(Duty)
class DutyAdmin(admin.ModelAdmin):
    list_display = ("title", "event", "day", "needed_people", "signup_count", "created_by")
    list_filter = ("event", "day")


admin.site.register(DutySignup)


@admin.register(Decline)
class DeclineAdmin(admin.ModelAdmin):
    list_display = ("event", "user", "created_at")
    list_filter = ("event",)


@admin.register(Question)
class QuestionAdmin(admin.ModelAdmin):
    list_display = ("text", "event", "author", "created_at")
    list_filter = ("event",)


admin.site.register(Answer)
admin.site.register(QuestionLike)
admin.site.register(QuestionReaction)
admin.site.register(AnswerLike)
admin.site.register(AnswerReaction)


@admin.register(OrgaActionLog)
class OrgaActionLogAdmin(admin.ModelAdmin):
    list_display = ("created_at", "actor", "event", "description")
    list_filter = ("event", "actor")
    readonly_fields = ("event", "actor", "description", "created_at")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


class PlanningItemAdminForm(forms.ModelForm):
    edit_revision = forms.IntegerField(min_value=0, widget=forms.HiddenInput, required=False)

    class Meta:
        model = PlanningItem
        fields = "__all__"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["edit_revision"].required = bool(self.instance.pk)
        self.initial["edit_revision"] = self.instance.revision

    def clean(self):
        cleaned = super().clean()
        if self.instance.pk:
            # Django's admin wraps change-form POSTs in a transaction.
            current = PlanningItem.objects.select_for_update().get(pk=self.instance.pk)
            if cleaned.get("edit_revision") != current.revision:
                raise forms.ValidationError("Dieser Eintrag wurde inzwischen geändert. Bitte lade den aktuellen Stand und gleiche deine Eingaben ab.")
        return cleaned


@admin.register(PlanningItem)
class PlanningItemAdmin(admin.ModelAdmin):
    form = PlanningItemAdminForm
    list_display = ("title", "event", "category", "status", "people", "last_done_by", "due_date", "published_on")
    list_filter = ("event", "category", "status")

    def save_model(self, request, obj, form, change):
        from .views import _log_planning_changes
        from .forms import PlanningItemForm
        previous = None
        if change:
            old = PlanningItem.objects.get(pk=obj.pk)
            previous = {field: getattr(old, field) for field in PlanningItemForm._meta.fields}
            obj.revision = old.revision + 1
        super().save_model(request, obj, form, change)
        _log_planning_changes(request, obj.event, obj, previous)

    def delete_model(self, request, obj):
        OrgaActionLog.objects.create(event=obj.event, actor=request.user, description=f'{obj.get_category_display()}: „{obj.title}“ im Admin gelöscht')
        super().delete_model(request, obj)

    def delete_queryset(self, request, queryset):
        for obj in queryset:
            self.delete_model(request, obj)


class ColorInput(forms.TextInput):
    """HTML-Farbwähler (`input type="color"`), der nur #rrggbb liefert."""

    input_type = "color"


class SiteSettingsAdminForm(forms.ModelForm):
    """Akzentfarbe als Farbwähler statt als Textfeld."""

    class Meta:
        model = SiteSettings
        fields = "__all__"
        widgets = {"accent_color": ColorInput()}


@admin.register(SiteSettings)
class SiteSettingsAdmin(admin.ModelAdmin):
    """Singleton: es gibt genau einen Datensatz (pk=1) mit Name, Logo und
    Akzentfarbe des Betreibers. Das Logo liegt als Datei unter MEDIA_ROOT,
    nicht im Code; aus der Akzentfarbe leitet das Stylesheet alle übrigen
    Farbtöne ab."""

    form = SiteSettingsAdminForm
    fieldsets = (
        (None, {"fields": ("name", "logo", "accent_color")}),
    )

    def has_add_permission(self, request):
        return not SiteSettings.objects.exists()

    def has_delete_permission(self, request, obj=None):
        return False


def _add_event_permission():
    return Permission.objects.get(content_type__app_label="events", codename="add_event")


class EventCreatorUserAdmin(UserAdmin):
    """Kontenliste mit dem Recht, Veranstaltungen anzulegen und zu klonen.

    Das Recht ist Djangos „events.add_event“; Admins (Superuser) haben es immer.
    """

    list_display = UserAdmin.list_display + ("may_create_events",)
    actions = ("allow_event_creation", "revoke_event_creation")

    @admin.display(boolean=True, description="Darf Veranstaltungen anlegen")
    def may_create_events(self, user):
        return user.has_perm("events.add_event")

    @admin.action(description="Anlegen von Veranstaltungen erlauben", permissions=["change"])
    def allow_event_creation(self, request, queryset):
        _add_event_permission().user_set.add(*queryset)
        self.message_user(request, f"{queryset.count()} Konto/Konten dürfen jetzt Veranstaltungen anlegen.")

    @admin.action(description="Anlegen von Veranstaltungen entziehen", permissions=["change"])
    def revoke_event_creation(self, request, queryset):
        _add_event_permission().user_set.remove(*queryset)
        self.message_user(request, f"Recht bei {queryset.count()} Konto/Konten entzogen (Admins behalten es).")


admin.site.unregister(get_user_model())
admin.site.register(get_user_model(), EventCreatorUserAdmin)
