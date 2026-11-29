#!/usr/bin/env bash
# NuOrb server – one-command install, update and repair.
#
#   curl -fsSL https://github.com/Anarki-LNX/nuorb/releases/latest/download/install.sh | bash
#   curl -fsSL https://github.com/Anarki-LNX/nuorb/releases/latest/download/install.sh | bash -s -- --lang de
#
# Works from any shell (bash runs the script). Run it again to update or repair. Options: --help
# Never opens ports to the internet, never runs sudo without asking.
set -Eeuo pipefail

REPO="Anarki-LNX/nuorb"
# Release, aus dem compose.yaml und Co. kommen. Der Release-Workflow trägt hier das Tag ein (z. B. v0.7.0).
# Leer = neuestes Release. Alle nachgeladenen Dateien werden gegen SHA256SUMS dieses Releases geprüft.
NUORB_RELEASE=""
RELEASE="$NUORB_RELEASE"
DL="${NUORB_DL_BASE:-https://github.com/${REPO}/releases}"

# systemd-Dienste (z. B. die Update-Hilfe als root) haben kein HOME: aus passwd nehmen, sonst bricht set -u ab
[ -n "${HOME:-}" ] || HOME="$(getent passwd "$(id -u)" 2>/dev/null | cut -d: -f6)"
[ -n "${HOME:-}" ] || HOME=/root
export HOME
DIR="${HOME}/nuorb"
NAME="nuorb"                 # compose project / container name
UI_PORT=8443
ADMIN_PORT=8444
PORTS_SET=0
YES=0
LANG_SEL=""
FIREWALL=1
UNINSTALL=0
ROLLBACK=0
PANEL_UPDATE=1               # Hilfe für „Jetzt aktualisieren“ im Admin-Panel einrichten (Rückfrage, Standard ja)
SOURCE=""                    # local docker/ folder instead of download (development, offline)
IMAGE=""                     # use this image instead of ghcr.io/anarki-lnx/nuorb (development)
IP=""
BIND=""                      # NUORB_BIND: Adresse, an die die Ports gebunden werden (leer = alle)
OLLAMA=""                    # URL des lokalen Gehirns (Ollama oder OpenAI-kompatibel), oder "none"
LLM_KEY=""

# ------------------------------------------------------------------ output
if [ -t 1 ]; then B=$'\e[1m'; G=$'\e[32m'; Y=$'\e[33m'; R=$'\e[31m'; C=$'\e[36m'; N=$'\e[0m'; else B=""; G=""; Y=""; R=""; C=""; N=""; fi
UL="en"
case "${LANG:-}${LC_ALL:-}" in de*|*de_*) UL="de" ;; esac
t() { if [ "$UL" = de ]; then printf '%s' "$2"; else printf '%s' "$1"; fi; }
step() { printf '\n%s==> %s%s\n' "$B$C" "$1" "$N"; }
ok()   { printf '  %s✓%s %s\n' "$G" "$N" "$1"; }
warn() { printf '  %s!%s %s\n' "$Y" "$N" "$1"; }
fail() { printf '\n  %s✗ %s%s\n' "$R" "$1" "$N" >&2; [ $# -gt 1 ] && printf '%s\n' "${@:2}" | sed 's/^/    /' >&2; exit 1; }
cmdline() { printf '      %s%s%s\n' "$B" "$1" "$N"; }

TTY=""
if [ -r /dev/tty ] && [ -w /dev/tty ] && { : < /dev/tty; } 2>/dev/null; then TTY=/dev/tty; fi
# ask "question" "default" -> echo answer (Enter = default; without a terminal or with --yes: default)
ask() {
  local a=""
  if [ "$YES" = 1 ] || [ -z "$TTY" ]; then printf '%s\n' "$2"; return; fi
  printf '  %s?%s %s [%s]: ' "$C" "$N" "$1" "$2" > "$TTY"
  IFS= read -r a < "$TTY" || true
  printf '%s\n' "${a:-$2}"
}
# confirm "question" [default y|n] -> 0 = yes. With --yes: the default (sudo questions default to no).
confirm() {
  local d="${2:-y}" a
  if [ "$YES" = 1 ] || [ -z "$TTY" ]; then [ "$d" = y ]; return; fi
  printf '  %s?%s %s [%s]: ' "$C" "$N" "$1" "$([ "$d" = y ] && echo Y/n || echo y/N)" > "$TTY"
  IFS= read -r a < "$TTY" || true
  a="${a:-$d}"; case "$a" in y|Y|j|J|yes|ja) return 0 ;; *) return 1 ;; esac
}

usage() {
  cat <<EOF
NuOrb server installer (install, update, repair)

  --dir DIR         installation folder (default: ~/nuorb)
  --ports UI,ADMIN  ports for the app/UI and the admin panel (default: 8443,8444)
  --lang de|en      language of the assistant and the admin panel
  --ip IP           address of this server in your home network (default: detected)
  --llm URL|none    local brain: Ollama or OpenAI-compatible server (llama.cpp, vLLM, LM Studio)
                    (default: detected on this machine, otherwise ask); --ollama is the same
  --llm-key KEY     API key of that server, if it requires one
  --yes             no questions, use defaults (never runs sudo)
  --no-firewall     do not check or change the firewall
  --bind ADDRESS    publish the ports only on this address (default: all, needed for VPN access)
  --uninstall       remove NuOrb (asks; data only with an extra confirmation)
  --rollback        restore the backup made before the last update (settings, compose files, data)
  --no-panel-update do not set up the helper for "Update now" in the admin panel
  --name NAME       other project/container name, for a second instance (default: nuorb)
  --release TAG     install this release, e.g. v0.7.0 (default: the newest release)
  --help
EOF
}

ORIG_ARGS=("$@")
while [ $# -gt 0 ]; do
  case "$1" in
    --dir) DIR="$2"; shift ;;
    --ports) UI_PORT="${2%%,*}"; ADMIN_PORT="${2##*,}"; PORTS_SET=1; shift ;;
    --lang) LANG_SEL="$2"; UL="$2"; shift ;;
    --ip) IP="$2"; shift ;;
    --ollama|--llm) OLLAMA="$2"; shift ;;
    --llm-key) LLM_KEY="$2"; shift ;;
    --yes|-y) YES=1 ;;
    --no-firewall) FIREWALL=0 ;;
    --bind) BIND="$2"; shift ;;
    --uninstall) UNINSTALL=1 ;;
    --rollback) ROLLBACK=1 ;;
    --no-panel-update) PANEL_UPDATE=0 ;;
    --name) NAME="$2"; shift ;;
    --source) SOURCE="$2"; shift ;;
    --release) RELEASE="$2"; shift ;;
    --image) IMAGE="$2"; shift ;;
    -h|--help) usage; exit 0 ;;
    *) fail "$(t "Unknown option: $1" "Unbekannte Option: $1")" "$(usage)" ;;
  esac
  shift
done
case "$UI_PORT$ADMIN_PORT" in *[!0-9]*|"") fail "--ports UI,ADMIN" ;; esac
case "$NAME" in *[!a-z0-9_-]*|"") fail "--name: a-z 0-9 _ -" ;; esac
[ -n "$LANG_SEL" ] && case "$LANG_SEL" in de|en) ;; *) fail "--lang de|en" ;; esac
DIR="${DIR/#\~/$HOME}"
VOL_PREFIX="$NAME"   # Volumes <name>_data, <name>_models

