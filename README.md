# Veranstaltungen

Self-hostbares Organisations-Tool für Veranstaltungen eines Vereins oder
Anbieters: Anmeldungen, Mitbringliste, Dienste, Spielelisten (mit
BoardGameGeek-Abgleich), Ideen, Fragen, Orga-Planung und Druckansichten -
passwortlos per E-Mail-Anmeldecode, auf Wunsch mit eigenem Passwort und
zweitem Faktor.

Das Tool ist bewusst **mandantenfähig im Branding**: Vereinsname, Logo und
Impressumsdaten liegen nicht im Code, sondern pro Instanz in der Datenbank
bzw. in lokalen Dateien/Umgebungsvariablen. Dadurch kann derselbe Code von
beliebigen Anbietern selbst gehostet werden.

## Schnellstart (Docker Compose)

Voraussetzungen: Docker mit Compose, ein laufender Traefik-Reverse-Proxy mit
ACME (z. B. `alpnresolver`) und ein externes Docker-Netz `veranstaltungen_proxy`:

```bash
docker network create veranstaltungen_proxy   # falls nicht vorhanden
cp .env.example .env                          # und Werte anpassen (siehe unten)
docker compose up -d --build
```

Der Web-Container führt beim Start automatisch `migrate` und `collectstatic`
aus. Ein Cron-Container ruft alle 5 Minuten die Management-Commands
(`sync_bgg_games`, `send_idea_comment_notifications`, `prune_unconfirmed_accounts`,
`auto_translate_games`, `send_error_report`) auf.

Ohne Traefik kannst du stattdessen direkt auf den Port zugreifen, z. B. mit
einem `docker-compose.override.yml` (gitignored), der `ports: ["8000:8000"]`
und `SITE_DOMAIN=localhost` setzt.

## Konfiguration (`.env`)

| Variable | Bedeutung |
| --- | --- |
| `SITE_DOMAIN` | Domain der Instanz, z. B. `events.example.org` (Traefik-Hostregel, E-Mail-Links, `Site`-Eintrag) |
| `DJANGO_SECRET_KEY` | Pflicht in Produktion (`DJANGO_DEBUG=0`); z. B. `python -c "import secrets; print(secrets.token_urlsafe(50))"` |
| `DJANGO_DEBUG` | `0` in Produktion |
| `DJANGO_ALLOWED_HOSTS` / `DJANGO_CSRF_TRUSTED_ORIGINS` | Hosts der Instanz |
| `SITE_NAME` (Alias `ORGANIZATION_NAME`) | Name des Vereins/Anbieters (Titel, Header, E-Mail-Betreff) |
| `THEME_ACCENT_COLOR` | Akzentfarbe der Instanz als Hex-Wert (Standard `#009a38`); alle übrigen Farbtöne werden daraus abgeleitet |
| `ATTENDANCE_ROLES_DEFAULT` | `1` (Standard) oder `0` - Voreinstellung für neue Veranstaltungen, ob die Anmeldung nach Mitglied/Nichtmitglied fragt |
| `POSTGRES_DB` / `POSTGRES_USER` / `POSTGRES_PASSWORD` | Datenbank-Zugang |
| `EMAIL_BACKEND_MODE` | `console` (Dev) oder `smtp` (Produktion) + `EMAIL_*` |
| `DEFAULT_FROM_EMAIL` | Absender der Systemmails |
| `ERROR_REPORT_EMAILS` | Empfänger des Fehlerberichts (Cron) |
| `IMPRINT_NAME/STREET/CITY/EMAIL` | Betreiberangaben für Impressum/Datenschutz - nur lokal in `.env`, nie im Repo |
| `BGG_API_TOKEN` | optionales BoardGameGeek-API-Token |
| `DEEPL` | optionaler DeepL-Key für Übersetzungen von Spielbeschreibungen |

## Branding anpassen (Name, Logo & Akzentfarbe)

- Im Admin (als Staff/Superuser) unter **„Betreiber-Einstellungen“**: Name
  setzen, Logo hochladen und die **Akzentfarbe** wählen. Das Logo liegt dann
  unter `media/site/` (gitignored) und wird öffentlich über `/logo/` ausgeliefert.
- Alternativ `SITE_NAME` und `THEME_ACCENT_COLOR` in der `.env` setzen (beim
  ersten Start per Migration in die Datenbank übernommen).
