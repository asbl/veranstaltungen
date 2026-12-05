#!/usr/bin/env bash
# Deployt die Veranstaltungen-Instanzen auf den Server - aus diesem lokalen
# Repository heraus. Quelle ist der lokale Commit: kein `git pull` auf dem
# Server, kein Umweg über GitHub. Ausgerollt wird der Baum von HEAD (oder von
# --ref), ein Rollback ist damit `--ref <alte-sha>`.
#
# Ablauf je Instanz:
#   1. Vorher ausgelieferte Commit-SHA vom Server lesen (.deployed-commit).
#   2. Nur Dateien entfernen, die zwischen altem und neuem Stand gelöscht
#      wurden. Ansonsten wird überschrieben statt gespiegelt - Laufzeitdaten
#      (media, logs, staticfiles, cache) und nicht versionierte Dateien
#      bleiben damit erhalten.
#   3. `git archive` einspielen (nur versionierte Dateien).
#   4. Container neu erstellen; bei gebauten Instanzen mit neuem Image-Tag,
#      damit wirklich neu gebaut wird (vorherige compose.yml bleibt als
#      Sicherung liegen).
#   5. Erreichbarkeit über SITE_DOMAIN prüfen (HTTP 200).
#
# Aufruf:
#   scripts/deploy.sh                      # alle Instanzen, HEAD
#   scripts/deploy.sh veranstaltungen      # nur eine Instanz
#   scripts/deploy.sh --ref e35a4cf        # Rollback auf einen älteren Stand
#   scripts/deploy.sh --dry-run            # nur zeigen, was passieren würde
#
# Voraussetzungen: SSH-Zugang zum Server (DEPLOY_SSH_HOST), dort
# passwortloses sudo für den Anmeldebenutzer und rootless Docker unter dem
# Benutzer DEPLOY_RUN_USER.
set -euo pipefail

SSH_HOST="${DEPLOY_SSH_HOST:-migration-new}"
RUN_USER="${DEPLOY_RUN_USER:-containers}"
REMOTE_BASE="${DEPLOY_REMOTE_BASE:-/home/containers/projects}"
# Wartezeit nach dem Neustart: frisch gestartete Container brauchen Migration
# und Gunicorn-Start, bevor sie 200 liefern.
VERIFY_TRIES="${DEPLOY_VERIFY_TRIES:-20}"
VERIFY_DELAY="${DEPLOY_VERIFY_DELAY:-3}"

# Name | Wurzelverzeichnis | Compose-Datei | Art | Image-Tag-Präfix (nur build)
#   bind  = Code wird in den Container eingehängt, Neustart genügt
#   build = Image wird aus app/ gebaut, neuer Tag erzwingt den Neubau
INSTANCES=(
  "veranstaltungen|$REMOTE_BASE/veranstaltungen|docker-compose.yml|bind|"
  "veranstaltungen-teamsiebel|$REMOTE_BASE/veranstaltungen-teamsiebel|compose.yml|build|local/veranstaltungen-teamsiebel"
)

REF=""
DRY_RUN=0
ALLOW_DIRTY=0
VERIFY=1
REQUESTED=()

die() { printf '\033[31mFehler:\033[0m %s\n' "$*" >&2; exit 1; }
say() { printf '\033[36m==>\033[0m %s\n' "$*"; }
step() { printf '    %s\n' "$*"; }

usage() {
  cat <<'TXT'
Aufruf: scripts/deploy.sh [Instanz ...] [Optionen]

Ohne Instanzangabe werden alle Instanzen ausgerollt.

  --ref <rev>    Revision ausrollen statt HEAD (Rollback)
  --dry-run      nur anzeigen, nichts verändern
  --allow-dirty  auch mit uncommitteten Änderungen ausrollen
  --no-verify    Erreichbarkeitsprüfung überspringen
  -h, --help     diese Hilfe
TXT
  exit 0
}

while [ $# -gt 0 ]; do
  case "$1" in
    --ref) if [ $# -lt 2 ]; then die "--ref braucht eine Revision"; fi; REF="$2"; shift 2 ;;
    --dry-run) DRY_RUN=1; shift ;;
    --allow-dirty) ALLOW_DIRTY=1; shift ;;
    --no-verify) VERIFY=0; shift ;;
    -h|--help) usage ;;
    -*) die "Unbekannte Option: $1" ;;
    *) REQUESTED+=("$1"); shift ;;
  esac
done

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"
if [ ! -d .git ]; then die "$REPO_ROOT ist kein Git-Repository"; fi

if [ -n "$(git status --porcelain)" ]; then
  if [ "$ALLOW_DIRTY" = 0 ]; then
    die "Arbeitsverzeichnis ist nicht sauber - bitte committen oder --allow-dirty nutzen"
  fi
  say "Achtung: ausgerollt wird der Commit $SHORT - nicht die uncommitteten Änderungen"
fi

TARGET_REF="${REF:-HEAD}"
if ! COMMIT="$(git rev-parse --verify "$TARGET_REF^{commit}" 2>/dev/null)"; then
  die "Revision '$TARGET_REF' ist unbekannt"
fi
SHORT="$(git rev-parse --short=12 "$COMMIT")"
say "Deploy aus $REPO_ROOT: $SHORT $(git log -1 --format=%s "$COMMIT")"
if [ "$DRY_RUN" = 1 ]; then say "Probelauf - es wird nichts verändert"; fi

# Führt ein Skript (stdin) als RUN_USER auf dem Server aus.
remote() { ssh -o BatchMode=yes -o ConnectTimeout=10 "$SSH_HOST" "sudo -n -u $RUN_USER bash -s"; }