# ------------------------------------------------------------------ system detection
OS_ID="" OS_LIKE="" OS_NAME=""
OSR="${NUORB_OS_RELEASE:-/etc/os-release}"
if [ -r "$OSR" ]; then   # in einer Subshell lesen: os-release setzt u. a. NAME
  # shellcheck disable=SC1090,SC1091
  OS_ID=$(. "$OSR"; printf '%s' "${ID:-}")
  # shellcheck disable=SC1090
  OS_LIKE=$(. "$OSR"; printf '%s' "${ID_LIKE:-}")
  # shellcheck disable=SC1090
  OS_NAME=$(. "$OSR"; printf '%s' "${PRETTY_NAME:-${ID:-}}")
fi
FAMILY=other
case " $OS_ID $OS_LIKE " in
  *" debian "*|*" ubuntu "*) FAMILY=debian ;;
  *" fedora "*|*" rhel "*|*" centos "*) FAMILY=fedora ;;
  *" arch "*) FAMILY=arch ;;
  *" suse "*|*" opensuse "*|*opensuse*) FAMILY=suse ;;
  *" alpine "*) FAMILY=alpine ;;
esac
IN_LXC=0
if [ "$(systemd-detect-virt -c 2>/dev/null || true)" = lxc ] || grep -qa 'container=lxc' /proc/1/environ 2>/dev/null; then IN_LXC=1; fi

pkg_hint() {   # pkg_hint <what>  -> install command for this distribution
  case "$1:$FAMILY" in
    curl:debian) echo "sudo apt update && sudo apt install -y curl" ;;
    curl:fedora) echo "sudo dnf install -y curl" ;;
    curl:arch) echo "sudo pacman -S --needed curl" ;;
    curl:suse) echo "sudo zypper install -y curl" ;;
    curl:alpine) echo "sudo apk add curl" ;;
    docker:debian|docker:fedora) echo "curl -fsSL https://get.docker.com | sudo sh && sudo systemctl enable --now docker" ;;
    docker:arch) echo "sudo pacman -S --needed docker docker-compose && sudo systemctl enable --now docker" ;;
    docker:suse) echo "sudo zypper install -y docker docker-compose && sudo systemctl enable --now docker" ;;
    docker:alpine) echo "sudo apk add docker docker-cli-compose && sudo rc-update add docker && sudo service docker start" ;;
    compose:debian) echo "sudo apt install -y docker-compose-plugin   (or: docker-compose-v2)" ;;
    compose:fedora) echo "sudo dnf install -y docker-compose-plugin" ;;
    compose:arch) echo "sudo pacman -S --needed docker-compose" ;;
    compose:suse) echo "sudo zypper install -y docker-compose" ;;
    compose:alpine) echo "sudo apk add docker-cli-compose" ;;
    docker:*) echo "https://docs.docker.com/engine/install/" ;;
    compose:*) echo "https://docs.docker.com/compose/install/linux/" ;;
    *) echo "($1)" ;;
  esac
}

# ------------------------------------------------------------------ Docker
DOCKER=(docker)
dc() { (cd "$DIR" && "${DOCKER[@]}" compose "$@"); }

check_docker() {
  step "$(t "Checking requirements" "Voraussetzungen prüfen")"
  [ -n "$OS_NAME" ] && ok "$OS_NAME$([ "$IN_LXC" = 1 ] && echo " (LXC)")"
  command -v curl >/dev/null || fail "$(t "curl is missing." "curl fehlt.")" "$(pkg_hint curl)"
  if ! command -v docker >/dev/null; then
    local extra=""
    [ "$IN_LXC" = 1 ] && extra="$(t "Proxmox LXC: on the Proxmox host first run" "Proxmox-LXC: auf dem Proxmox-Host vorher") pct set <ID> -features nesting=1,keyctl=1"
    fail "$(t "Docker is not installed. Install it with:" "Docker ist nicht installiert. Installieren mit:")" "$(pkg_hint docker)" \
         "$(t "Then run this installer again." "Danach dieses Installationsskript erneut starten.")" $extra
  fi
  local err
  if ! err=$(docker info --format '{{.ServerVersion}}' 2>&1); then
    if printf '%s' "$err" | grep -qi 'permission denied'; then
      warn "$(t "Your user may not use Docker yet." "Dein Benutzer darf Docker noch nicht benutzen.")"
      cmdline "sudo usermod -aG docker $USER   $(t "# then log out and in again" "# danach ab- und wieder anmelden")"
      if confirm "$(t "Continue now with sudo docker instead?" "Jetzt stattdessen mit sudo docker weitermachen?")" n; then DOCKER=(sudo docker); sudo docker info >/dev/null || fail "sudo docker"
      else exit 1; fi
    else
      fail "$(t "Docker is installed but not running." "Docker ist installiert, läuft aber nicht.")" "sudo systemctl enable --now docker" \
           "$( [ "$IN_LXC" = 1 ] && echo "Proxmox-LXC: pct set <ID> -features nesting=1,keyctl=1" )"
    fi
  fi
  ok "Docker $("${DOCKER[@]}" info --format '{{.ServerVersion}}')"
  "${DOCKER[@]}" compose version >/dev/null 2>&1 || fail "$(t "Docker Compose v2 is missing:" "Docker Compose v2 fehlt:")" "$(pkg_hint compose)"
  ok "Docker Compose $("${DOCKER[@]}" compose version --short 2>/dev/null)"
  check_daemon_json
}

check_daemon_json() {
  local f=/etc/docker/daemon.json
  [ -r "$f" ] || return 0
  if grep -Eq '"iptables"[[:space:]]*:[[:space:]]*false|"bridge"[[:space:]]*:[[:space:]]*"none"' "$f"; then
    warn "$(t "$f switches off Docker networking (\"iptables\": false or \"bridge\": \"none\"). Containers then have no network at all." \
              "$f schaltet das Docker-Netz ab (\"iptables\": false oder \"bridge\": \"none\"). Container haben dann gar kein Netz.")"
    warn "$(t "Fix: remove both keys and restart Docker (all running containers restart; Docker then manages its firewall rules)." \
              "Lösung: beide Schlüssel entfernen und Docker neu starten (laufende Container starten neu; Docker verwaltet dann seine Firewall-Regeln).")"
    if command -v python3 >/dev/null && confirm "$(t "Fix it now with sudo (backup: $f.nuorb-backup)?" "Jetzt mit sudo beheben (Sicherung: $f.nuorb-backup)?")" n; then
      sudo cp -a "$f" "$f.nuorb-backup"
      sudo python3 -c 'import json,sys; p=sys.argv[1]; d=json.load(open(p))
if d.get("iptables") is False: d.pop("iptables")
if d.get("bridge") == "none": d.pop("bridge")
open(p,"w").write(json.dumps(d, indent=2)+"\n")' "$f"
      sudo systemctl restart docker && ok "$(t "Docker restarted with networking." "Docker mit Netz neu gestartet.")"
    else
      cmdline "sudo nano $f   $(t "# remove \"iptables\": false and \"bridge\": \"none\"" "# \"iptables\": false und \"bridge\": \"none\" entfernen")"
      cmdline "sudo systemctl restart docker"
      fail "$(t "Please fix this first, then run the installer again." "Bitte zuerst beheben, dann das Installationsskript erneut starten.")"
    fi
  fi
}