- **Eine Farbe genügt:** eingestellt wird nur die Akzentfarbe. Hover- und
  Aktiv-Zustand, die getönten Flächen (`.pill`, `.attendee-summary`,
  `.game-actions`, ...), die Linien und die Druckansichten entstehen mit
  `color-mix()` daraus, ebenso der Platzhalter im Seitenkopf. Die Schriftfarbe
  auf der Akzentfarbe (weiß oder dunkel) wählt `events/theme.py` nach der
  Helligkeit. Für Text (Links, Überschriften) und für Flächen mit weißer
  Schrift dunkelt die Seite die Farbe bei Bedarf so weit ab, dass der Kontrast
  WCAG AA (4,5:1) erreicht; gespeichert bleibt der eingestellte Wert.
  Der Wert muss eine Hex-Farbe sein - `#009a38` oder kurz `#0a8`; alles andere
  lehnt das Formular ab bzw. verhindert bei `THEME_ACCENT_COLOR` den Start. Ein
  leerer `THEME_ACCENT_COLOR=` bedeutet Standardfarbe.
- Ohne hochgeladenes Logo wird ein Platzhalter in der Akzentfarbe angezeigt.

## Überraschungsgäste

Pro Veranstaltung lässt sich unter „Weitere Optionen“ die **Anmeldung als
Überraschungsgast** erlauben (standardmäßig aus). Wer sich so anmeldet, gibt
seinen Namen an, erscheint aber in Listen, Zusagen, Druckansichten, Neuigkeiten
und Excel-Export nur als „Überraschungsgast“ - auch für die Orga. Die Orga kann
einen Namen unter „Anmeldungen bearbeiten“ nach Rückfrage anzeigen lassen; das
wird ohne den Namen protokolliert. Ideen, Fragen, Kommentare, Planungseinträge
und Absagen zeigen weiterhin den Anzeigenamen. In den Detailmasken des
Django-Admins sind die Daten für Superuser einsehbar.

## Mitglieder und Nichtmitglieder

Pro Veranstaltung lässt sich unter „Weitere Optionen“ einstellen, ob die Anmeldung
einen **Status** (Mitglied/Nichtmitglied) abfragt (standardmäßig ja). Ist die Option
abgeschaltet, entfallen Status und „Eingeladen durch“: Die Anmeldung fragt nur noch
Namen, Anwesenheitstage und Kommentar ab, die Anwesenheitsliste zeigt alle Personen
in einer Liste (ohne Zählung nach Mitgliedern und Nichtmitgliedern) und der
Excel-Export hat keine Status-Spalte. Bereits gespeicherte Angaben bleiben erhalten
und erscheinen wieder, sobald die Option eingeschaltet wird. Für Instanzen, die
grundsätzlich keine Mitglieder führen, setzt `ATTENDANCE_ROLES_DEFAULT=0` die
Voreinstellung für neu angelegte Veranstaltungen; bestehende Veranstaltungen
werden weiterhin je Veranstaltung umgestellt.

## Passwort, zweiter Faktor und Anmeldeart

Ohne Zutun bleibt die Anmeldung passwortlos: Ein Anmeldecode geht per E-Mail
raus. Unter **Einstellungen** (`/konto/`) kann jedes Konto zusätzlich ein
Passwort und einen zweiten Faktor (Authenticator-App, TOTP) einrichten und
wählen, ob der E-Mail-Code weiter möglich bleibt oder nur noch Passwort und
zweiter Faktor gelten. Die Anmeldung mit Passwort läuft über
`/accounts/anmelden/`; der zweite Faktor wird danach auf `/accounts/2fa/`
abgefragt und gilt auch für den Django-Admin. Details, Grenzen und Sperren
stehen in [docs/passwort-und-zweiter-faktor.md](docs/passwort-und-zweiter-faktor.md).

## Freischaltung, Rückweg und Anzeigename

Wer das Zugangspasswort eingegeben hat, wird in derselben Sitzung nicht noch
einmal danach gefragt, auch nicht beim Anmelden. Die Freischaltung liegt in der
Sitzung, gilt höchstens 30 Tage (`EVENT_ACCESS_TTL`) und verfällt, sobald sich
das Passwort ändert. Angemeldete mit Zusage oder Absage kommen ohne Passwort in
ihre Veranstaltung, auch auf einem anderen Gerät und nach einem Passwortwechsel.
Nach der Anmeldung aus einer Liste heraus steht man wieder beim selben Eintrag.
Wer noch keinen Namen hinterlegt hat, wird nach der Anmeldung per E-Mail-Code
einmal danach gefragt (`/konto/name/`).

