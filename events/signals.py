from allauth.account.signals import user_logged_in as account_logged_in
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.signals import user_logged_in
from django.db import transaction
from django.db.models.signals import post_delete, post_save, pre_save
from django.dispatch import receiver
from .account_forms import ASK_NAME_SESSION_KEY, REMEMBER_SESSION_KEY
from .models import ListAttachment


@receiver(user_logged_in)
def apply_remember_choice(sender, request, user, **kwargs):
    """allauth wertet "angemeldet bleiben" beim Login per E-Mail-Code nicht
    aus. Ohne Häkchen endet die Anmeldung mit der Browsersitzung."""
    if request is None or not hasattr(request, "session"):
        return
    remember = request.session.pop(REMEMBER_SESSION_KEY, False)
    request.session.set_expiry(settings.REMEMBER_LOGIN_SECONDS if remember else 0)


@receiver(account_logged_in)
def ask_for_display_name(sender, request, user, **kwargs):
    """Nur bei der Anmeldung über allauth (Code per E-Mail); siehe
    AskDisplayNameMiddleware."""
    profile = getattr(user, "profile", None)
    if not (profile and profile.display_name) and not user.get_full_name():
        request.session[ASK_NAME_SESSION_KEY] = True


@receiver(pre_save, sender=get_user_model())
def lowercase_account_email(sender, instance, **kwargs):
    """allauth sucht Adressen nur klein geschrieben; sonst käme bei Konten aus
    createsuperuser oder dem Django-Admin nie ein Anmeldecode an."""
    instance.email = (instance.email or "").lower()
    instance._previous_email = None
    if instance.pk and not kwargs.get("raw"):
        instance._previous_email = sender.objects.filter(pk=instance.pk).values_list("email", flat=True).first()


@receiver(post_save, sender=get_user_model())
def replace_login_addresses(sender, instance, created, raw=False, **kwargs):
    """Ein Konto, eine Anmeldeadresse: Ändert sich die Kontoadresse (etwa im
    Django-Admin), führt die alte nicht mehr ins Konto. Sonst behielte, wer
    das alte Postfach hat, den Zugang. Die neue Adresse gilt erst nach dem
    ersten Code als bestätigt."""
    previous = getattr(instance, "_previous_email", None)
    if created or raw or previous is None or previous == instance.email:
        return
    from allauth.account.models import EmailAddress

    EmailAddress.objects.filter(user=instance).exclude(email__iexact=instance.email).delete()
    if instance.email:
        address, _ = EmailAddress.objects.get_or_create(user=instance, email=instance.email)
        if not address.primary:
            address.primary = True
            address.save(update_fields=["primary"])


@receiver(post_delete, sender=ListAttachment)
def delete_attachment_file(sender, instance, **kwargs):
    if instance.file:
        storage, name = instance.file.storage, instance.file.name
        transaction.on_commit(lambda: storage.delete(name))