# ------------------------------------------------------------------ uninstall
uninstall() {
  step "$(t "Uninstall NuOrb" "NuOrb entfernen")"
  [ -f "$DIR/compose.yaml" ] || fail "$(t "No installation in $DIR (use --dir)." "Keine Installation in $DIR (--dir angeben).")"
  confirm "$(t "Stop and remove the NuOrb container in $DIR?" "NuOrb-Container in $DIR stoppen und entfernen?")" n || exit 0
  dc down && ok "$(t "Container removed." "Container entfernt.")"
  local scope="--user"; [ "$(id -u)" = 0 ] && scope=""
  # shellcheck disable=SC2086
  if systemctl $scope disable --now "$NAME-update.path" >/dev/null 2>&1; then
    rm -f "${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user/$NAME-update."{path,service} "/etc/systemd/system/$NAME-update."{path,service} 2>/dev/null
    ok "$(t "Update helper removed." "Update-Hilfe entfernt.")"
  fi
  if [ -n "$TTY" ] && [ "$YES" = 0 ]; then
    local a
    printf '  %s!%s %s ' "$Y" "$N" "$(t "Also delete ALL data (password, keys, memory, paired phones)? Type DELETE to confirm, Enter keeps the data:" \
                                         "Auch ALLE Daten löschen (Passwort, Schlüssel, Gedächtnis, gekoppelte Smartphones)? Zum Bestätigen LÖSCHEN eintippen, Enter behält sie:")" > "$TTY"
    IFS= read -r a < "$TTY" || true
    if [ "$a" = DELETE ] || [ "$a" = "LÖSCHEN" ]; then
      "${DOCKER[@]}" volume rm "${VOL_PREFIX}_data" "${VOL_PREFIX}_models" 2>/dev/null || true
      "${DOCKER[@]}" volume rm "${VOL_PREFIX}_ollama" 2>/dev/null || true
      ok "$(t "Data deleted." "Daten gelöscht.")"
    else ok "$(t "Data kept (volumes ${VOL_PREFIX}_data, ${VOL_PREFIX}_models)." "Daten behalten (Volumes ${VOL_PREFIX}_data, ${VOL_PREFIX}_models).")"; fi
  fi
  if confirm "$(t "Remove the folder $DIR?" "Ordner $DIR löschen?")" n; then rm -rf -- "$DIR"; ok "$DIR"; fi
  exit 0
}

# ------------------------------------------------------------------ release files (checked against SHA256SUMS)
resolve_release() {
  [ -n "$RELEASE" ] && return 0
  local u
  u=$(curl -fsSLI -o /dev/null -w '%{url_effective}' "$DL/latest" 2>/dev/null || true)
  RELEASE="${u##*/}"
  case "$RELEASE" in
    v[0-9]*) ;;
    *) fail "$(t "Could not find the newest NuOrb release ($DL/latest). Internet? Or choose one: --release v0.7.0" \
                 "Das neueste NuOrb-Release wurde nicht gefunden ($DL/latest). Internet? Oder eines wählen: --release v0.7.0")" ;;
  esac
}
# Vertrauenskette: Ab v0.7.2 ist SHA256SUMS jedes Releases vom Release-Workflow attestiert (GitHub Artifact
# Attestations). Ist die GitHub-CLI angemeldet, prüft das Skript die Attestierung. NUORB_REQUIRE_ATTESTATION=1
# macht die Prüfung zur Pflicht. Ohne gh bleibt es bei SHA256SUMS (wie bis v0.7.1).
verify_sums() {   # verify_sums FILE
  local f="$1"
  if [ "$(printf '%s\n' v0.7.2 "$RELEASE" | sort -V | head -1)" != v0.7.2 ]; then return 0; fi   # vor v0.7.2: keine Attestierung
  if command -v gh >/dev/null 2>&1 && gh auth status >/dev/null 2>&1; then
    if gh attestation verify "$f" --repo "$REPO" >/dev/null 2>&1; then
      ok "$(t "SHA256SUMS of $RELEASE is attested by the NuOrb release workflow" "SHA256SUMS von $RELEASE ist vom NuOrb-Release-Workflow attestiert")"
      return 0
    fi
    fail "$(t "SHA256SUMS of $RELEASE has no valid attestation from $REPO. Nothing was changed, please report this." \
              "SHA256SUMS von $RELEASE hat keine gültige Attestierung von $REPO. Es wurde nichts geändert, bitte melden.")"
  fi
  if [ "${NUORB_REQUIRE_ATTESTATION:-}" = 1 ]; then
    fail "$(t "NUORB_REQUIRE_ATTESTATION=1 needs the GitHub CLI, logged in (gh auth login)." \
              "NUORB_REQUIRE_ATTESTATION=1 braucht die GitHub-CLI, angemeldet (gh auth login).")"
  fi
  return 0
}
SUMS=""
release_file() {   # release_file NAME DEST: aus dem Release laden und gegen SHA256SUMS prüfen
  local name="$1" dest="$2" want got
  if [ -z "$SUMS" ]; then
    SUMS=$(curl -fsSL --retry 3 "$DL/download/$RELEASE/SHA256SUMS") \
      || fail "$(t "Download failed: $DL/download/$RELEASE/SHA256SUMS" "Download fehlgeschlagen: $DL/download/$RELEASE/SHA256SUMS")"
    local sf; sf=$(mktemp "${TMPDIR:-/tmp}/nuorb-sums.XXXXXX")
    printf '%s\n' "$SUMS" > "$sf"
    verify_sums "$sf" || { rm -f "$sf"; exit 1; }
    rm -f "$sf"
  fi
  want=$(printf '%s\n' "$SUMS" | awk -v n="$name" '$2 == n || $2 == "*" n {print $1; exit}')
  [ -n "$want" ] || fail "$(t "$name is not listed in SHA256SUMS of $RELEASE." "$name steht nicht in SHA256SUMS von $RELEASE.")"
  curl -fsSL --retry 3 "$DL/download/$RELEASE/$name" -o "$dest.tmp" \
    || fail "$(t "Download failed: $DL/download/$RELEASE/$name" "Download fehlgeschlagen: $DL/download/$RELEASE/$name")"
  got=$(sha256sum "$dest.tmp" | cut -d' ' -f1)
  if [ "$got" != "$want" ]; then
    rm -f "$dest.tmp"
    fail "$(t "$name does not match SHA256SUMS of $RELEASE. Nothing was changed, please report this." \
              "$name passt nicht zu SHA256SUMS von $RELEASE. Es wurde nichts geändert, bitte melden.")"
  fi
  mv "$dest.tmp" "$dest"
}

# ------------------------------------------------------------------ bootstrap (old one-liner from the main branch)
# Die Datei auf dem Branch main hat kein Release-Tag eingetragen. Aufgerufen über den alten Einzeiler (Rohdatei vom
# Branch main) lädt sie die install.sh des neuesten (oder mit --release gewählten) Releases, prüft sie gegen
# dessen SHA256SUMS und führt sie mit denselben Argumenten aus. So liefern alter und neuer Einzeiler dasselbe Ergebnis.
bootstrap() {
  [ -z "$NUORB_RELEASE" ] || return 0                      # Release-Fassung: nichts zu tun
  [ -z "$SOURCE" ] || return 0                             # Entwicklung mit lokalem docker/-Ordner
  [ "${NUORB_NO_BOOTSTRAP:-}" = 1 ] && return 0
  [ -f "$(dirname -- "$0")/docker/compose.yaml" ] && return 0   # aus einem Checkout des Repos gestartet
  resolve_release
  local tmp
  tmp=$(mktemp -d "${TMPDIR:-/tmp}/nuorb-install.XXXXXX")
  release_file install.sh "$tmp/install.sh"
  ok "$(t "install.sh of release $RELEASE, checksum ok" "install.sh aus Release $RELEASE, Prüfsumme ok")"
  exec bash "$tmp/install.sh" "${ORIG_ARGS[@]}"
}