## Begriffe und Eingabehilfen

In der Oberfläche heißt das Konto-Anmelden **Einloggen**, die Teilnahme
**Ich komme**. Es gibt drei Codes: den **Veranstaltungscode** (in der
Einladung), den **Code aus der E-Mail** und den **persönlichen Code** (ohne
E-Mail). „Passwort“ meint nur das eigene Konto. Der Code aus der E-Mail lässt
sich zweimal erneut senden. Wer ohne Login eine Frage, Idee oder einen
Kommentar absendet, findet den Text nach dem Einloggen wieder im Feld
(`draft-keeper.js`, nur im selben Tab).

## Einladungslink

Die Orga findet auf der Veranstaltungsseite unter „(Orga:) Einladungslink“ einen
Link mit QR-Code, der die Veranstaltung ohne Eintippen des Codes öffnet
(`events/invite.py`). Er gilt, bis sich der Veranstaltungscode ändert. Wer ihn
weitergibt, gibt den Zugang weiter.

Die Login-Seiten nennen Veranstaltung und Anlass; „30 Tage eingeloggt bleiben“
ist beim Code per E-Mail vorausgewählt, bei der Passwort-Anmeldung nicht.

## Anmeldung nur mit Code (ohne E-Mail)

Pro Veranstaltung lässt sich unter „Weitere Optionen“ die **Anmeldung nur mit
Code, ohne E-Mail** einschalten (standardmäßig aus). Auf der Zugangsseite
erscheint dann das Feld **Code**, das zwei Wege kennt:

- **Gemeinsamer Veranstaltungscode:** das Zugangspasswort der Veranstaltung.
  Wer es zusammen mit seinem Namen eingibt, ist ohne Konto mit E-Mail und ohne
  Anmeldecode drin. Dabei entsteht ein Konto ohne Adresse; der persönliche Code
  dafür wird einmalig angezeigt. Denselben Namen nimmt die Veranstaltung kein
  zweites Mal an: Wer schon ein Konto hat, meldet sich mit seinem persönlichen
  Code an (oder lässt sich von der Orga einen neuen geben), Namensvetter
  ergänzen ihren Namen, etwa „Ada M.“.
- **Persönliche Codes:** Die Orga vergibt sie unter „(Orga:) Zugangscodes“ an
  einzelne Personen der Veranstaltung. Ein persönlicher Code meldet dieselbe
  Person auch auf einem anderen Gerät an – ohne E-Mail und ohne das
  Zugangspasswort der Veranstaltung.

Der Anmeldeknopf der Veranstaltungsseite führt direkt zu diesem Formular, auch
wenn jemand über eine Aktion ohne Konto hereinkommt; wer ein Konto mit
E-Mail-Adresse hat, kann daneben weiterhin den E-Mail-Weg wählen.

Gespeichert wird nur der SHA-256-Hashwert des Codes (`EventLoginCode`); der
Klartext erscheint genau einmal. Ein Code gilt **befristet**
(`EVENT_LOGIN_CODE_TTL_DAYS`, Standard 90 Tage): Danach – oder wenn er verloren
geht – erzeugt die Orga einen neuen, der alte gilt dann nicht mehr. Die
Übersicht zeigt deshalb nie Codes, sondern nur, wer einen hat, bis wann er gilt
und wann er zuletzt benutzt wurde. Falsche
Codes und falsche Zugangspasswörter zählen getrennt (je 5 Fehlversuche in
15 Minuten) - ein vertippter Code sperrt also nicht den Passwort-Weg derselben
Adresse. Neue Konten über den gemeinsamen Code sind wie Anmeldungen über die
Anmeldeseite begrenzt (`ACCOUNT_RATE_LIMITS["auto_signup"]`, 20 je Stunde und
IP).

Keinen persönlichen Code gibt es für Konten mit eigenem Zugangsweg:
Mitarbeiter, Superuser und Konten mit aktivem zweitem Faktor. Sonst könnte eine
Orga sich einen Code für den Ersteller ausstellen und wäre als dieses Konto
angemeldet, ohne dessen Passwort und App-Code – die Seite sagt an der Stelle,
dass hier kein Code vergeben wird.

