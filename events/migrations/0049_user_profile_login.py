from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("events", "0048_event_attendance_roles"),
    ]

    operations = [
        migrations.AddField(
            model_name="userprofile",
            name="login_mode",
            field=models.CharField(
                choices=[
                    ("both", "E-Mail-Code oder Passwort mit zweitem Faktor"),
                    ("password", "Nur Passwort mit zweitem Faktor"),
                ],
                default="both",
                help_text="Bestimmt, ob zusätzlich zum Passwort auch der Anmeldecode per E-Mail möglich bleibt.",
                max_length=16,
                verbose_name="Anmeldeart",
            ),
        ),
        migrations.AddField(
            model_name="userprofile",
            name="recovery_codes",
            field=models.JSONField(
                blank=True, default=list, verbose_name="Wiederherstellungscodes (Hashwerte)"
            ),
        ),
        migrations.AddField(
            model_name="userprofile",
            name="totp_confirmed_at",
            field=models.DateTimeField(
                blank=True, null=True, verbose_name="Zweiter Faktor eingerichtet am"
            ),
        ),
        migrations.AddField(
            model_name="userprofile",
            name="totp_secret",
            field=models.CharField(
                blank=True, default="", max_length=64, verbose_name="Geheimnis der Authenticator-App"
            ),
        ),
    ]