# ------------------------------------------------------------------ installation from before v0.7.0
# Bis v0.6.x hießen die Einstellungen anders (nicht NUORB_*), ebenso Volumes und Pfade. Ein normales Update würde
# dann mit leeren Volumes neu anfangen. Darum hier anhalten und auf das Umzugsskript des Releases v0.7.0 verweisen.
old_install_check() {
  local f="$DIR/.env"
  [ -f "$f" ] || return 0
  grep -q '^NUORB_' "$f" && return 0
  grep -qE '^[A-Z]+_(HOSTS|LANG)=' "$f" || return 0
  local mig="https://github.com/${REPO}/releases/download/v0.7.0/nuorb-umzug-0.7.0.sh"
  fail "$(t "This is a NuOrb installation from before v0.7.0. Names of settings, volumes and paths have changed. Nothing was changed." \
            "Das ist eine NuOrb-Installation von vor v0.7.0. Namen von Einstellungen, Volumes und Pfaden haben sich geändert. Es wurde nichts geändert.")" \
       "$(t "Move it over once with the migration script (keeps password, memory and paired apps):" \
            "Einmal mit dem Umzugsskript umziehen (Passwort, Gedächtnis und gekoppelte Apps bleiben):")" \
       "curl -fsSLO $mig && bash nuorb-umzug-0.7.0.sh --dir $DIR"
}

# ------------------------------------------------------------------ backup before an update, rollback
BACKUPS_KEEP=5
ulog() { mkdir -p "$DIR" && printf '%s %s\n' "$(date '+%F %T')" "$1" >> "$DIR/update.log" 2>/dev/null || true; }

backup_before_update() {   # Einstellungen, Compose-Dateien und das Daten-Volume sichern, bevor etwas geändert wird
  [ -f "$DIR/compose.yaml" ] && [ -f "$DIR/.env" ] || return 0      # Erstinstallation: nichts zu sichern
  [ "${NUORB_NO_BACKUP:-}" = 1 ] && return 0
  step "$(t "Backup before the update" "Sicherung vor dem Update")"
  local old b img
  old=$(get_env NUORB_VERSION); old="${old:-unknown}"
  b="$DIR/backups/$(date +%Y%m%d-%H%M%S)-$old"
  mkdir -p "$b" && chmod 700 "$DIR/backups" "$b"
  cp -p "$DIR/.env" "$DIR/compose.yaml" "$b/"
  [ -f "$DIR/compose.override.yaml" ] && cp -p "$DIR/compose.override.yaml" "$b/"
  img=$(dc config --images 2>/dev/null | head -1 || true)
  if [ -n "$img" ] && "${DOCKER[@]}" image inspect "$img" >/dev/null 2>&1 \
     && "${DOCKER[@]}" volume inspect "${VOL_PREFIX}_data" >/dev/null 2>&1; then
    local was_running; was_running=$(dc ps -q nuorb 2>/dev/null | head -1 || true)
    [ -n "$was_running" ] && dc stop nuorb >/dev/null 2>&1
    # mit dem vorhandenen NuOrb-Image (kein zusätzlicher Download), danach gehört die Datei wieder dem Nutzer.
    # Ohne cache/ und installs/: Zwischenspeicher und Laufzeiten von Hermes, die Hermes selbst wieder anlegt (sonst GB je Sicherung)
    if "${DOCKER[@]}" run --rm --network none --user 0 --entrypoint sh -v "${VOL_PREFIX}_data:/d:ro" -v "$b:/b" "$img" \
         -c "tar czf /b/data.tar.gz --exclude=./cache --exclude=./installs -C /d . && chown $(id -u):$(id -g) /b/data.tar.gz && chmod 600 /b/data.tar.gz" >/dev/null 2>&1; then
      ok "$(t "Data volume saved" "Daten-Volume gesichert") ($(du -h "$b/data.tar.gz" | cut -f1))"
    else
      rm -f "$b/data.tar.gz"
      warn "$(t "The data volume could not be saved, only settings and compose files." "Das Daten-Volume ließ sich nicht sichern, nur Einstellungen und Compose-Dateien.")"
    fi
    [ -n "$was_running" ] && dc start nuorb >/dev/null 2>&1
  fi
  ulog "backup $b (version $old)"
  ok "$(t "Backup:" "Sicherung:") $b"
  local n; n=$(find "$DIR/backups" -mindepth 1 -maxdepth 1 -type d | wc -l)
  if [ "$n" -gt "$BACKUPS_KEEP" ]; then
    find "$DIR/backups" -mindepth 1 -maxdepth 1 -type d | sort | head -n $((n - BACKUPS_KEEP)) | while IFS= read -r d; do rm -rf -- "$d"; done
  fi
}

rollback() {   # die Sicherung vor dem letzten Update wiederherstellen
  step "$(t "Restore the backup before the last update" "Sicherung vor dem letzten Update wiederherstellen")"
  local b img
  b=$(find "$DIR/backups" -mindepth 1 -maxdepth 1 -type d 2>/dev/null | sort | tail -1)
  [ -n "$b" ] || fail "$(t "No backup in $DIR/backups." "Keine Sicherung in $DIR/backups.")"
  printf '  %s\n' "$b"
  if [ "$YES" != 1 ]; then
    confirm "$(t "Replace the current settings and data with this backup?" "Aktuelle Einstellungen und Daten durch diese Sicherung ersetzen?")" n || exit 0
  fi
  cp -p "$b/.env" "$b/compose.yaml" "$DIR/"
  if [ -f "$b/compose.override.yaml" ]; then cp -p "$b/compose.override.yaml" "$DIR/"; else rm -f "$DIR/compose.override.yaml"; fi
  if [ -f "$b/data.tar.gz" ]; then
    dc stop nuorb >/dev/null 2>&1 || true
    img=$(dc config --images 2>/dev/null | head -1 || true)
    "${DOCKER[@]}" image inspect "$img" >/dev/null 2>&1 || dc pull --quiet nuorb \
      || fail "$(t "The image of the old version is not available." "Das Image der alten Version ist nicht verfügbar.")"
    "${DOCKER[@]}" run --rm --network none --user 0 --entrypoint sh -v "${VOL_PREFIX}_data:/d" -v "$b:/b:ro" "$img" \
      -c 'find /d -mindepth 1 -maxdepth 1 ! -name cache ! -name installs -exec rm -rf {} + && tar xzf /b/data.tar.gz -C /d' \
      || fail "$(t "Restoring the data failed. The backup is still in $b." "Wiederherstellen der Daten fehlgeschlagen. Die Sicherung liegt weiter in $b.")"
    ok "$(t "Data restored" "Daten wiederhergestellt")"
  fi
  dc up -d --remove-orphans 2>&1 | sed 's/^/    /' || true
  ulog "rollback to $b"
  ok "$(t "Back on version" "Zurück auf Version") $(get_env NUORB_VERSION)"
  exit 0
}

# ------------------------------------------------------------------ update helper (admin panel, v0.7.3)
# Das Admin-Panel schreibt nur eine Anforderung nach control/request/. Eine systemd-Path-Unit startet dann
# nuorb-update-run (aus dem Release, gegen SHA256SUMS geprüft), das install.sh des neueren Releases ausführt.
install_kind() { if [ "$IN_LXC" = 1 ] && [ -x /usr/local/bin/update ]; then echo proxmox; else echo docker; fi; }