Für die Praxis: Die Zusage braucht einen eingetragenen Tag. Steht der Termin
noch nicht fest, sagt die Seite das - statt eine Anmeldung stillschweigend zu
verwerfen.

Konten ohne E-Mail-Adresse haben keinen Anmeldecode und kein „Passwort
vergessen“: Der persönliche Code ist ihr einziger Weg zurück, in der Übersicht
sind sie mit „ohne E-Mail“ markiert. Wird die Option abgeschaltet, entfernt die
Veranstaltung die persönlichen Codes - sonst würden sie beim nächsten
Einschalten stillschweigend wieder gelten. Ein Code meldet sofort an, ersetzt
aber **keinen** zweiten Faktor: Hat das Konto einen App-Code eingerichtet,
verlangt die Seite ihn danach trotzdem (siehe
[docs/passwort-und-zweiter-faktor.md](docs/passwort-und-zweiter-faktor.md)).

## Wer darf Veranstaltungen anlegen?

Nur Admins (Superuser) und Konten, die ein Admin dafür auswählt. Im Django-Admin
unter „Benutzer“ die Konten ankreuzen und die Aktion „Anlegen von Veranstaltungen
erlauben“ (oder „… entziehen“) ausführen; die Spalte „Darf Veranstaltungen
anlegen“ zeigt den Stand. Technisch ist es das Recht `events.add_event`. Es gilt
auch für das Klonen, zusätzlich zum Orga-Recht an der Vorlage.

## Veranstaltung klonen

Über „(Orga:) Veranstaltung klonen“ auf der Veranstaltungsseite entsteht aus einer
Vorlage eine neue Veranstaltung - der übliche Weg für die nächste Runde (z. B. aus
der Sommerspielerei eine Neujahrsspielerei). Übernommen werden Beschreibung, Ort,
Optionen, das Zugangspasswort (gleicher Einladungscode) und nach Wahl Tage und
Zeiten, Listeneinstellungen mit Beschreibungen und Anhängen, Dienste, Angebote,
Spieleliste, Mitbringliste, Planungsaufgaben und Orga-Team.

Nicht übernommen werden die Beiträge von Personen: Anmeldungen, Absagen, Zusagen
(Spiele, Mitbringliste, Dienste, Angebote), Kommentare, Ideen, Fragen, Reaktionen,
Interesse und Besuche. Persönliche Zugangscodes gehören ebenfalls zur Person -
die Option „Anmeldung nur mit Code“ gilt in der Kopie, die Codes werden dort neu
vergeben. Die Kopie beginnt also mit dem gewohnten Aufbau; den Inhalt
bringen die neuen Leute mit.

- Die Tage werden so verschoben, dass der erste Tag auf das eingegebene Datum fällt;
  der Abstand zwischen den Tagen bleibt erhalten.
- Planungsaufgaben starten auf „Offen“ und ohne Zuständigkeiten; wer sie beim letzten
  Mal gemacht hat, bleibt als „zuletzt gemacht von“ erhalten, Fälligkeiten wandern
  mit demselben Abstand mit.
- Angebote hängen an Tagen - ohne Tage lassen sie sich nicht übernehmen (das Formular
  weist darauf hin).
- Ohne Browser geht es auch per Verwaltungsbefehl:

```bash
docker compose exec web python manage.py clone_event "Sommerspielerei" \
    --title "Neujahrsspielerei-27" --first-day 2027-01-02 --without planning
```

  `--without` nimmt `days`, `lists`, `duties`, `slots`, `games`, `potluck`, `planning`
  oder `orga` und ist mehrfach erlaubt; ohne `--first-day` werden keine Tage übernommen.

## Deployment

Ausgerollt wird **aus diesem lokalen Repository** - nicht per `git pull` auf dem
Server und nicht über GitHub. `scripts/deploy.sh` überträgt den Baum eines
Commits per SSH und erstellt die Container neu:

```bash
scripts/deploy.sh                      # alle Instanzen, HEAD
scripts/deploy.sh veranstaltungen      # nur eine Instanz
scripts/deploy.sh --ref e35a4cf        # Rollback auf einen älteren Stand
scripts/deploy.sh --dry-run            # nur anzeigen, was passieren würde
scripts/deploy.sh --require-ci         # nur bei grüner Testsuite ausrollen
```

