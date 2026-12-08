# Passwort, zweiter Faktor und Anmeldeart

Standardmäßig bleibt alles wie bisher: Die Anmeldung läuft über einen
Anmeldecode per E-Mail. Wer möchte, richtet sich in **Einstellungen**
(`/konto/`) ein Passwort und optional einen zweiten Faktor ein und legt fest,
welche Wege für das eigene Konto erlaubt sind.

## Anmeldearten

| Anmeldeart | Anmeldecode per E-Mail | Passwort | Zweiter Faktor |
| --- | --- | --- | --- |
| E-Mail-Code oder Passwort mit zweitem Faktor (Standard) | ja | ja | ja, wenn eingerichtet |
| Nur Passwort mit zweitem Faktor | nein | ja (Pflicht) | ja, wenn eingerichtet |

„Nur Passwort“ verschickt keine Anmeldecodes mehr an dieses Konto. Wer es
trotzdem über die Login-Maske oder den Zugang einer Veranstaltung versucht,
bekommt statt eines Codes eine kurze Mail mit dem Weg zur
Passwort-Anmeldung (`/accounts/anmelden/`); die Antwort im Browser bleibt
neutral, damit sich Konten nicht aufzählen lassen.

## Passwort

Gesetzt oder geändert wird es unter Einstellungen → Passwort. Ein vorhandenes
Passwort muss dabei eingegeben werden. Es gelten die üblichen
Passwortregeln (`AUTH_PASSWORD_VALIDATORS`). Nach einer Änderung bleiben nur
die eigene Sitzung angemeldet, andere Geräte müssen sich neu anmelden.

Ein vergessenes Passwort setzt das Orga-Team zurück (Django-Admin). Wer die
Anmeldeart „beides“ nutzt, kommt auch mit einem E-Mail-Anmeldecode wieder
herein und vergibt sich das Passwort selbst neu.

## Zweiter Faktor (TOTP)

Der zweite Faktor lässt sich erst einrichten, wenn ein Passwort gesetzt ist -
er gehört zum Passwort-Weg. Der Ablauf:

1. Einstellungen → Zweiter Faktor einrichten: Die Seite zeigt einen QR-Code
   (und das Geheimnis zum Abtippen) für Google Authenticator, Aegis,
   1Password und ähnliche Apps.
2. Der erste angezeigte sechsstellige Code bestätigt die Einrichtung. Erst
   danach ist der Faktor aktiv.
3. Die zehn Wiederherstellungscodes erscheinen genau einmal. Jeder Code
   funktioniert einmalig und ersetzt den App-Code, wenn das Telefon weg ist.

Das Geheimnis liegt in `UserProfile.totp_secret`, die
Wiederherstellungscodes nur als SHA-256-Hashwerts (`recovery_codes`). Beides
wird im Django-Admin weder angezeigt noch bearbeitet; dort gibt es stattdessen
die Aktion „Zweiten Faktor zurücksetzen (Gerät verloren)“, die auch die
Anmeldeart auf „beides“ zurückstellt.

## Wo der zweite Faktor greift

`events.middleware.SecondFactorMiddleware` hält jede Sitzung an, in der ein
Konto mit aktivem zweiten Faktor nur mit Passwort hereingekommen ist. Bis zum
Code auf `/accounts/2fa/` sind nur diese Seiten erreichbar:

- die Bestätigungsseite selbst,
- der Logout (sonst käme niemand aus einer Sitzung mit verlorenem Gerät heraus),
- statische Dateien.

Damit gilt der zweite Faktor auch für den Django-Admin-Login (`/admin/`), der
die Passwortprüfung von Django selbst nutzt. Anmeldungen per E-Mail-Code gelten
als bestätigt: Der Code stammt bereits aus dem eigenen Postfach, also aus einem
zweiten Kanal. Für die Anmeldung mit Code an einer Veranstaltung
(`Event.allow_code_login`, siehe README) gilt das ausdrücklich **nicht**: Der
Code kommt von der Orga, nicht von der Person. Ein Konto mit eingerichtetem
App-Code muss ihn nach der Anmeldung mit Veranstaltungs- oder persönlichem Code
trotzdem eingeben - sonst könnte eine Orga sich einen Code für den Ersteller
ausstellen und wäre als dieses Konto angemeldet. Aus demselben Grund bekommen
Mitarbeiter, Superuser und Konten mit aktivem zweitem Faktor keinen
persönlichen Code (`events/code_login.py`, `can_issue_code`).

Technisch merkt sich die Sitzung die Wege (allauth führt dazu
`account_authentication_methods`): `password`, `code` (Anmeldecode per E-Mail),
`mfa` und `event_code` (Veranstaltungs-/persönlicher Code). Die Regeln
stehen gebündelt in `events/account_auth.py`, damit Formulare, Views und
Middleware dieselbe Quelle nutzen.

## Grenzen und Drosselung

- Falsche App-Codes und falsche Passwörter werden gezählt: 8 falsche Codes bzw.
  10 falsche Passwörter je Konto und Adresse sperren den Versuch für 15 Minuten
  (Cache-basiert, siehe `events/account_auth.py`).
- Ein „Passwort vergessen“-Link existiert bewusst nicht; die Anmeldewege sind
  E-Mail-Code und Passwort. Für Konten mit „nur Passwort“ bleibt der Weg über
  das Orga-Team.
- Der zweite Faktor schützt nur die Anmeldung. Wer bereits angemeldet ist,
  bleibt es - Sitzungen enden mit dem Browser oder nach 30 Tagen, wenn
  „angemeldet bleiben“ gewählt wurde.
- Persönliche Veranstaltungscodes sind befristet (`EVENT_LOGIN_CODE_TTL_DAYS`,
  Standard 90 Tage) und werden an Verwaltungskonten und Konten mit aktivem
  zweitem Faktor nicht ausgegeben. Für alle anderen Konten bleibt es eine
  bewusste Handlung der Orga: Wer einen Code ausstellt, kann sich damit als
  diese Person anmelden. Das steht im Orga-Protokoll der Veranstaltung. Wer das
  ganz ausschließen will, gibt Codes nur an Konten ohne E-Mail-Adresse aus -
  die brauchen ihn als einzigen Weg zurück.

## Tests

`events/test_account_login.py` deckt die TOTP-Bausteine (inklusive
RFC-6238-Referenzwert), die Passwort-Anmeldung, die Sperre des Anmeldecodes,
den zweiten Faktor samt Wiederherstellungscodes, den Admin-Login und die
Einstellungsseite ab.