wanted() {
  if [ ${#REQUESTED[@]} -eq 0 ]; then return 0; fi
  local name
  for name in "${REQUESTED[@]}"; do
    if [ "$name" = "$1" ]; then return 0; fi
  done
  return 1
}

if [ "$DRY_RUN" = 0 ]; then
  if ! remote <<< 'true' >/dev/null 2>&1; then
    die "SSH als $RUN_USER@$SSH_HOST nicht möglich"
  fi
fi

# Dateien, die in der neuen Fassung nicht mehr vorkommen, auf dem Server
# entfernen. Geschützte Verzeichnisse bleiben unangetastet.
remove_deleted() {
  local app="$1" previous="$2" list path skipped=0
  list="$(git diff --name-only --diff-filter=D "$previous" "$COMMIT" || true)"
  if [ -z "$list" ]; then
    step "keine gelöschten Dateien"
    return 0
  fi
  : > /tmp/.deploy-deleted.$$
  while IFS= read -r path; do
    case "${path%%/*}" in
      media|logs|staticfiles|cache|.git)
        skipped=$((skipped + 1))
        continue
        ;;
    esac
    printf '%s\n' "$path" >> /tmp/.deploy-deleted.$$
  done <<< "$list"

  if [ -s /tmp/.deploy-deleted.$$ ]; then
    # Liste hochladen, dann auf dem Server zeilenweise löschen. Kein
    # Quoting-Trick: der Ablauf steht als Skript da, wo er läuft.
    ssh -o BatchMode=yes -o ConnectTimeout=10 "$SSH_HOST" \
      "sudo -n -u $RUN_USER tee $app/.deploy-deleted >/dev/null" < /tmp/.deploy-deleted.$$
    remote <<EOS
set -e
cd "$app"
while IFS= read -r f; do
  if [ -n "\$f" ]; then rm -f -- "\$f"; fi
done < .deploy-deleted
rm -f .deploy-deleted
EOS
  fi
  rm -f /tmp/.deploy-deleted.$$
  step "$(grep -c . <<< "$list") gelöschte Datei(en) abgeglichen, $skipped geschützte übersprungen"
}

deploy_instance() {
  local name="$1" root="$2" compose="$3" kind="$4" image_prefix="$5"
  local app="$root/app" previous domain status tag

  say "Instanz $name ($kind)"

  if [ "$DRY_RUN" = 1 ]; then
    step "würde $SHORT nach $app einspielen und $compose neu erstellen"
    return 0
  fi

  previous="$(remote <<EOS | tr -d '\r\n'
cat "$app/.deployed-commit" 2>/dev/null || true
EOS
)"
  step "vorher: ${previous:-unbekannt} -> $SHORT"

  if [ -n "$previous" ] && git cat-file -e "$previous^{commit}" 2>/dev/null; then
    remove_deleted "$app" "$previous"
  else
    step "kein bekannter Vorgänger - ohne Löschabgleich"
  fi

  git archive --format=tar "$COMMIT" \
    | ssh -o BatchMode=yes -o ConnectTimeout=20 "$SSH_HOST" "sudo -n -u $RUN_USER tar -x -C $app" \
    || die "Übertragung nach $app fehlgeschlagen"
  remote <<EOS
set -e
printf '%s\n' "$SHORT" > "$app/.deployed-commit"
date -Is > "$app/.deployed-at"
EOS
  step "Code eingespielt"

  if [ "$kind" = "build" ]; then
    tag="$image_prefix:$SHORT-$(date +%y%m%d%H%M)"
    remote <<EOS
set -e
cd "$root"
cp -a "$compose" "$compose.before-$SHORT"
sed -i "s#image: $image_prefix:[^ ]*#image: $tag#g" "$compose"
grep -F "image: $image_prefix" "$compose" | head -2
EOS
    step "Image-Tag: $tag"
    remote <<EOS
set -e
cd "$root"
docker compose -f "$compose" up -d --build web
docker compose -f "$compose" up -d --no-build cron
EOS
  else
    remote <<EOS
set -e
cd "$root"
docker compose -f "$compose" up -d --no-deps --force-recreate web cron
EOS
  fi
  step "Container neu erstellt"

  if [ "$VERIFY" = 1 ]; then
    domain="$(remote <<EOS | tr -d '\r\n'
sed -n 's/^SITE_DOMAIN=//p' "$root/.env" | tr -d '"'
EOS
)"
    if [ -z "$domain" ]; then
      step "keine SITE_DOMAIN in $root/.env - Prüfung übersprungen"
    else
      # Frisch erstellte Container antworten erst nach Migration und
      # Gunicorn-Start - deshalb warten statt sofort zu scheitern.
      status="$(remote <<EOS | tr -d '\r\n'
tries=0
code=000
while [ "\$tries" -lt "$VERIFY_TRIES" ]; do
  tries=\$((tries + 1))
  code=\$(curl -sS -o /dev/null -w '%{http_code}' --max-time 10 "https://$domain/" || echo 000)
  if [ "\$code" = "200" ]; then break; fi
  sleep "$VERIFY_DELAY"
done
printf '%s nach %s Versuch(en)' "\$code" "\$tries"
EOS
)"
      step "https://$domain -> $status"
      case "$status" in
        200*) ;;
        *) die "$name antwortet mit $status" ;;
      esac
    fi
  fi
}

for entry in "${INSTANCES[@]}"; do
  IFS='|' read -r name root compose kind image_prefix <<< "$entry"
  if wanted "$name"; then
    deploy_instance "$name" "$root" "$compose" "$kind" "$image_prefix"
  fi
done

say "Fertig: $SHORT"