Vor dem Ausrollen prüft das Skript die Herkunft des Commits: es warnt, wenn der
Stand nicht in `origin/main` liegt, wenn der lokale Branch hinter `origin`
liegt oder wenn eine Compose-Datei auf dem Server von der Vorlage unter
`deploy/` abweicht. `--require-pushed` und `--require-ci` machen daraus einen
Abbruch; `--require-ci` wartet bis zu `DEPLOY_CI_WAIT` Sekunden (Standard 600)
auf das Urteil der Testsuite zum auszurollenden Commit.

Je Instanz liest das Skript den zuletzt ausgelieferten Commit auf dem Server
(`app/.deployed-commit`), entfernt nur Dateien, die seither gelöscht wurden,
spielt `git archive` ein und erstellt die Container neu. Laufzeitdaten
(`media`, `logs`, `staticfiles`, `cache`) und die `.env` bleiben unberührt -
überschrieben statt gespiegelt, damit nichts Race-artiges verschwindet.
Instanzen, die ihr Image aus `app/` bauen, bekommen einen neuen Image-Tag
(`<commit>-<zeit>`), damit der Neubau erzwungen wird; die vorherige
`compose.yml` bleibt als `compose.yml.before-<commit>` liegen.

Die Compose-Dateien der Instanzen liegen als Vorlage unter `deploy/` (siehe
[deploy/README.md](deploy/README.md)); ausgerollt wird nur der Code, die
Compose-Datei auf dem Server bleibt Handarbeit.

Die Instanzen und ihre Pfade stehen oben im Skript (`INSTANCES`). Überschreiben
lassen sie sich per Umgebung: `DEPLOY_SSH_HOST`, `DEPLOY_RUN_USER`,
`DEPLOY_REMOTE_BASE`, `DEPLOY_CI_WAIT`. Voraussetzungen: SSH-Zugang zum Server
per Schlüssel, dort sudo und rootless Docker unter dem Container-Benutzer.
Verlangt sudo ein Passwort, fragt das Skript einmal im Terminal danach; ohne
Terminal liest es die erste Zeile der Datei in `DEPLOY_SUDO_PASSWORD_FILE`. Ein
sauberes Arbeitsverzeichnis ist Pflicht (`--allow-dirty` rollt trotzdem nur den
Commit aus).

Getestet wird auf GitHub: `.github/workflows/tests.yml` startet die Suite bei
jedem Push gegen ein echtes PostgreSQL (inklusive der zwei Tests, die unter
SQLite übersprungen werden). Lokal bleibt
`docker compose exec web python manage.py test` der kurze Weg.

Der Server-Checkout in `/home/containers/projects/veranstaltungen/app` ist nur
noch Ziel, nicht Quelle: sein Git-Verzeichnis liegt als `.git-retired`
daneben, `.deploy-source` erklärt das vor Ort. Ein `git pull` dort rollt
nichts mehr aus.

## Entwicklung

```bash
docker compose exec web python manage.py test        # Testsuite (514 Tests)
docker compose exec web python manage.py shell
docker compose logs -f web                           # Login-Codes landen im Dev-Log
```

Stack: Django 5, django-allauth (passwortloser E-Mail-Code-Login), PostgreSQL,
WhiteNoise, Gunicorn, openpyxl (Teilnehmer-Export), requests (BGG-API).

## Verzeichnisstruktur

```
config/            Django-Projekt (settings, urls, wsgi)
events/            App: Modelle, Views, Templates, Migrationen, Management-Commands
templates/         Projekt-Templates (base.html, allauth, legal, account)
docs/              Doku zu einzelnen Features
deploy/            Produktive Compose-Dateien der Instanzen (Vorlage)
scripts/           Betreiber-Skripte (Deploy, DB-Backup)
```

Hinweis: `events/management/commands/prepare_taunus26.py` und der Abschnitt
in `docs/public-events.md` sind ein **Beispiel** eines einmaligen
Vorbereitungslaufs für eine konkrete Veranstaltung des ursprünglichen
Betreibers - für neue Instanzen nicht nötig (läuft ohne passende Daten als
No-op).

## Datenschutz

Es gibt keine Werbung, Analyse oder Tracking-Cookies. Details stehen im
Datenschutz-Dialog der Anwendung (siehe `templates/legal/footer.html`).
Sicherheitshinweise und Meldung von Schwachstellen: siehe [SECURITY.md](SECURITY.md).

## Lizenz

[MIT](LICENSE)