setup_update_helper() {
  [ "$PANEL_UPDATE" = 1 ] || { rm -f "$DIR/control/status/helper.json" 2>/dev/null; return 0; }
  command -v systemctl >/dev/null 2>&1 || { warn "$(t "No systemd: updates from the admin panel are not available, it shows the command instead." \
                                                         "Kein systemd: Updates aus dem Admin-Panel gehen hier nicht, es zeigt stattdessen den Befehl.")"; return 0; }
  if [ "${DOCKER[0]}" = sudo ]; then
    warn "$(t "Docker needs sudo here: updates from the admin panel are not available, it shows the command instead." \
              "Docker braucht hier sudo: Updates aus dem Admin-Panel gehen nicht, es zeigt stattdessen den Befehl.")"
    return 0
  fi
  [ "$YES" = 1 ] || confirm "$(t "Allow updates from the admin panel (button Update now)?" "Updates aus dem Admin-Panel erlauben (Knopf Jetzt aktualisieren)?")" y || return 0
  local c="$DIR/control" bin unitdir scope="--user" kind target=default.target
  kind=$(install_kind)
  mkdir -p "$c/request" "$c/status" "$DIR/bin"
  chmod 755 "$c" "$c/status"
  bin="$DIR/bin/nuorb-update-run"
  if [ -n "$SOURCE" ]; then cp "$SOURCE/nuorb-update-run" "$bin"; else release_file nuorb-update-run "$bin"; fi
  chmod 755 "$bin"
  if [ "$(id -u)" = 0 ]; then unitdir=/etc/systemd/system; scope=""; target=multi-user.target
  else unitdir="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"; fi
  mkdir -p "$unitdir"
  printf '%s\n' "# NuOrb: startet $NAME-update.service, wenn das Admin-Panel ein Update anfordert (written by install.sh)" \
    "[Unit]" "Description=NuOrb update request ($NAME)" "[Path]" "PathChanged=$c/request/request.json" \
    "[Install]" "WantedBy=$target" > "$unitdir/$NAME-update.path"
  printf '%s\n' "# NuOrb: führt ein angefordertes Update aus (written by install.sh)" \
    "[Unit]" "Description=NuOrb update helper ($NAME)" "[Service]" "Type=oneshot" \
    "Environment=\"HOME=$HOME\"" "ExecStart=\"$bin\" --dir \"$DIR\" --name $NAME" "Nice=10" > "$unitdir/$NAME-update.service"
  # shellcheck disable=SC2086
  if systemctl $scope daemon-reload 2>/dev/null && systemctl $scope enable --now "$NAME-update.path" >/dev/null 2>&1; then
    printf '{"variant":"%s","version":1,"auto_rollback":%s}\n' "$kind" \
      "$([ "${NUORB_AUTO_ROLLBACK:-1}" = 1 ] && echo true || echo false)" > "$c/status/helper.json"
    set_env NUORB_INSTALL_KIND "$kind"
    ok "$(t "Updates from the admin panel: on" "Updates aus dem Admin-Panel: an") ($NAME-update.path)"
    if [ -n "$scope" ] && ! loginctl show-user "$(id -un)" -p Linger 2>/dev/null | grep -q yes; then
      loginctl enable-linger "$(id -un)" 2>/dev/null \
        || warn "$(t "Without lingering the helper only runs while you are logged in. Fix:" "Ohne Lingering läuft die Hilfe nur, solange du angemeldet bist. Abhilfe:") sudo loginctl enable-linger $(id -un)"
    fi
  else
    warn "$(t "The update helper could not be started (systemd). The admin panel shows the command instead." \
              "Die Update-Hilfe ließ sich nicht starten (systemd). Das Admin-Panel zeigt stattdessen den Befehl.")"
    rm -f "$c/status/helper.json"
  fi
}

# ------------------------------------------------------------------ files
fetch_files() {
  step "$(t "Preparing $DIR" "$DIR vorbereiten")"
  mkdir -p "$DIR"
  local f
  if [ -n "$SOURCE" ]; then
    for f in compose.yaml .env.example README.md; do cp "$SOURCE/$f" "$DIR/$f"; done
    ok "compose.yaml, .env.example, README.md ($SOURCE)"
  else
    resolve_release
    release_file compose.yaml "$DIR/compose.yaml"
    release_file env.example "$DIR/.env.example"
    release_file README.md "$DIR/README.md"
    ok "compose.yaml, .env.example, README.md ($RELEASE, $(t "checksums ok" "Prüfsummen ok"))"
  fi
  # zweite Instanz bzw. Entwicklungs-Image: eigene Namen über compose.override.yaml (wird von Compose automatisch gelesen)
  if [ "$NAME" != nuorb ] || [ -n "$IMAGE" ] || [ "$VOL_PREFIX" != nuorb ]; then
    {
      echo "# Written by install.sh ($(date +%F)). Do not edit, run the installer again instead."
      [ "$NAME" != nuorb ] && echo "name: $NAME"
      echo "services:"
      echo "  nuorb:"
      [ "$NAME" != nuorb ] && echo "    container_name: $NAME"
      if [ -n "$IMAGE" ]; then echo "    image: $IMAGE"; echo "    pull_policy: never"; fi
      if [ "$VOL_PREFIX" != nuorb ]; then
        echo "volumes:"
        for v in data models ollama; do printf '  %s:\n    name: %s_%s\n' "$v" "$VOL_PREFIX" "$v"; done
      fi
    } > "$DIR/compose.override.yaml"
    ok "compose.override.yaml ($NAME)"
  else rm -f "$DIR/compose.override.yaml"; fi
}

# ------------------------------------------------------------------ settings (.env)
detect_ip() {
  local ip
  ip=$(ip -4 route get 1.1.1.1 2>/dev/null | sed -n 's/.* src \([0-9.]*\).*/\1/p' | head -1 || true)
  [ -n "$ip" ] || ip=$(hostname -I 2>/dev/null | awk '{print $1}' || true)
  printf '%s' "$ip"
}
set_env() {   # set_env KEY VALUE  (in $DIR/.env)
  local f="$DIR/.env" k="$1" v="$2"
  if grep -q "^$k=" "$f"; then
    local tmp; tmp=$(mktemp "$DIR/.env.XXXX")
    awk -v k="$k" -v v="$v" 'BEGIN{FS=OFS="="} $1==k {print k "=" v; next} {print}' "$f" > "$tmp" && cat "$tmp" > "$f" && rm -f "$tmp"
  else printf '%s=%s\n' "$k" "$v" >> "$f"; fi
}
get_env() { sed -n "s/^$1=//p" "$DIR/.env" 2>/dev/null | tail -1; }

