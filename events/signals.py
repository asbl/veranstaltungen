from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.signals import user_logged_in
from django.db import transaction
from django.db.models.signals import post_delete, pre_save
from django.dispatch import receiver
from .account_forms import REMEMBER_SESSION_KEY
from .models import ListAttachment


@receiver(user_logged_in)
def apply_remember_choice(sender, request, user, **kwargs):
    """allauth wertet "angemeldet bleiben" beim Login per E-Mail-Code nicht
    aus. Ohne Häkchen endet die Anmeldung mit der Browsersitzung."""
    if request is None or not hasattr(request, "session"):
        return
    remember = request.session.pop(REMEMBER_SESSION_KEY, False)
    request.session.set_expiry(settings.REMEMBER_LOGIN_SECONDS if remember else 0)


@receiver(pre_save, sender=get_user_model())
def lowercase_account_email(sender, instance, **kwargs):
    """allauth sucht Adressen nur klein geschrieben; sonst käme bei Konten aus
    createsuperuser oder dem Django-Admin nie ein Anmeldecode an."""
    instance.email = (instance.email or "").lower()


@receiver(post_delete, sender=ListAttachment)
def delete_attachment_file(sender, instance, **kwargs):
    if instance.file:
        storage, name = instance.file.storage, instance.file.name
        transaction.on_commit(lambda: storage.delete(name))
