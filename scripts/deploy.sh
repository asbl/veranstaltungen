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
# Voraussetzungen: SSH-Zugang zum Server (DEPLOY_SSH_HOST) per Schlüssel, dort
# sudo für den Anmeldebenutzer und rootless Docker unter dem Benutzer
# DEPLOY_RUN_USER. Verlangt sudo ein Passwort, fragt das Skript einmal im
# Terminal danach. Ohne Terminal liest es die erste Zeile der Datei in
# DEPLOY_SUDO_PASSWORD_FILE. Das Passwort geht nur über stdin an sudo.
#
# Vor dem Ausrollen prüft das Skript, ob der Commit gepusht ist, ob der lokale
# Branch hinter origin liegt und (mit --require-ci) ob die GitHub-Actions-
# Testsuite für genau diesen Commit grün ist. Warnungen sind Standard,
# --require-pushed und --require-ci machen daraus einen Abbruch.
set -euo pipefail

SSH_HOST="${DEPLOY_SSH_HOST:-migration-new}"
RUN_USER="${DEPLOY_RUN_USER:-containers}"
REMOTE_BASE="${DEPLOY_REMOTE_BASE:-/home/containers/projects}"
# Wartezeit nach dem Neustart: frisch gestartete Container brauchen Migration
# und Gunicorn-Start, bevor sie 200 liefern.
VERIFY_TRIES="${DEPLOY_VERIFY_TRIES:-20}"
VERIFY_DELAY="${DEPLOY_VERIFY_DELAY:-3}"
# So lange wartet --require-ci auf ein laufendes Urteil (Sekunden).
CI_WAIT="${DEPLOY_CI_WAIT:-600}"
WORKFLOW="tests.yml"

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
REQUIRE_PUSHED=0
REQUIRE_CI=0
REQUESTED=()

die() { printf '\033[31mFehler:\033[0m %s\n' "$*" >&2; exit 1; }
say() { printf '\033[36m==>\033[0m %s\n' "$*"; }
step() { printf '    %s\n' "$*"; }
warn() { printf '\033[33mHinweis:\033[0m %s\n' "$*" >&2; }

# Ist der auszurollende Commit in origin/main? Existiert er nur lokal, fehlt er
# auf GitHub - wer von dort neu aufsetzt, bekommt einen anderen Stand.
check_origin() {
  if ! git fetch --quiet origin 2>/dev/null; then
    warn "git fetch origin fehlgeschlagen - Herkunft des Commits ungeprüft"
    return 0
  fi
  if git rev-parse --verify --quiet origin/main >/dev/null \
    && git merge-base --is-ancestor "$COMMIT" origin/main 2>/dev/null; then
    step "Commit ist in origin/main enthalten"
  else
    warn "$SHORT ist nicht in origin/main - dieser Stand existiert nur lokal"
    if [ "$REQUIRE_PUSHED" = 1 ]; then
      die "$SHORT ist nicht gepusht (--require-pushed)"
    fi
  fi

  local upstream behind
  upstream="$(git rev-parse --abbrev-ref --symbolic-full-name '@{upstream}' 2>/dev/null || true)"
  if [ -n "$upstream" ]; then
    behind="$(git rev-list --count "HEAD..$upstream" 2>/dev/null || echo 0)"
    if [ "${behind:-0}" -gt 0 ]; then
      warn "lokaler Branch liegt $behind Commit(s) hinter $upstream - erst ziehen, dann ausrollen"
    fi
  fi
}