# ------------------------------------------------------------------ lokales Gehirn: Ollama oder OpenAI-kompatibler Server
bind_of() {   # bind_of PORT -> "all" | "loopback"
  if command -v ss >/dev/null && ss -ltnH 2>/dev/null | awk '{print $4}' | grep -Eq "^(0\.0\.0\.0|\*|\[::\]):$1\$"; then echo all; else echo loopback; fi
}
json_ids() {  # stdin: JSON von /v1/models oder /api/tags -> eine ID pro Zeile
  if command -v python3 >/dev/null; then
    python3 -c 'import json,sys
try: d=json.load(sys.stdin)
except Exception: sys.exit(0)
for m in d.get("data") or d.get("models") or []:
    i = m.get("id") or m.get("name")
    if i: print(i)' 2>/dev/null || true
  else grep -o '"\(id\|name\)":"[^"]*"' | cut -d'"' -f4 || true; fi
}
llm_probe() {  # llm_probe BASE [KEY] -> "TYP|SERVER|HTTP"  (TYP ollama|openai|"", HTTP von /v1/models)
  local b="$1" k="${2:-}" code body auth=()
  [ -n "$k" ] && auth=(-H "Authorization: Bearer $k")
  # Merkmale immer am JSON prüfen: manche Web-Apps beantworten jeden Pfad mit HTML und Status 200
  if curl -fsS -m 3 "$b/api/version" 2>/dev/null | grep -q '"version"' && curl -fsS -m 3 "$b/api/tags" 2>/dev/null | grep -q '"models"'; then
    echo "ollama|Ollama|200"; return
  fi
  body=$(curl -s -m 4 -w '\n%{http_code}' "${auth[@]}" "$b/v1/models" 2>/dev/null || true)
  code=${body##*$'\n'}; body=${body%$'\n'*}
  case "$code" in
    401|403) echo "openai|OpenAI-kompatibel|$code"; return ;;
    200) printf '%s' "$body" | grep -q '"data"' || { echo "||nojson"; return; } ;;
    *) echo "||${code:-000}"; return ;;
  esac
  if printf '%s' "$body" | grep -q '"owned_by":"llamacpp"' || curl -fsS -m 3 "${auth[@]}" "$b/props" 2>/dev/null | grep -q default_generation_settings; then echo "openai|llama.cpp|200"
  elif printf '%s' "$body" | grep -q '"owned_by":"vllm"' || curl -fsS -m 3 "${auth[@]}" "$b/version" 2>/dev/null | grep -q '"version"'; then echo "openai|vLLM|200"
  elif curl -fsS -m 3 "${auth[@]}" "$b/api/v0/models" 2>/dev/null | grep -q '"data"'; then echo "openai|LM Studio|200"
  elif curl -fsS -m 3 -o /dev/null "$b/readyz" 2>/dev/null; then echo "openai|LocalAI|200"
  else echo "openai|OpenAI-kompatibel|200"; fi
}
local_llms() {  # Server auf diesem Rechner: "PORT|TYP|SERVER|BIND" je Zeile
  local p r
  for p in 11434 8080 8000 1234; do
    r=$(llm_probe "http://127.0.0.1:$p")
    case "$r" in ollama*|openai*) printf '%s|%s|%s|%s\n' "$p" "${r%%|*}" "$(printf '%s' "$r" | cut -d'|' -f2)" "$(bind_of "$p")" ;; esac
  done
}
listen_hint() {  # listen_hint SERVER -> wie man den Server im Netz lauschen lässt
  # shellcheck disable=SC1111  # typografische Anführungszeichen im Text gewollt
  case "$1" in
    Ollama) cmdline "sudo systemctl edit ollama   $(t "# add:" "# eintragen:") [Service]  Environment=\"OLLAMA_HOST=0.0.0.0\"  Environment=\"OLLAMA_CONTEXT_LENGTH=65536\""
            cmdline "sudo systemctl restart ollama" ;;
    llama.cpp) cmdline "llama-server … --host 0.0.0.0 -c 65536 --jinja" ;;
    vLLM) cmdline "vllm serve … --host 0.0.0.0 --max-model-len 65536 --enable-auto-tool-choice --tool-call-parser hermes" ;;
    "LM Studio") cmdline "$(t "LM Studio: Developer → Server → “Serve on Local Network”; load the model with Context Length ≥ 65536" \
                             "LM Studio: Entwickler → Server → „Im lokalen Netzwerk bereitstellen“; Modell mit Context Length ≥ 65536 laden")" ;;
    *) cmdline "--host 0.0.0.0" ;;
  esac
}

configure() {
  step "$(t "Settings" "Einstellungen")"
  local new=0
  if [ ! -f "$DIR/.env" ]; then cp "$DIR/.env.example" "$DIR/.env"; chmod 600 "$DIR/.env"; new=1; fi
  if [ "$new" = 0 ]; then
    ok "$(t "Keeping your settings in $DIR/.env" "Deine Einstellungen in $DIR/.env bleiben")"
    [ "$PORTS_SET" = 1 ] && { set_env NUORB_UI_PORT_PUBLIC "$UI_PORT"; set_env NUORB_ADMIN_PORT_PUBLIC "$ADMIN_PORT"; }
    [ -n "$LANG_SEL" ] && { set_env NUORB_LANG "$LANG_SEL"; set_env ADMIN_LANG "$LANG_SEL"; }
    [ -n "$BIND" ] && set_env NUORB_BIND "$BIND"
    UI_PORT=$(get_env NUORB_UI_PORT_PUBLIC); UI_PORT=${UI_PORT:-8443}
    ADMIN_PORT=$(get_env NUORB_ADMIN_PORT_PUBLIC); ADMIN_PORT=${ADMIN_PORT:-8444}
    IP=${IP:-$(get_env NUORB_HOSTS | cut -d, -f1)}; IP=${IP:-$(detect_ip)}
    if [ -n "$OLLAMA" ] && [ "$OLLAMA" != none ]; then set_env NUORB_INIT_OLLAMA_URL "$OLLAMA"; fi
    return 0
  fi
  local lang tz
  lang=${LANG_SEL:-$(ask "$(t "Language (de/en)" "Sprache (de/en)")" "$UL")}
  case "$lang" in de|en) ;; *) lang=en ;; esac
  UL=$lang
  IP=${IP:-$(ask "$(t "Address of this server in your home network" "Adresse dieses Servers im Heimnetz")" "$(detect_ip)")}
  [ -n "$IP" ] || fail "$(t "Could not detect the IP address, use --ip 192.168.1.50" "IP-Adresse nicht erkannt, bitte --ip 192.168.1.50 angeben")"
  tz=$(timedatectl show -p Timezone --value 2>/dev/null || cat /etc/timezone 2>/dev/null || echo Europe/Berlin)
  set_env NUORB_LANG "$lang"; set_env ADMIN_LANG "$lang"; set_env TZ "${tz:-Europe/Berlin}"
  [ -n "$BIND" ] && set_env NUORB_BIND "$BIND"
  set_env NUORB_HOSTS "$IP"; set_env NUORB_HOST_IP "$IP"; set_env NUORB_UI_PORT_PUBLIC "$UI_PORT"; set_env NUORB_ADMIN_PORT_PUBLIC "$ADMIN_PORT"
  ok "$(t "Language" "Sprache") $lang · IP $IP · $(t "ports" "Ports") $UI_PORT/$ADMIN_PORT · TZ ${tz:-Europe/Berlin}"

  # Lokales Gehirn (optional; geht auch später im Einrichtungsassistenten): Ollama oder OpenAI-kompatibler Server
  local url="" found first ltype="" server="" code="" key="${LLM_KEY:-}"
  if [ -z "$OLLAMA" ]; then
    found=$(local_llms)
    if [ -n "$found" ]; then
      ok "$(t "Language model server on this machine:" "Sprachmodell-Server auf diesem Rechner:")"
      printf '%s\n' "$found" | while IFS='|' read -r p _ sv bd; do
        printf '      · %s  http://%s:%s%s\n' "$sv" "$IP" "$p" "$([ "$bd" = loopback ] && t "  (only 127.0.0.1, not reachable from the container)" "  (nur 127.0.0.1, vom Container nicht erreichbar)")"
      done
      first=$(printf '%s\n' "$found" | head -1)
      if [ "$(printf '%s' "$first" | cut -d'|' -f4)" = loopback ]; then
        warn "$(t "Let it listen on all interfaces:" "Auf allen Schnittstellen lauschen lassen:")"; listen_hint "$(printf '%s' "$first" | cut -d'|' -f3)"
      fi
      url=$(ask "$(t "Brain address (- = set up later)" "Adresse des Gehirns (- = später einrichten)")" "http://$IP:$(printf '%s' "$first" | cut -d'|' -f1)")
    else
      url=$(ask "$(t "Address of Ollama or an OpenAI-compatible server (llama.cpp, vLLM, LM Studio), e.g. http://192.168.1.50:11434. Enter = later / Claude only" \
                     "Adresse von Ollama oder einem OpenAI-kompatiblen Server (llama.cpp, vLLM, LM Studio), z. B. http://192.168.1.50:11434. Enter = später / nur Claude")" "-")
    fi
  elif [ "$OLLAMA" != none ]; then url="$OLLAMA"; fi
  case "$url" in ""|-|none) ok "$(t "Brain: choose in the setup wizard (local server or Claude)." "Gehirn: im Einrichtungsassistenten wählen (lokaler Server oder Claude).")"; return 0 ;; esac
  case "$url" in http://*|https://*) ;; *) url="http://$url" ;; esac
  url="${url%/}"; url="${url%/v1}"
  IFS='|' read -r ltype server code <<< "$(llm_probe "$url" "$key")"
  if [ "$code" = 401 ] || [ "$code" = 403 ]; then
    if [ -n "$TTY" ] && [ "$YES" = 0 ]; then
      printf '  %s?%s %s ' "$C" "$N" "$(t "The server requires an API key (input hidden):" "Der Server verlangt einen API-Key (Eingabe verdeckt):")" > "$TTY"
      IFS= read -rs key < "$TTY" || true; echo > "$TTY"
      IFS='|' read -r ltype server code <<< "$(llm_probe "$url" "$key")"
    fi
  fi
  if [ -z "$ltype" ] || [ "$code" != 200 ]; then
    set_env NUORB_INIT_OLLAMA_URL "$url"
    warn "$(t "No language model server answers at $url (HTTP ${code:-none}). Check the address/port, that the server listens on the network and the firewall, or fix it later in the setup wizard." \
              "Unter $url antwortet kein Sprachmodell-Server (HTTP ${code:-keine}). Adresse/Port prüfen, ob der Server im Netz lauscht, und die Firewall, oder später im Einrichtungsassistenten ändern.")"
    return 0
  fi
  set_env NUORB_INIT_LLM_TYPE "$ltype"; set_env NUORB_INIT_OLLAMA_URL "$url"
  [ -n "$key" ] && set_env NUORB_INIT_LLM_API_KEY "$key"
  local models model auth=()
  [ -n "$key" ] && auth=(-H "Authorization: Bearer $key")
  if [ "$ltype" = ollama ]; then models=$(curl -fsS -m 4 "$url/api/tags" 2>/dev/null | json_ids)
  else models=$(curl -fsS -m 4 "${auth[@]}" "$url/v1/models" 2>/dev/null | json_ids); fi
  if [ -n "$models" ]; then
    printf '%s\n' "$models" | head -12 | sed 's/^/      · /'
    model=$(ask "$(t "Model" "Modell")" "$(printf '%s\n' "$models" | head -1)")
    set_env NUORB_INIT_OLLAMA_MODEL "$model"
    ok "$server $url · $model ($(t "needs at least 64k context" "braucht mindestens 64k Kontext"))"
  else
    warn "$(t "$server answers but lists no model. Choose it later in the setup wizard." "$server antwortet, nennt aber kein Modell. Später im Einrichtungsassistenten wählen.")"
  fi
}

