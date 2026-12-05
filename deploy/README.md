# Produktive Compose-Dateien

Hier liegen die Compose-Dateien der beiden laufenden Instanzen, wie sie auf dem
Server stehen:

| Datei | Server | Art |
| --- | --- | --- |
| `veranstaltungen/docker-compose.yml` | `/home/containers/projects/veranstaltungen/docker-compose.yml` | Code per Bind-Mount (`./app`), Neustart genügt |
| `veranstaltungen-teamsiebel/compose.yml` | `/home/containers/projects/veranstaltungen-teamsiebel/compose.yml` | Image wird aus `./app` gebaut |

Sie enthalten keine Geheimnisse - alle Zugangsdaten kommen aus der `.env`
neben der jeweiligen Datei auf dem Server. Die Dateien sind die Vorlage und
die Dokumentation des Stacks; die Server-Kopien sind maßgeblich.

## Warum das Skript sie nicht verteilt

`scripts/deploy.sh` überträgt nur den Code (`git archive` nach `app/`) und
erstellt die Container neu. Die Compose-Dateien bleiben auf dem Server, weil
dort Dinge stehen, die das Repo nicht kennen darf: das Image-Tag der Instanz
teamsiebel (`<commit>-<zeit>`, beim Deploy gesetzt), die Ports
(`127.0.0.1:18240` / `18241`) und die Sicherungen
`compose.yml.before-<commit>`. Ein automatisches Überschreiben würde einen
`docker compose up` mitten im Deploy auslösen und das Tag zerstören.

## Änderungen an der Compose-Datei

1. Datei hier ändern und committen.
2. Auf dem Server nachziehen (`ssh` unter den Benutzer `containers`, vorher
   eine Sicherung `cp compose.yml compose.yml.before-<grund>` anlegen).
3. `scripts/deploy.sh` rollt den Code aus und baut dabei neu.

Das Skript vergleicht die Repo-Vorlage mit dem Serverstand und warnt, wenn
beide auseinanderlaufen. Das Image-Tag der Instanz teamsiebel wird beim
Vergleich ausgeblendet, weil es ohnehin bei jedem Deploy wechselt.

## .env

Die `.env` jeder Instanz bleibt auf dem Server und wird nie versioniert.
`SITE_DOMAIN` daraus nimmt das Deploy-Skript für die Erreichbarkeitsprüfung;
fehlt sie, überspringt es die Prüfung mit Hinweis.