# Urteil der GitHub-Actions-Testsuite für genau diesen Commit.
check_ci() {
  if [ "$REQUIRE_CI" = 1 ]; then
    command -v gh >/dev/null || die "--require-ci braucht die GitHub-CLI (gh)"
  fi

  local run status conclusion id waited=0
  run="$(gh run list --workflow="$WORKFLOW" --commit "$COMMIT" --limit 1 \
      --json databaseId,status,conclusion \
      --jq '.[0] | "\(.status)\t\(.conclusion)\t\(.databaseId)"' 2>/dev/null || true)"
  if [ -z "$run" ]; then
    if [ "$REQUIRE_CI" = 1 ]; then
      die "kein Lauf von $WORKFLOW für $SHORT gefunden (gepusht?)"
    fi
    step "kein CI-Lauf zu $SHORT gefunden"
    return 0
  fi

  IFS=$'\t' read -r status conclusion id <<< "$run"
  while [ "$status" != "completed" ]; do
    if [ "$waited" -ge "$CI_WAIT" ]; then
      warn "CI-Lauf $id ist nach ${CI_WAIT}s noch nicht fertig ($status)"
      if [ "$REQUIRE_CI" = 1 ]; then
        die "CI-Urteil fehlt (--require-ci, Lauf $id)"
      fi
      return 0
    fi
    step "warte auf CI-Lauf $id ($status, ${waited}s)"
    sleep 10
    waited=$((waited + 10))
    run="$(gh run list --workflow="$WORKFLOW" --commit "$COMMIT" --limit 1 \
        --json databaseId,status,conclusion \
        --jq '.[0] | "\(.status)\t\(.conclusion)\t\(.databaseId)"' 2>/dev/null || true)"
    IFS=$'\t' read -r status conclusion id <<< "$run"
  done

  if [ "$conclusion" = "success" ]; then
    step "CI-Lauf $id: success"
    return 0
  fi
  warn "CI-Lauf $id für $SHORT ist $conclusion (gh run view $id --log-failed)"
  if [ "$REQUIRE_CI" = 1 ]; then
    die "Testsuite nicht grün (--require-ci, Lauf $id)"
  fi
}

usage() {
  cat <<'TXT'
Aufruf: scripts/deploy.sh [Instanz ...] [Optionen]

Ohne Instanzangabe werden alle Instanzen ausgerollt.

  --ref <rev>        Revision ausrollen statt HEAD (Rollback)
  --dry-run          nur anzeigen, nichts verändern
  --allow-dirty      auch mit uncommitteten Änderungen ausrollen
  --no-verify        Erreichbarkeitsprüfung überspringen
  --require-pushed   abbrechen, wenn der Commit nicht in origin/main liegt
  --require-ci       abbrechen, wenn die Testsuite für den Commit nicht grün ist
  -h, --help         diese Hilfe

Vor jedem Ausrollen wird gewarnt, wenn der Commit nicht in origin/main liegt,
der lokale Branch hinter origin liegt oder eine Compose-Datei auf dem Server
von der Vorlage unter deploy/ abweicht.
TXT
  exit 0
}

while [ $# -gt 0 ]; do
  case "$1" in
    --ref) if [ $# -lt 2 ]; then die "--ref braucht eine Revision"; fi; REF="$2"; shift 2 ;;
    --dry-run) DRY_RUN=1; shift ;;
    --allow-dirty) ALLOW_DIRTY=1; shift ;;
    --no-verify) VERIFY=0; shift ;;
    --require-pushed) REQUIRE_PUSHED=1; shift ;;
    --require-ci) REQUIRE_CI=1; shift ;;
    -h|--help) usage ;;
    -*) die "Unbekannte Option: $1" ;;
    *) REQUESTED+=("$1"); shift ;;
  esac
done

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"
if [ ! -d .git ]; then die "$REPO_ROOT ist kein Git-Repository"; fi

DIRTY=0
if [ -n "$(git status --porcelain)" ]; then
  if [ "$ALLOW_DIRTY" = 0 ]; then
    die "Arbeitsverzeichnis ist nicht sauber - bitte committen oder --allow-dirty nutzen"
  fi
  DIRTY=1
fi

TARGET_REF="${REF:-HEAD}"
if ! COMMIT="$(git rev-parse --verify "$TARGET_REF^{commit}" 2>/dev/null)"; then
  die "Revision '$TARGET_REF' ist unbekannt"
fi
SHORT="$(git rev-parse --short=12 "$COMMIT")"
say "Deploy aus $REPO_ROOT: $SHORT $(git log -1 --format=%s "$COMMIT")"
if [ "$DIRTY" = 1 ]; then
  warn "Arbeitsverzeichnis ist nicht sauber - ausgerollt wird $SHORT, nicht die offenen Änderungen"
fi
if [ "$DRY_RUN" = 1 ]; then say "Probelauf - es wird nichts verändert"; fi
check_origin
check_ci

# Bleibt leer, solange sudo auf dem Server kein Passwort verlangt.
SUDO_PASSWORD=""

ssh_host() { ssh -o BatchMode=yes -o ConnectTimeout=20 "$SSH_HOST" "$@"; }