# ------------------------------------------------------------------ ports
check_ports() {
  local p in_use
  for p in "$UI_PORT" "$ADMIN_PORT"; do
    in_use=$(ss -ltnH "sport = :$p" 2>/dev/null | head -1 || true)
    [ -z "$in_use" ] && continue
    # belegt von unserem eigenen Container (Update) -> in Ordnung
    # Host-Ports des eigenen Containers aus inspect (docker ps zeigt ab Docker 29 Bereiche wie 8443-8444->8443-8444)
    # shellcheck disable=SC2016  # Go-Template, kein Shell-Ausdruck
    if "${DOCKER[@]}" inspect "$NAME" --format '{{range $p, $b := .NetworkSettings.Ports}}{{range $b}}{{.HostPort}} {{end}}{{end}}' 2>/dev/null \
         | tr ' ' '\n' | grep -qx "$p"; then continue; fi
    fail "$(t "Port $p is already in use by another program." "Port $p wird schon von einem anderen Programm benutzt.")" \
         "$(t "Use other ports, e.g.:" "Andere Ports nehmen, z. B.:") ... | bash -s -- --ports 9443,9444"
  done
  ok "$(t "Ports $UI_PORT/$ADMIN_PORT are free." "Ports $UI_PORT/$ADMIN_PORT sind frei.")"
}

# ------------------------------------------------------------------ firewall
FW_CMDS=()
firewall() {
  [ "$FIREWALL" = 1 ] || return 0
  local net lan ollama_url
  net=$(ip -4 -o addr show 2>/dev/null | awk -v ip="$IP" '$4 ~ "^"ip"/" {print $4}' | head -1 || true)
  lan=$([ -n "$net" ] && python3 -c 'import ipaddress,sys; print(ipaddress.ip_interface(sys.argv[1]).network)' "$net" 2>/dev/null || echo "192.168.0.0/16")
  ollama_url=$(get_env NUORB_INIT_OLLAMA_URL)
  local lport; lport=$(printf '%s' "$ollama_url" | sed -n 's#^https\{0,1\}://[^/]*:\([0-9]*\).*#\1#p'); lport=${lport:-11434}
  if systemctl is-active --quiet ufw 2>/dev/null || grep -qs '^ENABLED=yes' /etc/ufw/ufw.conf; then
    step "$(t "Firewall (ufw)" "Firewall (ufw)")"
    grep -qs 'DEFAULT_FORWARD_POLICY="DROP"' /etc/default/ufw && FW_CMDS+=("sudo ufw default allow routed")
    FW_CMDS+=("sudo ufw allow from $lan to any port $UI_PORT,$ADMIN_PORT proto tcp")
    case "$ollama_url" in *"//$IP:"*|*//127.*|*//localhost*) FW_CMDS+=("sudo ufw allow from 172.16.0.0/12 to any port $lport proto tcp") ;; esac
    FW_CMDS+=("sudo ufw reload")
  elif systemctl is-active --quiet firewalld 2>/dev/null; then
    step "$(t "Firewall (firewalld)" "Firewall (firewalld)")"
    FW_CMDS+=("sudo firewall-cmd --permanent --add-rich-rule=\"rule family=ipv4 source address=$lan port port=$UI_PORT protocol=tcp accept\"")
    FW_CMDS+=("sudo firewall-cmd --permanent --add-rich-rule=\"rule family=ipv4 source address=$lan port port=$ADMIN_PORT protocol=tcp accept\"")
    case "$ollama_url" in *"//$IP:"*|*//127.*|*//localhost*) FW_CMDS+=("sudo firewall-cmd --permanent --zone=trusted --add-source=172.16.0.0/12") ;; esac
    FW_CMDS+=("sudo firewall-cmd --reload")
  else
    return 0
  fi
  printf '  %s\n' "$(t "So that the container has internet and your phone reaches NuOrb (home network $lan only):" \
                         "Damit der Container Internet hat und dein Smartphone NuOrb erreicht (nur Heimnetz $lan):")"
  local c; for c in "${FW_CMDS[@]}"; do cmdline "$c"; done
  if confirm "$(t "Run these commands with sudo now?" "Diese Befehle jetzt mit sudo ausführen?")" n; then
    for c in "${FW_CMDS[@]}"; do bash -c "$c" || warn "$c"; done
    ok "$(t "Firewall rules applied." "Firewall-Regeln gesetzt.")"
  else
    warn "$(t "Not changed. If the phone or the model download cannot connect, run the commands above." \
              "Nicht geändert. Wenn das Smartphone oder der Modell-Download keine Verbindung bekommt, die Befehle oben ausführen.")"
  fi
}

# ------------------------------------------------------------------ start
start() {
  step "$(t "Downloading and starting NuOrb" "NuOrb laden und starten")"
  # Image auf die Version des Releases festlegen statt latest (Update: neues Release, neue Version)
  if [ -z "$SOURCE" ] && [ -z "$IMAGE" ] && [ -n "$RELEASE" ]; then set_env NUORB_VERSION "${RELEASE#v}"; fi
  if [ -z "$IMAGE" ]; then dc pull --quiet nuorb || fail "$(t "Image download failed (internet? Docker Hub/GHCR reachable?)." "Download des Images fehlgeschlagen (Internet? GHCR erreichbar?).")"; fi
  local img; img=$(dc config --images 2>/dev/null | head -1 || true)
  # Hat ein Container Internet? (ufw-Forwarding, daemon.json) – kurz mit dem NuOrb-Image testen
  if ! "${DOCKER[@]}" run --rm --entrypoint curl "$img" -fsS -m 10 -o /dev/null https://huggingface.co 2>/dev/null; then
    warn "$(t "Containers have no internet access. The speech models (~530 MB) cannot be downloaded." \
              "Container haben keinen Internetzugang. Die Sprachmodelle (~530 MB) lassen sich so nicht laden.")"
    if [ ${#FW_CMDS[@]} -gt 0 ]; then warn "$(t "Most likely the firewall, see the commands above." "Wahrscheinlich die Firewall, siehe Befehle oben.")"
    else cmdline "sudo ufw default allow routed && sudo ufw reload   $(t "# with ufw" "# bei ufw")"; fi
    confirm "$(t "Start anyway?" "Trotzdem starten?")" y || exit 1
  else ok "$(t "Container network ok." "Container-Netz ok.")"; fi
  dc up -d --remove-orphans 2>&1 | grep -v -i "already exists but was" | sed 's/^/    /' || true
  local cname; cname=$(dc ps -q nuorb 2>/dev/null | head -1 || true)
  [ -n "$cname" ] || fail "$(t "The container did not start:" "Der Container ist nicht gestartet:")" "cd $DIR && docker compose logs --tail 50"
  printf '  %s' "$(t "Waiting until NuOrb is ready " "Warte, bis NuOrb bereit ist ")"
  local i st prog
  for i in $(seq 1 150); do
    st=$("${DOCKER[@]}" inspect "$cname" --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' 2>/dev/null || echo "?")
    [ "$st" = healthy ] && break
    [ "$st" = exited ] && { echo; fail "$(t "The container stopped:" "Der Container hat sich beendet:")" "cd $DIR && docker compose logs --tail 50"; }
    if [ $((i % 5)) -eq 0 ]; then
      prog=$("${DOCKER[@]}" exec "$cname" sh -c 'cat /opt/data/nuorb/models-status.json 2>/dev/null' | tr -d '\n ' | sed -n 's/.*"done_mb":\([0-9]*\).*"total_mb":\([0-9]*\).*/\1\/\2 MB/p' || true)
      printf '%s' "${prog:+ [$prog]}"
    fi
    printf '.'; sleep 2
  done
  echo
  [ "$st" = healthy ] && ok "$(t "NuOrb is running." "NuOrb läuft.")" || warn "$(t "Still starting. Check with: docker compose ps" "Startet noch. Prüfen mit: docker compose ps")"
  # Ollama vom Container aus erreichbar?
  local ou; ou=$(get_env NUORB_INIT_OLLAMA_URL)
  local ok_code; ok_code=$("${DOCKER[@]}" exec "$cname" curl -s -m 6 -o /dev/null -w '%{http_code}' "$ou/v1/models" 2>/dev/null || true)
  if [ -n "$ou" ] && [ "$ok_code" != 200 ] && [ "$ok_code" != 401 ] && [ "$ok_code" != 403 ]; then
    local op; op=$(printf '%s' "$ou" | sed -n 's#^https\{0,1\}://[^/]*:\([0-9]*\).*#\1#p')
    warn "$(t "The container cannot reach the language model server at $ou." "Der Container erreicht den Sprachmodell-Server unter $ou nicht.")"
    cmdline "$(t "# the server must listen on all interfaces (0.0.0.0), not only 127.0.0.1" "# der Server muss auf allen Schnittstellen lauschen (0.0.0.0), nicht nur auf 127.0.0.1")"
    cmdline "sudo ufw allow from 172.16.0.0/12 to any port ${op:-11434} proto tcp   $(t "# with ufw on that machine" "# bei ufw auf diesem Rechner")"
  fi
  CNAME="$cname"
  ulog "started version $(get_env NUORB_VERSION) ($st)"
  # Proxmox-Container aus der Vorlage: "update" auch nach pct enter finden (dort fehlt /usr/local/bin im Suchpfad)
  if [ "$(id -u)" = 0 ] && [ -x /usr/local/bin/update ] && [ ! -e /usr/bin/update ]; then ln -s /usr/local/bin/update /usr/bin/update 2>/dev/null || true; fi
}

finish() {
  local code
  code=$("${DOCKER[@]}" exec "$CNAME" sh -c 'cat /opt/data/nuorb/admin/setup-code.txt 2>/dev/null' || true)
  printf '\n%s' "$B$G"
  printf '  ══════════════════════════════════════════════════════════════\n'
  printf '   NuOrb %s\n' "$(t "is ready" "ist bereit")"
  printf '  ══════════════════════════════════════════════════════════════%s\n' "$N"
  printf '   %s  %shttps://%s:%s%s\n' "$(t "Admin panel:" "Verwaltung: ")" "$B" "$IP" "$ADMIN_PORT" "$N"
  if [ -n "$code" ]; then
    printf '   %s  %s%s%s\n\n' "$(t "Setup code: " "Einrichtungscode:")" "$B$Y" "$code" "$N"
    printf '   1. %s\n' "$(t "Open the address in a browser. The certificate warning is expected (own certificate). Continue." \
                             "Adresse im Browser öffnen. Die Zertifikatswarnung ist erwartet (eigenes Zertifikat). Fortfahren.")"
    printf '   2. %s\n' "$(t "Enter the setup code, choose a password, follow the setup (language, brain)." \
                             "Einrichtungscode eingeben, Passwort wählen, der Einrichtung folgen (Sprache, Gehirn).")"
    # shellcheck disable=SC1111  # typografische Anführungszeichen im Text gewollt
    printf '   3. %s\n' "$(t "\"Pair device\": scan the QR code with the NuOrb app." "„Gerät koppeln“: QR-Code mit der NuOrb-App scannen.")"
  else
    printf '\n   %s\n' "$(t "Already set up. Log in with your password. Phones stay paired." "Schon eingerichtet. Mit deinem Passwort anmelden. Smartphones bleiben gekoppelt.")"
  fi
  local ms; ms=$("${DOCKER[@]}" exec "$CNAME" sh -c 'cat /opt/data/nuorb/models-status.json 2>/dev/null' 2>/dev/null | tr -d '\n ' || true)
  case "$ms" in *'"state":"ready"'*|"") ;; *)
    printf '\n   %s\n' "$(t "Speech models (~530 MB) are still downloading. The setup page shows the progress; voice works afterwards." \
                             "Die Sprachmodelle (~530 MB) laden noch. Die Einrichtung zeigt den Fortschritt; Sprache geht danach.")" ;;
  esac
  printf '\n   %s %s\n' "$(t "Folder:" "Ordner:")" "$DIR"
  printf '   %s curl -fsSL https://github.com/%s/releases/latest/download/install.sh | bash\n' "$(t "Update/repair:" "Update/Reparatur:")" "$REPO"
  printf '   %s\n\n' "$(t "Never open ports $UI_PORT/$ADMIN_PORT to the internet; use a VPN when away." "Ports $UI_PORT/$ADMIN_PORT nie ins Internet freigeben; unterwegs ein VPN nutzen.")"
}

# ------------------------------------------------------------------ main
# Für Tests: nur die Funktionen laden (NUORB_LIB_ONLY=1 source install.sh)
if [ "${NUORB_LIB_ONLY:-}" = 1 ]; then return 0 2>/dev/null || exit 0; fi
bootstrap
printf '%sNuOrb%s · %s\n' "$B" "$N" "$(t "self-hosted voice assistant · installer" "selbst gehosteter Sprachassistent · Installation")"
check_docker
old_install_check
[ "$UNINSTALL" = 1 ] && uninstall
[ "$ROLLBACK" = 1 ] && rollback
backup_before_update
fetch_files
configure
check_ports
firewall
start
setup_update_helper
finish