# Führt einen Befehl als RUN_USER auf dem Server aus, stdin geht an den Befehl.
# Mit Passwort liest "sudo -S" genau die erste Zeile von stdin; "-k" erzwingt
# die Abfrage, damit diese Zeile nie beim Befehl selbst landet.
as_run_user() {
  if [ -z "$SUDO_PASSWORD" ]; then
    ssh_host "sudo -n -u $RUN_USER $1"
  else
    { printf '%s\n' "$SUDO_PASSWORD"; cat; } | ssh_host "sudo -S -k -p '' -u $RUN_USER $1"
  fi
}

# Führt ein Skript (stdin) als RUN_USER auf dem Server aus.
remote() { as_run_user "bash -s"; }

# Prüft Anmeldung und sudo einmal vorab und holt bei Bedarf das Passwort.
connect() {
  local status=0 file="${DEPLOY_SUDO_PASSWORD_FILE:-}"
  ssh_host true </dev/null >/dev/null 2>&1 \
    || die "SSH-Anmeldung an $SSH_HOST nicht möglich (Schlüssel freigeschaltet?)"
  as_run_user true </dev/null >/dev/null 2>&1 || status=$?
  if [ "$status" = 0 ]; then return 0; fi

  if [ -n "$file" ]; then
    [ -r "$file" ] || die "DEPLOY_SUDO_PASSWORD_FILE ist nicht lesbar: $file"
    IFS= read -r SUDO_PASSWORD < "$file" || true
  elif [ -t 0 ]; then
    IFS= read -rsp "sudo-Passwort auf $SSH_HOST: " SUDO_PASSWORD
    printf '\n' >&2
  else
    die "sudo auf $SSH_HOST verlangt ein Passwort: im Terminal starten oder DEPLOY_SUDO_PASSWORD_FILE setzen"
  fi
  [ -n "$SUDO_PASSWORD" ] || die "kein sudo-Passwort angegeben"
  as_run_user true </dev/null >/dev/null 2>&1 \
    || die "sudo als $RUN_USER auf $SSH_HOST fehlgeschlagen (Passwort falsch?)"
}

wanted() {
  if [ ${#REQUESTED[@]} -eq 0 ]; then return 0; fi
  local name
  for name in "${REQUESTED[@]}"; do
    if [ "$name" = "$1" ]; then return 0; fi
  done
  return 1
}

# Die Compose-Datei auf dem Server gehört dem Betreiber (Ports, Image-Tag,
# Sicherungen) - das Skript überschreibt sie nicht. Es sagt nur Bescheid, wenn
# sie von der Vorlage unter deploy/ abweicht, damit die Vorlage nicht
# stillschweigend falsch wird. Kommentare und der beim Deploy gesetzte
# Image-Tag fallen beim Vergleich raus; sie sind Absicht, kein Drift.
compose_drift() {
  local name="$1" root="$2" compose="$3"
  local template="deploy/$name/$compose"
  if [ ! -f "$template" ]; then
    return 0
  fi
  local mine theirs
  mine="$(compose_signature < "$template")"
  theirs="$(remote <<EOS | compose_signature
cat "$root/$compose" 2>/dev/null || true
EOS
)"
  if [ "$mine" = "$theirs" ]; then
    step "Compose-Datei entspricht deploy/$name/$compose"
  else
    warn "Compose-Datei $root/$compose weicht von $template ab - bitte nachziehen (deploy/README.md)"
  fi
}

compose_signature() {
  grep -v '^[[:space:]]*#' | sed -E '/^[[:space:]]*image:.*local\//s#:[A-Za-z0-9._<>-]+$#:<TAG>#' | md5sum | cut -d' ' -f1
}

if [ "$DRY_RUN" = 0 ]; then connect; fi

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
      media|logs|staticfiles|cache|.git|.git-retired|.deploy-source)
        skipped=$((skipped + 1))
        continue
        ;;
    esac
    printf '%s\n' "$path" >> /tmp/.deploy-deleted.$$
  done <<< "$list"

  if [ -s /tmp/.deploy-deleted.$$ ]; then
    # Liste hochladen, dann auf dem Server zeilenweise löschen. Kein
    # Quoting-Trick: der Ablauf steht als Skript da, wo er läuft.
    as_run_user "tee $app/.deploy-deleted >/dev/null" < /tmp/.deploy-deleted.$$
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

  compose_drift "$name" "$root" "$compose"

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
    | as_run_user "tar -x -C $app" \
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
