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
DEL_DATA=0                   # --uninstall --delete-data: ALLE Daten ohne Rückfrage löschen (Modelle, Sicherungen nur mit eigener Option)
DEL_MODELS=0
DEL_BACKUPS=0
PANEL_UPDATE=1               # Hilfe für „Jetzt aktualisieren“ im Admin-Panel einrichten (Rückfrage, Standard ja)
SOURCE=""                    # local docker/ folder instead of download (development, offline)
IMAGE=""                     # use this image instead of ghcr.io/anarki-lnx/nuorb (development)
IP=""
BIND=""                      # NUORB_BIND: Adresse, an die die Ports gebunden werden (leer = alle)
CODING=""                    # 1 = --coding, 0 = --no-coding, leer = wie bisher (neu: aus)
REGISTRY=""                  # --registry: ghcr (Vorgabe) oder dockerhub
BUILD=0                      # --build: Images aus dem Quellcode bauen
IMG_VERSION=""               # --image-version: Testversion der Images (nur mit --source)
TO_RELEASE=0                 # --switch-to-release: eigenen Build durch ein Release ersetzen
UPDATE=0                     # 1 = in DIR gab es schon eine Installation
READY=0                      # 1 = nach dem Start gesund und stabil
STAGE=""                     # Zwischenordner für geladene Dateien (nur während fetch_files)
trap '[ -z "$STAGE" ] || rm -rf -- "$STAGE"' EXIT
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
  --llm-key KEY     API key of that server, if it requires one (visible in the process list)
  --llm-key-file FILE  read the API key from the first line of FILE instead
  --yes             no questions, use defaults (never runs sudo)
  --no-firewall     do not check or change the firewall
  --bind ADDRESS    publish the ports only on this address (default: all, needed for VPN access)
  --uninstall       remove NuOrb (asks; data only with an extra confirmation)
  --delete-data     with --uninstall: also delete ALL data (volumes data and state, coding with its projects,
                    .env, control/, certs/), no question
  --delete-models   with --delete-data: also delete the downloaded models (volumes models and ollama)
  --delete-backups  with --delete-data: also delete the backups in DIR/backups
  --rollback        restore the backup made before the last update (settings, compose files, data)
  --no-panel-update do not set up the helper for "Update now" in the admin panel
  --name NAME       other project/container name, for a second instance (default: nuorb)
  --release TAG     install this release, e.g. v0.7.0 (default: the newest release), or a
                    development preview, e.g. v0.7.8-dev.3 (never the default; from a preview
                    only to the same or a newer preview)
  --coding          also install coding: coding gateway, isolated sandbox and egress proxy
                    (needs Docker Engine 28 or newer, about 1 GB more disk and up to 2 GB more memory)
  --no-coding       switch coding off again (its data and projects stay). Without one of the
                    two options an update keeps coding as it is
  --registry NAME   where the images come from: ghcr (default) or dockerhub; updates keep it
  --switch-to-release  replace images you built yourself or a preview by a release

From the source code (run install.sh from a checkout):
  --build           build all images from the source code instead of downloading them
  --source DIR      take compose.yaml and the other files from this docker/ folder
  --image-version V use the published test images of version V, e.g. 0.7.8-dev.1 (with --source)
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
    --llm-key-file) IFS= read -r LLM_KEY < "$2" || [ -n "$LLM_KEY" ] || { echo "--llm-key-file: $2 is empty or not readable" >&2; exit 1; }; shift ;;
    --yes|-y) YES=1 ;;
    --no-firewall) FIREWALL=0 ;;
    --bind) BIND="$2"; shift ;;
    --uninstall) UNINSTALL=1 ;;
    --rollback) ROLLBACK=1 ;;
    --delete-data) DEL_DATA=1 ;;
    --delete-models) DEL_MODELS=1 ;;
    --delete-backups) DEL_BACKUPS=1 ;;
    --no-panel-update) PANEL_UPDATE=0 ;;
    --name) NAME="$2"; shift ;;
    --source) SOURCE="$2"; shift ;;
    --release) RELEASE="$2"; shift ;;
    --image) IMAGE="$2"; shift ;;
    --coding) CODING=1 ;;
    --no-coding) CODING=0 ;;
    --registry) REGISTRY="$2"; shift ;;
    --build) BUILD=1 ;;
    --image-version) IMG_VERSION="$2"; shift ;;
    --switch-to-release) TO_RELEASE=1 ;;
    -h|--help) usage; exit 0 ;;
    *) fail "$(t "Unknown option: $1" "Unbekannte Option: $1")" "$(usage)" ;;
  esac
  shift
done
case "$UI_PORT$ADMIN_PORT" in *[!0-9]*|"") fail "--ports UI,ADMIN" ;; esac
case "$NAME" in *[!a-z0-9_-]*|"") fail "--name: a-z 0-9 _ -" ;; esac
[ "$DEL_DATA$DEL_MODELS$DEL_BACKUPS" = 000 ] || [ "$UNINSTALL" = 1 ] || fail "--delete-data/--delete-models/--delete-backups: --uninstall"
[ -n "$LANG_SEL" ] && case "$LANG_SEL" in de|en) ;; *) fail "--lang de|en" ;; esac
case "$REGISTRY" in
  "") ;;
  ghcr) REGISTRY="ghcr.io/anarki-lnx" ;;
  dockerhub) REGISTRY="docker.io/anarkilnx" ;;
  *) fail "--registry ghcr|dockerhub" ;;
esac
if [ "$BUILD" = 1 ]; then
  { [ -z "$IMAGE" ] && [ -z "$IMG_VERSION" ] && [ -z "$REGISTRY" ]; } || fail "--build: $(t "not together with" "nicht zusammen mit") --image, --image-version, --registry"
  if [ -z "$SOURCE" ]; then   # aus einem Checkout gestartet: docker/ daneben
    for d in "$(dirname -- "$0")/docker" "$(dirname -- "$0")"; do
      if [ -f "$d/Dockerfile" ] && [ -f "$d/compose.yaml" ]; then SOURCE=$(cd -P -- "$d" && pwd -P); break; fi
    done
  fi
  { [ -n "$SOURCE" ] && [ -f "$SOURCE/Dockerfile" ]; } || fail "--build: $(t "run install.sh from a checkout, or pass --source <docker folder>" "install.sh aus einem Checkout starten oder --source <docker-Ordner> angeben")"
fi
if [ -n "$IMG_VERSION" ]; then
  { [ -n "$SOURCE" ] && [ -z "$IMAGE" ]; } || fail "--image-version: $(t "only with --source and without --image" "nur mit --source und ohne --image")"
  [[ "$IMG_VERSION" =~ ^[0-9]+\.[0-9]+\.[0-9]+-dev\.[0-9]+$ ]] || fail "--image-version: X.Y.Z-dev.N"
fi
[ "$CODING" != 1 ] || [ -z "$IMAGE" ] || fail "--coding: $(t "not with --image (sandbox and proxy need the same version), use --build" "nicht mit --image (Sandbox und Proxy brauchen dieselbe Version), bitte --build nehmen")"
DIR="${DIR/#\~/$HOME}"
VOL_PREFIX="$NAME"   # Volumes <name>_data, <name>_models, <name>_state (ab v0.7.8)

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

# Image eines Dienstes. „config --images“ nennt die Images aller Dienste in wechselnder Reihenfolge: Mit Coding käme
# dort die Sandbox oder der Proxy zuerst, und Sicherung, Rückkehr und Herkunftsprüfung träfen das falsche Image.
svc_image() {   # svc_image DIENST
  dc config 2>/dev/null | awk -v s="$1" '
    /^[^ ]/ { top = ($1 == "services:"); cur = ""; next }
    top && /^  [^ ]/ { cur = $1; gsub(/[":]/, "", cur); next }
    top && cur == s && /^    image: / { v = $2; gsub(/"/, "", v); print v; exit }'
}

# ------------------------------------------------------------------ coding (optional)
# Eingeschaltet heißt: sandbox/compose.sandbox.yaml steht in COMPOSE_FILE in der .env. Nur so gilt das Overlay auch für
# „docker compose“ von Hand. Ein Update ändert daran nichts, abschalten geht nur mit --no-coding.
CODING_FILE="sandbox/compose.sandbox.yaml"
coding_installed() { case ":$(get_env COMPOSE_FILE):" in *":$CODING_FILE:"*|*":./$CODING_FILE:"*) return 0 ;; *) return 1 ;; esac; }
coding_prefix() { local p; p=$(get_env NUORB_SANDBOX_PREFIX); printf '%s' "${p:-nuorb}"; }   # Vorgabe wie in compose.sandbox.yaml
coding_services() { if coding_installed; then echo "nuorb sandbox egress"; else echo "nuorb"; fi; }
extra_compose_files() {   # eigene Compose-Dateien aus COMPOSE_FILE (nicht die von NuOrb), eine je Zeile
  local f
  get_env COMPOSE_FILE | tr ':' '\n' | while IFS= read -r f; do
    case "${f#./}" in ""|compose.yaml|compose.override.yaml|"$CODING_FILE") ;; *) printf '%s\n' "$f" ;; esac
  done
}
is_dev_version() { [[ "$1" =~ ^[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4}-dev\.[0-9]{1,4}$ ]]; }   # X.Y.Z-dev.N (Vorabversion)
dev_to_dev() {   # dev_to_dev JETZT ZIEL: 0, wenn beide Vorabversionen sind und ZIEL gleich oder neuer ist
  is_dev_version "$1" && is_dev_version "$2" || return 1
  local a="${1%-dev.*}" b="${2%-dev.*}"
  if [ "$a" = "$b" ]; then [ "${2##*.}" -ge "${1##*.}" ]; return; fi
  [ "$(printf '%s\n' "$a" "$b" | sort -V | head -1)" = "$a" ]
}
preflight() {   # vor jeder Änderung (auch vor der Sicherung): passt der gewünschte Weg zu dieser Installation?
  local v f
  [ -f "$DIR/.env" ] && UPDATE=1
  if [ -z "$CODING" ]; then
    if coding_installed; then CODING=1
    elif [ "$UPDATE" = 0 ] && [ -z "$IMAGE" ] && [ "$YES" = 0 ] && [ -n "$TTY" ] \
         && confirm "$(t "Also install coding (isolated sandbox for programming tasks, needs about 1 GB more)?" \
                         "Auch Coding installieren (abgeschottete Sandbox für Programmieraufgaben, braucht etwa 1 GB mehr)?")" n; then CODING=1
    else CODING=0; fi
  fi
  if [ "$CODING" = 1 ] && [ -n "$IMAGE" ]; then
    fail "$(t "Coding is switched on here. --image would start NuOrb with a sandbox of another version. Use --build (or --no-coding). Nothing was changed." \
              "Hier ist Coding eingeschaltet. Mit --image liefe NuOrb mit einer Sandbox anderer Version. Bitte --build nehmen (oder --no-coding). Es wurde nichts geändert.")"
  fi
  v=$(get_env NUORB_VERSION)
  case "$v" in dev-*|*-dev.*)
    if [ -z "$SOURCE$IMAGE" ] && [ "$TO_RELEASE" = 0 ]; then
      if dev_to_dev "$v" "${RELEASE#v}"; then
        :   # ausdrücklich gewählte Vorabversion, gleich oder neuer (Wiederholung oder Update)
      elif is_dev_version "$v" && is_dev_version "${RELEASE#v}"; then
        fail "$(t "This installation runs the development preview $v. ${RELEASE} is older. Nothing was changed." \
                  "Diese Installation nutzt die Vorabversion $v. ${RELEASE} ist älter. Es wurde nichts geändert.")" \
             "$(t "Going back to the state before the last update: --rollback" "Zurück zum Stand vor dem letzten Update: --rollback")"
      else
        fail "$(t "This installation uses images you built yourself or test images ($v). A release could be older. Nothing was changed." \
                  "Diese Installation nutzt selbst gebaute Images oder Testimages ($v). Ein Release könnte älter sein. Es wurde nichts geändert.")" \
             "$(t "Update it the same way as it was installed (--build or --image-version from a checkout, or a newer preview with --release vX.Y.Z-dev.N)." \
                  "Aktualisiere sie so, wie sie installiert wurde (--build oder --image-version aus einem Checkout, oder eine neuere Vorabversion mit --release vX.Y.Z-dev.N).")" \
             "$(t "Switch to a release on purpose: --switch-to-release" "Bewusst auf ein Release wechseln: --switch-to-release")"
      fi
    fi ;;
  esac
  while IFS= read -r f; do
    [ -z "$f" ] || ( cd "$DIR" && [ -f "$f" ] ) || fail "$(t "COMPOSE_FILE in $DIR/.env names $f, but the file is missing. Nothing was changed." \
                                                             "COMPOSE_FILE in $DIR/.env nennt $f, aber die Datei fehlt. Es wurde nichts geändert.")"
  done < <(extra_compose_files)
  if needs_override && [ -f "$DIR/compose.override.yaml" ] && ! own_override; then
    fail "$(t "$DIR/compose.override.yaml is your own file, the installer needs that name here. Nothing was changed." \
              "$DIR/compose.override.yaml ist deine eigene Datei, der Installer braucht diesen Namen hier selbst. Es wurde nichts geändert.")" \
         "$(t "Rename it, e.g. to compose.user.yaml, and add it to COMPOSE_FILE in .env (compose.yaml:compose.user.yaml)." \
              "Benenne sie um, z. B. in compose.user.yaml, und trage sie in COMPOSE_FILE in der .env ein (compose.yaml:compose.user.yaml).")"
  fi
  [ "$CODING" = 0 ] || check_coding_host
}
check_coding_host() {   # ohne diese Voraussetzungen wäre die Sandbox nicht abgeschottet: dann kein Coding
  local v sec
  v=$("${DOCKER[@]}" info --format '{{.ServerVersion}}' 2>/dev/null || true)
  case "${v%%.*}" in ""|*[!0-9]*) v="0 ($v)" ;; esac
  if [ "${v%%[. ]*}" -lt 28 ]; then
    fail "$(t "Coding needs Docker Engine 28 or newer, found $v. Older versions ignore the setting that keeps the sandbox away from this server. Nothing was changed." \
              "Coding braucht Docker Engine 28 oder neuer, gefunden: $v. Ältere Versionen ignorieren die Einstellung, die die Sandbox von diesem Server fernhält. Es wurde nichts geändert.")" \
         "$(t "Update Docker, or install without coding (--no-coding)." "Docker aktualisieren oder ohne Coding installieren (--no-coding).")"
  fi
  sec=$("${DOCKER[@]}" info --format '{{json .SecurityOptions}}' 2>/dev/null || true)
  case "$sec" in *name=seccomp*) ;; *)
    fail "$(t "Coding needs Docker with seccomp, this Docker runs without it. Nothing was changed (--no-coding installs without coding)." \
              "Coding braucht Docker mit Seccomp, dieses Docker läuft ohne. Es wurde nichts geändert (--no-coding installiert ohne Coding).")" ;;
  esac
  ok "$(t "Coding: Docker $v, seccomp" "Coding: Docker $v, Seccomp")"
}
needs_override() { [ "$NAME" != nuorb ] || [ -n "$IMAGE" ] || [ "$VOL_PREFIX" != nuorb ]; }
own_override() { head -1 "$DIR/compose.override.yaml" 2>/dev/null | grep -q '^# Written by install.sh'; }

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
# „ALLE Daten löschen“ (ab v0.7.8, Review A4): Daten- und Zustands-Volume (Passwort, Schlüssel, Gedächtnis, Geräte,
# Zertifikate, Regeln) und was davon im Ordner liegt (.env mit Einstellungen und API-Schlüssel, control/, Zustand der
# Update-Hilfe, eigenes Zertifikat certs/). Geladene Modelle und die Sicherungen (enthalten dieselben Daten) nur nach
# eigener Rückfrage. Ohne Terminal oder mit --yes nur, was ausdrücklich verlangt ist:
#   --uninstall --delete-data [--delete-models] [--delete-backups] --yes
uninstall() {
  step "$(t "Uninstall NuOrb" "NuOrb entfernen")"
  [ -f "$DIR/compose.yaml" ] || fail "$(t "No installation in $DIR (use --dir)." "Keine Installation in $DIR (--dir angeben).")"
  { [ "$DEL_MODELS" = 1 ] || [ "$DEL_BACKUPS" = 1 ]; } && [ "$DEL_DATA" != 1 ] && fail "--delete-models / --delete-backups: --delete-data"
  local inter=0 del=0 a v left="" nb=0 cp; cp=$(coding_prefix)   # vor dem Löschen der .env lesen
  [ -n "$(get_env NUORB_SANDBOX_PREFIX)" ] || coding_installed || cp=""   # hier gab es nie Coding
  [ -n "$TTY" ] && [ "$YES" = 0 ] && inter=1
  if [ "$DEL_DATA" != 1 ]; then
    confirm "$(t "Stop and remove the NuOrb container in $DIR?" "NuOrb-Container in $DIR stoppen und entfernen?")" n || exit 0
  fi
  dc down && ok "$(t "Container removed." "Container entfernt.")"
  local scope="--user"; [ "$(id -u)" = 0 ] && scope=""
  # shellcheck disable=SC2086
  if systemctl $scope disable --now "$NAME-update.path" >/dev/null 2>&1; then
    rm -f "${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user/$NAME-update."{path,service} "/etc/systemd/system/$NAME-update."{path,service} 2>/dev/null
    ok "$(t "Update helper removed." "Update-Hilfe entfernt.")"
  fi
  if [ "$DEL_DATA" = 1 ]; then del=1
  elif [ "$inter" = 1 ]; then
    printf '  %s!%s %s ' "$Y" "$N" "$(t "Also delete ALL data (password, keys, memory, paired phones, settings, coding projects)? Type DELETE to confirm, Enter keeps the data:" \
                                         "Auch ALLE Daten löschen (Passwort, Schlüssel, Gedächtnis, gekoppelte Smartphones, Einstellungen, Coding-Projekte)? Zum Bestätigen LÖSCHEN eintippen, Enter behält sie:")" > "$TTY"
    IFS= read -r a < "$TTY" || true
    { [ "$a" = DELETE ] || [ "$a" = "LÖSCHEN" ]; } && del=1
  fi
  if [ "$del" = 1 ]; then
    for v in data state; do
      "${DOCKER[@]}" volume rm "${VOL_PREFIX}_$v" >/dev/null 2>&1 || true
      "${DOCKER[@]}" volume inspect "${VOL_PREFIX}_$v" >/dev/null 2>&1 && left="$left ${VOL_PREFIX}_$v"
    done
    if [ -n "$cp" ]; then
      for v in coding coding_pub sandbox_work sandbox_sock sandbox_sshconf; do
        "${DOCKER[@]}" volume rm "${cp}_$v" >/dev/null 2>&1 || true
        "${DOCKER[@]}" volume inspect "${cp}_$v" >/dev/null 2>&1 && left="$left ${cp}_$v"
      done
    fi
    rm -rf -- "${DIR:?}/.env" "${DIR:?}/control" "${DIR:?}/.update-helper" "${DIR:?}/certs" 2>/dev/null \
      || warn "$(t "Some files in $DIR could not be deleted (owned by root?):" "Einige Dateien in $DIR ließen sich nicht löschen (gehören root?):") sudo rm -rf $DIR/control $DIR/certs"
    if { [ "$DEL_MODELS" = 1 ] || { [ "$inter" = 1 ] && confirm "$(t "Also delete the downloaded models (${VOL_PREFIX}_models, ${VOL_PREFIX}_ollama; downloaded again when needed)?" \
                                                                   "Auch die geladenen Modelle löschen (${VOL_PREFIX}_models, ${VOL_PREFIX}_ollama; werden bei Bedarf neu geladen)?")" n; }; }; then
      for v in models ollama; do
        "${DOCKER[@]}" volume rm "${VOL_PREFIX}_$v" >/dev/null 2>&1 || true
        "${DOCKER[@]}" volume inspect "${VOL_PREFIX}_$v" >/dev/null 2>&1 && left="$left ${VOL_PREFIX}_$v"
      done
      ok "$(t "Models deleted." "Modelle gelöscht.")"
    else ok "$(t "Models kept (${VOL_PREFIX}_models, ${VOL_PREFIX}_ollama)." "Modelle behalten (${VOL_PREFIX}_models, ${VOL_PREFIX}_ollama).")"; fi
    [ -d "$DIR/backups" ] && nb=$(find "$DIR/backups" -mindepth 1 -maxdepth 1 -type d | wc -l)
    if [ "$nb" -gt 0 ]; then
      if [ "$DEL_BACKUPS" = 1 ] || { [ "$inter" = 1 ] && confirm "$(t "Also delete the $nb backups in $DIR/backups (they contain the same data)?" \
                                                                  "Auch die $nb Sicherungen in $DIR/backups löschen (sie enthalten dieselben Daten)?")" n; }; then
        rm -rf -- "${DIR:?}/backups"; ok "$(t "Backups deleted." "Sicherungen gelöscht.")"
      else warn "$(t "Backups kept, they still contain the data: $DIR/backups" "Sicherungen behalten, sie enthalten die Daten weiterhin: $DIR/backups")"; fi
    fi
    [ -z "$left" ] || fail "$(t "Could not delete (still in use?):$left" "Ließ sich nicht löschen (noch in Benutzung?):$left")" "docker volume rm$left"
    ulog "uninstall: data deleted"
    ok "$(t "Data deleted." "Daten gelöscht.")"
  else ok "$(t "Data kept (volumes ${VOL_PREFIX}_data, ${VOL_PREFIX}_state, ${VOL_PREFIX}_models)." "Daten behalten (Volumes ${VOL_PREFIX}_data, ${VOL_PREFIX}_state, ${VOL_PREFIX}_models).")"; fi
  [ -d "$DIR/backups" ] && nb=$(find "$DIR/backups" -mindepth 1 -maxdepth 1 -type d | wc -l)
  if confirm "$(t "Remove the folder $DIR$([ "$nb" -gt 0 ] && echo " (with $nb backups)")?" "Ordner $DIR löschen$([ "$nb" -gt 0 ] && echo " (mit $nb Sicherungen)")?")" n; then rm -rf -- "$DIR"; ok "$DIR"; fi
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
# Attestations). Ab v0.7.8 wird das immer geprüft, ohne Anmeldung: Die Attestierung kommt über die öffentliche API.
# Mit installierter GitHub-CLI kryptografisch (gh attestation verify --bundle, Workflow und Tag fest), ohne gh nur,
# ob es sie in diesem Repository für genau diese SHA256SUMS gibt. Keine oder falsche Attestierung: Abbruch.
# API nicht erreichbar: Warnung (die Update-Hilfe bricht dann ab). NUORB_REQUIRE_ATTESTATION=1 verlangt gh.
# Ab v0.7.8 (A5) sind „gelistet“ und „API nicht erreichbar“ auch beim Update von Hand keine stille Freigabe: deutliche
# Warnung und Nachfrage im Terminal (Vorgabe Nein); ohne Terminal oder mit --yes Abbruch, außer mit
# NUORB_REQUIRE_ATTESTATION=0 (mit NUORB_REQUIRE_ATTESTATION=1 immer Abbruch).
# json_bundles und check_attestation gleichlautend in nuorb-update-run (Test prüft das).
ATT_REPO_ID=1470388425                      # numerische ID von Anarki-LNX/nuorb
ATT_WORKFLOW="$REPO/.github/workflows/release-files.yml"
ATT_HOW=""
json_bundles() {   # every "bundle":{...} of an attestations API answer, one per line (JSON lines for gh --bundle)
  tr -d '\n\r' | awk '
    function skipws() { while (i <= n && index(" \t", substr(s, i, 1))) i++ }
    function str_end(k,   d) { k++; while (k <= n) { d = substr(s, k, 1); if (d == "\\") k += 2; else if (d == "\"") return k; else k++ } return n }
    { s = s $0 }
    END {
      n = length(s); i = 1
      while (i <= n) {
        if (substr(s, i, 1) != "\"") { i++; continue }
        e = str_end(i); key = substr(s, i, e - i + 1); i = e + 1
        if (key != "\"bundle\"") continue
        skipws(); if (substr(s, i, 1) != ":") continue
        i++; skipws(); if (substr(s, i, 1) != "{") continue
        start = i; depth = 0
        while (i <= n) {
          c = substr(s, i, 1)
          if (c == "\"") i = str_end(i)
          else if (c == "{") depth++
          else if (c == "}" && --depth == 0) break
          i++
        }
        print substr(s, start, i - start + 1); i++
      }
    }'
}
check_attestation() {   # check_attestation FILE TAG TMPDIR: 0 ok (ATT_HOW), 1 no valid attestation, 2 not possible, 3 gh required
  local f="$1" tag="$2" d="$3" h code gh="${NUORB_GH:-gh}" api="${NUORB_API_BASE:-https://api.github.com}"
  h=$(sha256sum "$f" | cut -d' ' -f1)
  code=$(curl -sS --retry 2 --max-time 60 -o "$d/att.json" -w '%{http_code}' -H 'Accept: application/vnd.github+json' \
           -H 'User-Agent: NuOrb-Server' "$api/repos/$REPO/attestations/sha256:$h" 2>/dev/null) || return 2
  case "$code" in 200) ;; 404) return 1 ;; *) return 2 ;; esac
  grep -Eq "\"repository_id\" *: *${ATT_REPO_ID}([,} ]|$)" "$d/att.json" || return 1
  json_bundles < "$d/att.json" > "$d/bundles.jsonl"
  [ -s "$d/bundles.jsonl" ] || return 1
  if command -v "$gh" >/dev/null 2>&1; then
    "$gh" attestation verify "$f" --bundle "$d/bundles.jsonl" --repo "$REPO" --signer-workflow "$ATT_WORKFLOW" \
      --source-ref "refs/tags/$tag" --deny-self-hosted-runners >/dev/null 2>&1 || return 1
    ATT_HOW=attestation; return 0
  fi
  [ "${NUORB_REQUIRE_ATTESTATION:-}" = 1 ] && return 3
  # Ohne gh: Die Attestierung liegt in diesem Repository und nennt genau diese SHA256SUMS (nicht kryptografisch geprüft)
  grep -o '"payload" *: *"[A-Za-z0-9+/=]*"' "$d/att.json" | sed 's/.*"\([^"]*\)"$/\1/' | while IFS= read -r p; do
    printf '%s' "$p" | base64 -d 2>/dev/null; echo
  done > "$d/payloads"
  grep -Eq "\"sha256\" *: *\"$h\"" "$d/payloads" || return 1
  ATT_HOW=listed; return 0
}
unverified_gate() {   # unverified_gate FILE: weiter ohne kryptografische Prüfung nur mit Opt-out oder Ja im Terminal
  local h
  h=$(sha256sum "$1" | cut -d' ' -f1)
  if [ "${NUORB_REQUIRE_ATTESTATION:-}" = 0 ]; then
    warn "$(t "NUORB_REQUIRE_ATTESTATION=0: continuing without the cryptographic check." \
              "NUORB_REQUIRE_ATTESTATION=0: weiter ohne kryptografische Prüfung.")"
  elif [ "${NUORB_LISTED_CONFIRMED:-}" = "$h" ]; then
    :   # schon bestätigt, für genau diese SHA256SUMS (Bootstrap startet die install.sh des Releases neu)
  elif [ "$YES" = 1 ] || [ -z "$TTY" ]; then
    fail "$(t "Without a terminal (or with --yes) this needs a current GitHub CLI gh and a reachable GitHub API, or NUORB_REQUIRE_ATTESTATION=0 at your own risk. Nothing was changed." \
              "Ohne Terminal (oder mit --yes) braucht das eine aktuelle GitHub-CLI gh und eine erreichbare GitHub-API, oder NUORB_REQUIRE_ATTESTATION=0 auf eigenes Risiko. Es wurde nichts geändert.")"
  elif confirm "$(t "Continue anyway without the cryptographic check?" "Trotzdem ohne kryptografische Prüfung weitermachen?")" n; then
    export NUORB_LISTED_CONFIRMED="$h"
  else
    fail "$(t "Stopped. Nothing was changed. Install gh (or wait until the GitHub API is reachable) and run the installer again." \
              "Abgebrochen. Es wurde nichts geändert. gh installieren (oder warten, bis die GitHub-API erreichbar ist) und den Installer erneut ausführen.")"
  fi
}
verify_sums() {   # verify_sums FILE
  local f="$1" d rc NUORB_GH="${NUORB_GH:-gh}"
  if [ "$(printf '%s\n' v0.7.2 "$RELEASE" | sort -V | head -1)" != v0.7.2 ]; then return 0; fi   # vor v0.7.2: keine Attestierung
  if ! gh_usable "$NUORB_GH"; then
    if [ "$NUORB_GH" != gh ] || ! lxc_ensure_gh; then
      NUORB_GH=/nonexistent/gh   # altes gh wie kein gh (sonst fälschlich „keine gültige Attestierung“)
    fi
  fi
  d=$(mktemp -d "${TMPDIR:-/tmp}/nuorb-att.XXXXXX")
  rc=0; check_attestation "$f" "$RELEASE" "$d" || rc=$?
  rm -rf "$d"
  case "$rc" in
    0) if [ "$ATT_HOW" = attestation ]; then
         ok "$(t "SHA256SUMS of $RELEASE is attested by the NuOrb release workflow (verified)" \
                 "SHA256SUMS von $RELEASE ist vom NuOrb-Release-Workflow attestiert (geprüft)")"
       else
         warn "$(t "WARNING: SHA256SUMS of $RELEASE is only listed as attested, its signature was NOT verified. A current GitHub CLI (gh, https://cli.github.com, no login) verifies it fully." \
                   "WARNUNG: SHA256SUMS von $RELEASE ist nur als attestiert gelistet, die Signatur wurde NICHT geprüft. Eine aktuelle GitHub-CLI (gh, https://cli.github.com, ohne Anmeldung) prüft sie voll.")"
         unverified_gate "$f"
       fi ;;
    1) fail "$(t "SHA256SUMS of $RELEASE has no valid attestation from $REPO. Nothing was changed, please report this." \
                 "SHA256SUMS von $RELEASE hat keine gültige Attestierung von $REPO. Es wurde nichts geändert, bitte melden.")" ;;
    3) fail "$(t "NUORB_REQUIRE_ATTESTATION=1 needs the GitHub CLI (gh, no login needed)." \
                 "NUORB_REQUIRE_ATTESTATION=1 braucht die GitHub-CLI (gh, ohne Anmeldung).")" ;;
    *) if [ "${NUORB_REQUIRE_ATTESTATION:-}" = 1 ]; then
         fail "$(t "The attestation of $RELEASE could not be checked (GitHub API not reachable). Nothing was changed." \
                   "Die Attestierung von $RELEASE ließ sich nicht prüfen (GitHub-API nicht erreichbar). Es wurde nichts geändert.")"
       fi
       warn "$(t "WARNING: the attestation of $RELEASE could not be checked (GitHub API not reachable). Only the checksums are checked, the origin is NOT verified." \
                 "WARNUNG: Die Attestierung von $RELEASE ließ sich nicht prüfen (GitHub-API nicht erreichbar). Nur die Prüfsummen sind geprüft, die Herkunft NICHT.")"
       unverified_gate "$f" ;;
  esac
  return 0
}
# Image (Review Runde 2, A5-Rest): nach dem Pull per Tag wird der Digest des Images (Index, amd64 und arm64) gegen
# seine Attestierung aus docker.yml für genau dieses Tag geprüft (Bundle über die öffentliche API, gh mit --bundle,
# ohne Anmeldung) und dann in der .env festgelegt (NUORB_IMAGE_DIGEST, compose.yaml hängt ihn an das Tag an). Wer das
# Tag in der Registry austauscht, bekommt so kein anderes Image in einen laufenden Container.
IMG_REPO="ghcr.io/anarki-lnx/nuorb"
ATT_IMG_WORKFLOW="$REPO/.github/workflows/docker.yml"
check_image_attestation() {   # check_image_attestation DIGEST TAG TMPDIR [REPO]: 0 ok, 1 keine gültige, 2 nicht möglich, 3 ohne gh
  # Leeres TAG nur bei Testversionen (--image-version): die baut docker.yml von Hand ohne Git-Tag
  local dig="$1" tag="$2" d="$3" repo="${4:-$IMG_REPO}" code gh="${NUORB_GH:-gh}" api="${NUORB_API_BASE:-https://api.github.com}" ref=()
  [ -z "$tag" ] || ref=(--source-ref "refs/tags/$tag")
  case "$dig" in sha256:*) ;; *) return 1 ;; esac
  code=$(curl -sS --retry 2 --max-time 60 -o "$d/img.json" -w '%{http_code}' -H 'Accept: application/vnd.github+json' \
           -H 'User-Agent: NuOrb-Server' "$api/repos/$REPO/attestations/$dig" 2>/dev/null) || return 2
  case "$code" in 200) ;; 404) return 1 ;; *) return 2 ;; esac
  grep -Eq "\"repository_id\" *: *${ATT_REPO_ID}([,} ]|$)" "$d/img.json" || return 1
  json_bundles < "$d/img.json" > "$d/img.jsonl"
  [ -s "$d/img.jsonl" ] || return 1
  gh_usable "$gh" || return 3
  "$gh" attestation verify "oci://$repo@$dig" --bundle "$d/img.jsonl" --repo "$REPO" --signer-workflow "$ATT_IMG_WORKFLOW" \
    "${ref[@]}" --deny-self-hosted-runners >/dev/null 2>&1 || return 1
  return 0
}
pin_image() {   # pin_image [DIENST] [VARIABLE]: Digest des eben geladenen Images prüfen und in der .env festlegen
  # Das Repository des Images kommt aus der compose.yaml des Releases (über SHA256SUMS und deren Attestierung geprüft,
  # im Release ghcr.io/anarki-lnx/nuorb; im lokalen Rückweg-Test eine Registry auf 127.0.0.1). Die Prüfung bindet den
  # Digest kryptografisch an docker.yml und das Tag, der Name allein gibt nichts frei.
  local svc="${1:-nuorb}" var="${2:-NUORB_IMAGE_DIGEST}" ref repo local_repo dig d rc tag="$RELEASE"
  [ -z "$IMG_VERSION" ] || tag=""
  ref=$(svc_image "$svc" || true)
  repo="${ref%@*}"; repo="${repo%:*}"
  local_repo="${repo#docker.io/}"   # Docker nennt Images von Docker Hub ohne den Rechnernamen
  dig=$("${DOCKER[@]}" image inspect --format '{{range .RepoDigests}}{{println .}}{{end}}' "$ref" 2>/dev/null \
          | awk -v p="$local_repo@" 'index($0, p) == 1 { d = substr($0, length(p) + 1); if (d ~ /^sha256:[a-f0-9]+$/ && length(d) == 71) { print d; exit } }' || true)
  [ -n "$dig" ] || fail "$(t "The image $ref has no digest from $repo. Nothing was started." \
                             "Das Image $ref hat keinen Digest von $repo. Es wurde nichts gestartet.")"
  if [ -n "$IMG_VERSION" ]; then
    # Ohne Git-Tag bindet die Attestierung keine Version: Ein älteres echtes Image bestünde sie auch. Das Label schreibt
    # docker.yml, und es gehört zum geprüften Digest.
    local lv
    lv=$("${DOCKER[@]}" image inspect --format '{{index .Config.Labels "org.opencontainers.image.version"}}' "$ref" 2>/dev/null || true)
    [ "$lv" = "$IMG_VERSION" ] || fail "$(t "The image $ref is version $lv, not $IMG_VERSION. Nothing was started." \
                                           "Das Image $ref hat die Version $lv, nicht $IMG_VERSION. Es wurde nichts gestartet.")"
  fi
  d=$(mktemp -d "${TMPDIR:-/tmp}/nuorb-img.XXXXXX")
  rc=0; check_image_attestation "$dig" "$tag" "$d" "$repo" || rc=$?
  rm -rf "$d"
  case "$rc" in
    0) ok "$(t "Image $dig is attested by the NuOrb image workflow for ${tag:-$IMG_VERSION} ($svc) (verified)" \
                 "Image $dig ist vom NuOrb-Image-Workflow für ${tag:-$IMG_VERSION} ($svc) attestiert (geprüft)")" ;;
    1) fail "$(t "The image of ${tag:-$IMG_VERSION} ($svc, $dig) has no valid attestation from $REPO. It was not started, please report this. Going back: install.sh --rollback" \
                 "Das Image von ${tag:-$IMG_VERSION} ($svc, $dig) hat keine gültige Attestierung von $REPO. Es wurde nicht gestartet, bitte melden. Zurück: install.sh --rollback")" ;;
    *) warn "$(t "WARNING: the image of ${tag:-$IMG_VERSION} ($svc, $dig) could not be verified (no current GitHub CLI gh or GitHub API not reachable). It is pinned to this digest, its origin is NOT verified." \
                   "WARNUNG: Das Image von ${tag:-$IMG_VERSION} ($svc, $dig) ließ sich nicht prüfen (keine aktuelle GitHub-CLI gh oder GitHub-API nicht erreichbar). Es ist auf diesen Digest festgelegt, seine Herkunft ist NICHT geprüft.")"
       # dieselbe Regel wie bei SHA256SUMS: Opt-out, Ja im Terminal, oder schon bestätigt (SHA256SUMS dieses Laufs)
       [ -n "${NUORB_LISTED_CONFIRMED:-}" ] || unverified_gate /dev/null ;;
  esac
  set_env "$var" "@$dig"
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
  # Der Schlüssel steht nie in der Befehlszeile des neuen Skripts (Review 3d Z10): Er kommt über einen Deskriptor, ohne
  # Datei. Nur wenn das Release --llm-key-file kennt, ein älteres bekommt die Argumente unverändert.
  if [ -n "$LLM_KEY" ] && grep -q -- '--llm-key-file' "$tmp/install.sh"; then
    local a skip=0 args=()
    for a in "${ORIG_ARGS[@]}"; do
      if [ "$skip" = 1 ]; then skip=0; continue; fi
      case "$a" in --llm-key|--llm-key-file) skip=1 ;; *) args+=("$a") ;; esac
    done
    exec 9< <(printf '%s\n' "$LLM_KEY")
    exec bash "$tmp/install.sh" "${args[@]}" --llm-key-file /dev/fd/9
  fi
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

# ------------------------------------------------------------------ v0.7.8: nur Neuinstallation, nur amd64
# Ab v0.7.8 gibt es kein Update älterer Versionen (Henry, 2026-12-03). Eine Installation einer älteren Generation (vor
# 0.7.8, ohne Zustands-Volume) bleibt unverändert: Abbruch, bevor etwas geschrieben wird (auch kein update.log). So
# auch, wenn die Update-Hilfe oder `update` einer älteren Version diesen Installer startet.
old_generation_check() {
  local v="" st=0 da=0
  "${DOCKER[@]}" volume inspect "${VOL_PREFIX}_state" >/dev/null 2>&1 && st=1
  "${DOCKER[@]}" volume inspect "${VOL_PREFIX}_data" >/dev/null 2>&1 && da=1
  [ -f "$DIR/.env" ] && v=$(get_env NUORB_VERSION)
  if [ -f "$DIR/.env" ] && [ -n "$v" ]; then
    state_era "$v" && return 0                    # die Version entscheidet, ein liegen gebliebenes Zustands-Volume nicht
  elif [ -f "$DIR/.env" ]; then
    { [ "$st" = 1 ] || [ "$da" = 0 ]; } && return 0   # ohne Version: neue Generation (--source --image) oder nie gelaufen
  else
    { [ "$da" = 1 ] && [ "$st" = 0 ]; } || return 0
  fi
  fail "$(t "This is a NuOrb installation of an older version (${v:-before 0.7.8, volume ${VOL_PREFIX}_data}). Version 0.7.8 is a new installation only, older versions are not updated. Nothing was changed." \
            "Hier ist NuOrb in einer älteren Version installiert (${v:-vor 0.7.8, Volume ${VOL_PREFIX}_data}). Version 0.7.8 gibt es nur als Neuinstallation, ältere Versionen werden nicht aktualisiert. Es wurde nichts geändert.")" \
       "$(t "Keep updating this installation with its own installer:" "Diese Installation weiter mit ihrem eigenen Installer aktualisieren:") curl -fsSL https://github.com/${REPO}/releases/download/v0.7.7/install.sh | bash" \
       "$(t "Install 0.7.8 next to it: another folder, name and ports, e.g." "0.7.8 daneben installieren: eigener Ordner, Name und Ports, z. B.") --dir ~/nuorb-neu --name nuorbneu --ports 9443,9444"
}
arch_check() {   # Images gibt es nur für amd64. Andere Rechner: früh und verständlich abbrechen, statt am Download zu scheitern
  { [ "$BUILD" = 1 ] || [ -n "$IMAGE" ]; } && return 0   # selbst gebaut oder eigenes Image: Architektur ist Sache des Nutzers
  case "$(uname -m)" in x86_64|amd64) return 0 ;; esac
  fail "$(t "NuOrb images exist for amd64 (x86_64) only, this machine is $(uname -m). Nothing was changed." \
            "NuOrb-Images gibt es nur für amd64 (x86_64), dieser Rechner ist $(uname -m). Es wurde nichts geändert.")" \
       "$(t "Build the images yourself from the source code instead: ./install.sh --build (from a checkout)" \
            "Stattdessen die Images selbst aus dem Quellcode bauen: ./install.sh --build (aus einem Checkout)")"
}

# ------------------------------------------------------------------ backup before an update, rollback
BACKUPS_KEEP=5
ulog() { mkdir -p "$DIR" && printf '%s %s\n' "$(date '+%F %T')" "$1" >> "$DIR/update.log" 2>/dev/null || true; }

# Ab v0.7.8 (Review A4): Daten- und Zustands-Volume gehören zusammen (gleicher Zeitpunkt, Container gestoppt). Lässt sich
# eines davon nicht sichern, bricht das Update ab, bevor etwas geändert wird: Eine halbe Sicherung würde die Rückkehr
# (von Hand oder automatisch durch die Update-Hilfe) mit nicht zusammenpassenden Ständen enden lassen.
backup_volume() {   # backup_volume data|state|coding BACKUP IMAGE: <name>_<vol> als BACKUP/<vol>.tar.gz
  local v="$1" b="$2" img="$3"
  if [ "$v" = data ]; then
    # Ohne cache/ und installs/: Zwischenspeicher und Laufzeiten von Hermes, die Hermes selbst wieder anlegt (sonst GB je Sicherung)
    "${DOCKER[@]}" run --rm --network none --user 0 --entrypoint sh -v "${VOL_PREFIX}_data:/d:ro" -v "$b:/b" "$img" \
      -c "tar czf /b/data.tar.gz --exclude=./cache --exclude=./installs -C /d . && chown $(id -u):$(id -g) /b/data.tar.gz && chmod 600 /b/data.tar.gz" >/dev/null 2>&1
  elif [ "$v" = coding ]; then
    # Coding-Gateway: Schlüssel, Sitzungen und Einstellungen. Ohne Projekte (Volume <name>_sandbox_work): Ein Update
    # ändert sie nicht, und eine Rückkehr dürfte deine Arbeit seitdem nicht zurückdrehen.
    "${DOCKER[@]}" run --rm --network none --user 0 --entrypoint sh -v "$(coding_prefix)_coding:/c:ro" -v "$b:/b" "$img" \
      -c "tar czf /b/coding.tar.gz --numeric-owner --exclude=./home/cache --exclude=./home/logs -C /c . && chown $(id -u):$(id -g) /b/coding.tar.gz && chmod 600 /b/coding.tar.gz" >/dev/null 2>&1
  else
    # NuOrbs Zustand (Admin-Zugang, Geräte, Zertifikate, Regeln) ohne Protokolle und Zwischenspeicher, Besitzer als Zahl
    # (die Benutzer heißen nicht in jeder Version gleich).
    "${DOCKER[@]}" run --rm --network none --user 0 --entrypoint sh -v "${VOL_PREFIX}_state:/s:ro" -v "$b:/b" "$img" \
      -c "tar czf /b/state.tar.gz --numeric-owner --exclude=./nuorb/logs --exclude=./hermes/logs --exclude=./hermes/cache --exclude='./.rolled-back-*' -C /s . && chown $(id -u):$(id -g) /b/state.tar.gz && chmod 600 /b/state.tar.gz" >/dev/null 2>&1
  fi
  [ -s "$b/$v.tar.gz" ] && gzip -t "$b/$v.tar.gz" 2>/dev/null
}

backup_abort() {   # backup_abort BACKUP WAS_RUNNING TEXT: halbe Sicherung entfernen, NuOrb wieder starten, abbrechen
  rm -rf -- "$1"
  [ -z "$2" ] || dc start nuorb >/dev/null 2>&1 || true
  ulog "backup failed ($3), update stopped"
  fail "$(t "Backup failed: $3. The update was stopped, nothing was changed." "Sicherung fehlgeschlagen: $3. Das Update wurde abgebrochen, es wurde nichts geändert.")" \
       "$(t "Without a backup (no way back): NUORB_NO_BACKUP=1" "Ohne Sicherung (dann ohne Rückweg): NUORB_NO_BACKUP=1")"
}

backup_before_update() {   # Einstellungen, Compose-Dateien, Daten- und Zustands-Volume sichern, bevor etwas geändert wird
  [ -f "$DIR/compose.yaml" ] && [ -f "$DIR/.env" ] || return 0      # Erstinstallation: nichts zu sichern
  [ "${NUORB_NO_BACKUP:-}" = 1 ] && return 0
  step "$(t "Backup before the update" "Sicherung vor dem Update")"
  local old b img v vols="" was_running=""
  old=$(get_env NUORB_VERSION); old="${old:-unknown}"
  b="$DIR/backups/$(date +%Y%m%d-%H%M%S)-$old"
  mkdir -p "$b" && chmod 700 "$DIR/backups" "$b"
  cp -p "$DIR/.env" "$DIR/compose.yaml" "$b/"
  [ -f "$DIR/compose.override.yaml" ] && cp -p "$DIR/compose.override.yaml" "$b/"
  [ -d "$DIR/sandbox" ] && cp -a "$DIR/sandbox" "$b/"
  # eigene Compose-Dateien im Ordner (andere Pfade verwaltet der Benutzer selbst)
  local f
  while IFS= read -r f; do
    case "$f" in ""|/*|*..*) ;; *) mkdir -p "$b/extra/$(dirname -- "$f")" && cp -p "$DIR/$f" "$b/extra/$f" ;; esac
  done < <(extra_compose_files)
  for v in data state; do   # state erst ab v0.7.8; fehlt es, ist die Sicherung eine von vor v0.7.8 (siehe restore_state)
    "${DOCKER[@]}" volume inspect "${VOL_PREFIX}_$v" >/dev/null 2>&1 && vols="$vols $v"
  done
  if coding_installed && "${DOCKER[@]}" volume inspect "$(coding_prefix)_coding" >/dev/null 2>&1; then vols="$vols coding"; fi
  if [ -n "$vols" ]; then
    # mit dem vorhandenen NuOrb-Image (kein zusätzlicher Download, außer es wurde entfernt), danach gehört die Datei dem Nutzer
    img=$(svc_image nuorb || true)
    if [ -z "$img" ] || ! "${DOCKER[@]}" image inspect "$img" >/dev/null 2>&1; then dc pull --quiet nuorb >/dev/null 2>&1 || true; fi
    if [ -z "$img" ] || ! "${DOCKER[@]}" image inspect "$img" >/dev/null 2>&1; then
      backup_abort "$b" "" "$(t "the image of the installed version (${img:-?}) is not available" "das Image der installierten Version (${img:-?}) ist nicht verfügbar")"
    fi
    was_running=$(dc ps -q nuorb 2>/dev/null | head -1 || true)
    [ -z "$was_running" ] || dc stop nuorb >/dev/null 2>&1 || true
    for v in $vols; do
      backup_volume "$v" "$b" "$img" || backup_abort "$b" "$was_running" "$v (volume)"
      ok "$(t "Volume saved:" "Volume gesichert:") $v ($(du -h "$b/$v.tar.gz" | cut -f1))"
    done
    [ -z "$was_running" ] || dc start nuorb >/dev/null 2>&1 || true
  fi
  ulog "backup $b (version $old, volumes:${vols:- none})"
  ok "$(t "Backup:" "Sicherung:") $b"
  local n; n=$(find "$DIR/backups" -mindepth 1 -maxdepth 1 -type d | wc -l)
  if [ "$n" -gt "$BACKUPS_KEEP" ]; then
    find "$DIR/backups" -mindepth 1 -maxdepth 1 -type d | sort | head -n $((n - BACKUPS_KEEP)) | while IFS= read -r d; do rm -rf -- "$d"; done
  fi
}

state_era() {   # state_era VERSION: 0, wenn diese Version das Zustands-Volume nutzt (ab 0.7.8, Vorabversionen, eigene Builds)
  local v="${1#v}"
  case "$v" in dev-*) return 0 ;; esac
  [[ "$v" =~ ^([0-9]{1,4})\.([0-9]{1,4})\.([0-9]{1,4})(-dev\.[0-9]{1,4})?$ ]] || return 1
  [ "$(printf '%s\n' 0.7.8 "${v%%-*}" | sort -V | head -1)" = 0.7.8 ]
}
restore_state() {   # restore_state BACKUP IMAGE: Zustands-Volume (ab v0.7.8) wie zur Zeit der Sicherung
  local b="$1" img="$2" ts
  if [ -f "$b/state.tar.gz" ]; then
    "${DOCKER[@]}" run --rm --network none --user 0 --entrypoint sh -v "${VOL_PREFIX}_state:/s" -v "$b:/b:ro" "$img" \
      -c 'find /s -mindepth 1 -maxdepth 1 ! -name ".rolled-back-*" -exec rm -rf {} + && tar xzf /b/state.tar.gz --numeric-owner -C /s' \
      || fail "$(t "Restoring the state failed. The backup is still in $b." "Wiederherstellen des Zustands fehlgeschlagen. Die Sicherung liegt weiter in $b.")"
    ok "$(t "State restored" "Zustand wiederhergestellt")"
  elif state_era "$(sed -n 's/^NUORB_VERSION=//p' "$b/.env" 2>/dev/null | tail -n 1)"; then
    # Die gesicherte Version nutzt schon das Zustands-Volume, nur der Installer, der gesichert hat, kannte es nicht
    # (Beispiel: der Einzeiler von v0.7.7 über einer Vorabversion). Der Zustand gehört dann zu genau dieser Version: bleibt.
    warn "$(t "This backup has no copy of the state volume (made by an older installer). The state stays as it is." \
              "Diese Sicherung enthält keine Kopie des Zustands-Volumes (von einem älteren Installer). Der Zustand bleibt, wie er ist.")"
  elif "${DOCKER[@]}" volume inspect "${VOL_PREFIX}_state" >/dev/null 2>&1; then
    # Sicherung einer Version vor v0.7.8: die alte Version nutzt /opt/data/nuorb. Den Stand im Zustands-Volume beiseite
    # legen (nicht löschen), damit das nächste Update auf v0.7.8 den dann aktuellen alten Ordner neu übernimmt.
    ts=$(date +%Y%m%d-%H%M%S)
    "${DOCKER[@]}" run --rm --network none --user 0 --entrypoint sh -v "${VOL_PREFIX}_state:/s" "$img" \
      -c "mkdir -m 700 /s/.rolled-back-$ts && find /s -mindepth 1 -maxdepth 1 ! -name '.rolled-back-*' -exec mv -t /s/.rolled-back-$ts {} +" \
      && ok "$(t "State of the newer version set aside" "Zustand der neueren Version beiseitegelegt") (${VOL_PREFIX}_state/.rolled-back-$ts)" \
      || warn "$(t "The state of the newer version could not be set aside." "Der Zustand der neueren Version ließ sich nicht beiseitelegen.")"
  fi
}

leftover_volumes() {   # Neuinstallation (keine .env in $DIR), aber Volumes einer früheren Installation sind noch da
  [ -f "$DIR/.env" ] && return 0
  local v found="" wd here
  # Zweite Instanz (Review A4): Gehört der Name schon einer Installation in einem anderen Ordner, würde diese hier ihren
  # Container und ihre Volumes verlieren. Abbrechen statt übernehmen.
  wd=$("${DOCKER[@]}" inspect "$NAME" --format '{{index .Config.Labels "com.docker.compose.project.working_dir"}}' 2>/dev/null || true)
  here=$(cd -P -- "$DIR" 2>/dev/null && pwd -P || printf '%s' "$DIR")
  if [ -n "$wd" ] && [ "$wd" != "<no value>" ] && [ "$wd" != "$here" ] && [ "$wd" != "$DIR" ]; then
    fail "$(t "The name $NAME belongs to the NuOrb installation in $wd. Nothing was changed." "Der Name $NAME gehört zur NuOrb-Installation in $wd. Es wurde nichts geändert.")" \
         "$(t "Second instance: choose its own name, e.g. --name nuorb2 --ports 9443,9444" "Zweite Instanz: eigenen Namen wählen, z. B. --name nuorb2 --ports 9443,9444")"
  fi
  for v in data state; do
    "${DOCKER[@]}" volume inspect "${VOL_PREFIX}_$v" >/dev/null 2>&1 && found="$found ${VOL_PREFIX}_$v"
  done
  [ -n "$found" ] || return 0
  warn "$(t "Data of an earlier NuOrb installation found (volumes:$found)." "Daten einer früheren NuOrb-Installation gefunden (Volumes:$found).")"
  warn "$(t "The new installation uses them: same admin password, paired phones, certificates, memory." \
            "Die neue Installation übernimmt sie: gleiches Admin-Passwort, gekoppelte Smartphones, Zertifikate, Gedächtnis.")"
  cmdline "$(t "# to start fresh instead (deletes them):" "# stattdessen frisch beginnen (löscht sie):") docker volume rm$found"
  ulog "fresh install with existing volumes:$found"
  confirm "$(t "Continue with the existing data?" "Mit den vorhandenen Daten weitermachen?")" y || exit 0
}

lock_state() {   # lock_state IMAGE: Zustand beider Sperren im Zustands-Volume, nur lesend, als root, ohne Netz.
  # Ausgabe "NUORB-LOCKS gate=<..> dev=<..>". gate: open, first (nie angelegt, keine Marke), locked, lost (Marke da,
  # Datei weg), unclear. dev: open (auch: noch nie eine Liste), locked, lost (Sperrdatei ohne Liste), unclear.
  # Gleiche Regeln wie nuorb_llmproxy.check_gate und nuorb_devices._used/load.
  "${DOCKER[@]}" run --rm --network none --user 0 --entrypoint sh -v "${VOL_PREFIX}_state:/s:ro" "$1" -c '
    g=/s/nuorb/llmproxy/send.gate; m=/s/.send-gate; l=/s/nuorb/config/devices.json.lock; d=/s/nuorb/config/devices.json
    if [ -L "$g" ]; then gate=locked
    elif [ -f "$g" ]; then
      a=$(stat -c "%a %u %h" "$g" 2>/dev/null) || a=""; o=$(stat -c %u /s/nuorb/llmproxy 2>/dev/null) || o=""
      if [ -z "$a" ] || [ -z "$o" ]; then gate=unclear; elif [ "$a" = "600 $o 1" ]; then gate=open; else gate=locked; fi
    elif [ -e "$g" ]; then gate=locked
    elif [ -e "$m" ] || [ -L "$m" ]; then gate=lost
    else gate=first; fi
    dev=open
    if [ -L "$l" ] || { [ -e "$l" ] && [ ! -f "$l" ]; }; then dev=unclear
    elif [ -f "$l" ]; then
      a=$(stat -c %A "$l" 2>/dev/null) || a=""
      case "$a" in "") dev=unclear ;; ??w*) [ -e "$d" ] || [ -L "$d" ] || dev=lost ;; *) dev=locked ;; esac
    fi
    printf "NUORB-LOCKS gate=%s dev=%s\n" "$gate" "$dev"' 2>/dev/null
}

check_locks() {   # vor jeder Änderung der Rückkehr: Würde sie eine gesetzte Sperre aufheben? (Review C1)
  # Die Sicherung stammt von vor dem Update, ihre Sperren sind offen und alte Zugänge und Geräte noch gültig. Wer jetzt
  # zurückkehrt, ohne die Sperren zu klären, lässt sie wieder zu. Scheitert die Prüfung selbst: wie gesperrt.
  "${DOCKER[@]}" volume inspect "${VOL_PREFIX}_state" >/dev/null 2>&1 || return 0   # vor v0.7.8: keine Sperren
  local img out gate="unclear" dev="unclear" bad=""
  img=$(svc_image nuorb || true)
  if [ -n "$img" ] && "${DOCKER[@]}" image inspect "$img" >/dev/null 2>&1; then
    out=$(lock_state "$img" | grep -E '^NUORB-LOCKS gate=[a-z]+ dev=[a-z]+$' | head -1 || true)
    if [ -n "$out" ]; then gate=${out#*gate=}; gate=${gate%% *}; dev=${out#*dev=}; fi
  fi
  case "$gate" in open|first) ;; *) bad="$(t "send lock of the LLM proxy (send.gate): $gate" "Sendesperre des LLM-Proxys (send.gate): $gate")" ;; esac
  case "$dev" in open) ;; *) bad="$bad${bad:+; }$(t "device lock (devices.json.lock): $dev" "Gerätesperre (devices.json.lock): $dev")" ;; esac
  [ -n "$bad" ] || return 0
  ulog "rollback: lock check: gate=$gate dev=$dev"
  warn "$(t "A lock is set or its state is unclear: $bad" "Eine Sperre ist gesetzt oder ihr Zustand ist unklar: $bad")"
  warn "$(t "Going back restores the state from before the update. There the locks are open and old access and devices are valid again." \
            "Die Rückkehr stellt den Zustand von vor dem Update wieder her. Dort sind die Sperren offen, alte Zugänge und Geräte wieder gültig.")"
  warn "$(t "First release the lock properly: admin panel, AI access (revoke all access, allow sending again), devices:" \
            "Zuerst die Sperre richtig aufheben: Admin-Panel, KI-Zugänge (alle Zugänge widerrufen, Senden wieder erlauben), Geräte:")"
  cmdline "docker exec -u nuorb $NAME /opt/nuorb/venv/bin/python -I /opt/nuorb/app/nuorb_devices.py unlock --confirm"
  if [ "$YES" = 1 ] || [ -z "$TTY" ] || ! confirm "$(t "Go back anyway, possibly lifting the lock? (a way out if the container does not start)" \
       "Trotzdem zurückkehren und die Sperre möglicherweise aufheben? (Ausweg, wenn der Container nicht mehr startet)")" n; then
    fail "$(t "Rollback stopped, nothing was changed. Release the lock first (see above), then run --rollback again." \
              "Rückkehr abgebrochen, es wurde nichts geändert. Zuerst die Sperre aufheben (siehe oben), dann --rollback erneut.")"
  fi
  ulog "rollback: continued despite lock ($bad)"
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
  # Erst prüfen, dann ändern: Daten und Zustand werden nur zusammen zurückgeschrieben (Review A4)
  local f
  for f in .env compose.yaml; do [ -f "$b/$f" ] || fail "$(t "The backup $b is incomplete ($f missing). Nothing was changed." "Die Sicherung $b ist unvollständig ($f fehlt). Es wurde nichts geändert.")"; done
  for f in data.tar.gz state.tar.gz coding.tar.gz; do
    [ ! -e "$b/$f" ] || gzip -t "$b/$f" 2>/dev/null \
      || fail "$(t "The backup $b is damaged ($f). Nothing was changed." "Die Sicherung $b ist beschädigt ($f). Es wurde nichts geändert.")"
  done
  if [ -f "$b/state.tar.gz" ] && [ ! -f "$b/data.tar.gz" ]; then
    fail "$(t "The backup $b has the state but not the data. Nothing was changed." "Die Sicherung $b enthält den Zustand, aber nicht die Daten. Es wurde nichts geändert.")"
  fi
  check_locks   # vor der ersten Änderung (Review C1)
  cp -p "$b/.env" "$b/compose.yaml" "$DIR/"
  if [ -f "$b/compose.override.yaml" ]; then cp -p "$b/compose.override.yaml" "$DIR/"; 
  elif own_override; then rm -f "$DIR/compose.override.yaml"; fi
  # Das Overlay gehört zu genau dieser Version. War Coding damals aus, bleibt der Ordner liegen und wirkt nicht (COMPOSE_FILE).
  if [ -d "$b/sandbox" ]; then rm -rf -- "${DIR:?}/sandbox"; cp -a "$b/sandbox" "$DIR/"; fi
  [ ! -d "$b/extra" ] || cp -a "$b/extra/." "$DIR/"
  if [ -f "$b/data.tar.gz" ]; then
    dc stop nuorb >/dev/null 2>&1 || true
    img=$(svc_image nuorb || true)
    "${DOCKER[@]}" image inspect "$img" >/dev/null 2>&1 || dc pull --quiet nuorb \
      || fail "$(t "The image of the old version is not available." "Das Image der alten Version ist nicht verfügbar.")"
    "${DOCKER[@]}" run --rm --network none --user 0 --entrypoint sh -v "${VOL_PREFIX}_data:/d" -v "$b:/b:ro" "$img" \
      -c 'find /d -mindepth 1 -maxdepth 1 ! -name cache ! -name installs -exec rm -rf {} + && tar xzf /b/data.tar.gz -C /d' \
      || fail "$(t "Restoring the data failed. The backup is still in $b." "Wiederherstellen der Daten fehlgeschlagen. Die Sicherung liegt weiter in $b.")"
    ok "$(t "Data restored" "Daten wiederhergestellt")"
    restore_state "$b" "$img"
    if [ -f "$b/coding.tar.gz" ]; then
      "${DOCKER[@]}" run --rm --network none --user 0 --entrypoint sh -v "$(coding_prefix)_coding:/c" -v "$b:/b:ro" "$img" \
        -c 'find /c -mindepth 1 -maxdepth 1 -exec rm -rf {} + && tar xzf /b/coding.tar.gz --numeric-owner -C /c' \
        || fail "$(t "Restoring the coding data failed. The backup is still in $b." "Wiederherstellen der Coding-Daten fehlgeschlagen. Die Sicherung liegt weiter in $b.")"
      ok "$(t "Coding data restored (projects unchanged)" "Coding-Daten wiederhergestellt (Projekte unverändert)")"
    fi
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

# control/ ist im Container beschreibbar (root dort hat DAC_OVERRIDE): Unterordner und Dateien darin können jederzeit
# Symlinks sein. Darum nichts darin per Pfad öffnen, sondern im geprüften Ordner arbeiten und nur per rename ersetzen.
ctl_dir() {   # ctl_dir SUB CMD...: CMD inside control/SUB, only if that really is the folder (no symlink, not moved)
  local real
  real="$(cd -P -- "$DIR" && pwd -P)/control/$1" || return 1
  shift
  ( cd -P -- "$real" 2>/dev/null && [ "$(pwd -P)" = "$real" ] && "$@" )
}
ctl_publish() {   # ctl_publish NAME TEXT: control/status/NAME ersetzen (Zwischendatei im privaten Ordner der Hilfe)
  local p="$DIR/.update-helper" tmp
  [ -d "$p" ] && [ ! -L "$p" ] || return 1
  tmp=$(mktemp "$p/.publish.XXXXXX") || return 1
  printf '%s\n' "$2" > "$tmp" && chmod 644 "$tmp" && ctl_dir status mv -fT -- "$tmp" "$1" && return 0
  rm -f "$tmp"; return 1
}

gh_usable() {   # gh_usable GH: a GitHub CLI that can verify like check_attestation wants (old distro packages cannot)
  local help
  command -v "$1" >/dev/null 2>&1 || return 1
  help=$(GH_PROMPT_DISABLED=1 "$1" attestation verify --help 2>/dev/null) || return 1
  case "$help" in *--source-ref*) ;; *) return 1 ;; esac
  case "$help" in *--deny-self-hosted-runners*) ;; *) return 1 ;; esac
  case "$help" in *--signer-workflow*) return 0 ;; *) return 1 ;; esac
}
# Proxmox-LXC (Review Runde 2, N1): Das Kommando update älterer Container ruft install.sh mit --yes auf, dort gibt es
# meist keine gh. In so einem Container (erkennbar an /usr/local/lib/nuorb/release.sh von ct-setup.sh, als root, mit
# apt) holt install.sh gh aus dem apt-Repo von cli.github.com, Schlüssel per Fingerabdruck geprüft. Dieselbe Liste
# steht in proxmox/ct-setup.sh (ein Test vergleicht sie). Scheitert es: Repo und Schlüssel wieder weg, weiter ohne gh.
NUORB_GH_KEY_URL="https://cli.github.com/packages/githubcli-archive-keyring.gpg"
NUORB_GH_KEY_FPRS="7F38BBB59D064DBCB3D84D725612B36462313325 2C6106201985B60E6C7AC87323F3D4EA75716059"   # aktueller zuerst
NUORB_GH_ROOT="${NUORB_GH_ROOT:-}"   # nur Tests: Wurzel für /etc/apt
write_gh_pin() {   # write_gh_pin FILE: apt nimmt von cli.github.com nur gh, kein dist-upgrade ersetzt dort Systempakete
  local pref="$1"
  printf '%s\n' "# NuOrb: from cli.github.com only gh, never other packages (written by install.sh)" \
    "Package: gh" "Pin: origin cli.github.com" "Pin-Priority: 500" "" \
    "Package: *" "Pin: origin cli.github.com" "Pin-Priority: 100" > "$pref" || return 1
}
lxc_ensure_gh() {   # lxc_ensure_gh: rc 0, wenn danach eine geeignete gh da ist
  local tmp key="$NUORB_GH_ROOT/etc/apt/keyrings/githubcli-archive-keyring.gpg"
  local list="$NUORB_GH_ROOT/etc/apt/sources.list.d/github-cli.list" fprs f good=0
  local pref="$NUORB_GH_ROOT/etc/apt/preferences.d/nuorb-github-cli"   # Pinning: von dort nur gh (Review F3)
  # Quelle schon da (auch von Hand nach der Anleitung von cli.github.com): Pinning nachziehen
  # (nur im NuOrb-LXC als root; auf anderen Rechnern ändert install.sh die apt-Einstellungen nie)
  [ -r "${NUORB_LXC_MARK:-/usr/local/lib/nuorb/release.sh}" ] && [ "$(id -u)" = 0 ] || return 1
  if [ -f "$list" ] && [ ! -f "$pref" ]; then install -d -m 0755 "${pref%/*}" && write_gh_pin "$pref" || true; fi
  gh_usable gh && return 0
  command -v apt-get >/dev/null 2>&1 && command -v gpg >/dev/null 2>&1 || return 1
  step "$(t "Installing the GitHub CLI gh (cli.github.com) for the origin check" "GitHub-CLI gh (cli.github.com) für die Herkunftsprüfung installieren")"
  tmp=$(mktemp -d "${TMPDIR:-/tmp}/nuorb-gh.XXXXXX") || return 1
  if curl -fsSL --retry 3 "$NUORB_GH_KEY_URL" -o "$tmp/key.gpg"; then
    fprs=$(GNUPGHOME="$tmp" gpg --batch --show-keys --with-colons "$tmp/key.gpg" 2>/dev/null \
             | awk -F: '$1 == "pub" {p = 1; next} $1 == "fpr" && p {print $10; p = 0}') || fprs=""
    good=1
    [ -n "$fprs" ] || good=0
    for f in $fprs; do case " $NUORB_GH_KEY_FPRS " in *" $f "*) ;; *) good=0 ;; esac; done   # nur bekannte Schlüssel
    case "$fprs" in *"${NUORB_GH_KEY_FPRS%% *}"*) ;; *) good=0 ;; esac                          # der aktuelle dabei
  fi
  if [ "$good" = 1 ] && install -d -m 0755 "${key%/*}" "${list%/*}" "${pref%/*}" && write_gh_pin "$pref" \
     && install -m 0644 "$tmp/key.gpg" "$key" \
     && printf 'deb [arch=%s signed-by=%s] https://cli.github.com/packages stable main\n' \
          "$(dpkg --print-architecture)" "/etc/apt/keyrings/githubcli-archive-keyring.gpg" > "$list" \
     && apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq gh >/dev/null && gh_usable gh; then
    rm -rf "$tmp"
    ok "$(t "GitHub CLI gh installed" "GitHub-CLI gh installiert")"
    return 0
  fi
  rm -f "$list" "$key" "$pref"; rm -rf "$tmp"
  warn "$(t "Could not install the GitHub CLI gh from cli.github.com (key fingerprint unknown or no connection). Install it by hand: https://github.com/cli/cli/blob/trunk/docs/install_linux.md" \
            "Die GitHub-CLI gh ließ sich nicht von cli.github.com installieren (Fingerabdruck des Schlüssels unbekannt oder keine Verbindung). Von Hand installieren: https://github.com/cli/cli/blob/trunk/docs/install_linux.md")"
  return 1
}
# Ab v0.7.8 (Review A5) spielt die Hilfe als root nur ein, was eine aktuelle GitHub-CLI kryptografisch geprüft hat.
# Ohne gh wird die Hilfe trotzdem installiert (sie lehnt dann ab), aber helper.json nicht veröffentlicht: Das Panel
# zeigt den Befehl statt des Knopfs. NUORB_REQUIRE_ATTESTATION=0 beim Installieren schaltet die Pflicht ab (in die
# Unit geschrieben, Warnung), ein erneuter Lauf ohne die Variable schaltet sie wieder ein.
setup_update_helper() {
  [ "$PANEL_UPDATE" = 1 ] || { ctl_dir status rm -f -- helper.json 2>/dev/null || true; return 0; }
  command -v systemctl >/dev/null 2>&1 || { warn "$(t "No systemd: updates from the admin panel are not available, it shows the command instead." \
                                                         "Kein systemd: Updates aus dem Admin-Panel gehen hier nicht, es zeigt stattdessen den Befehl.")"; return 0; }
  if [ "${DOCKER[0]}" = sudo ]; then
    warn "$(t "Docker needs sudo here: updates from the admin panel are not available, it shows the command instead." \
              "Docker braucht hier sudo: Updates aus dem Admin-Panel gehen nicht, es zeigt stattdessen den Befehl.")"
    return 0
  fi
  [ "$YES" = 1 ] || confirm "$(t "Allow updates from the admin panel (button Update now)?" "Updates aus dem Admin-Panel erlauben (Knopf Jetzt aktualisieren)?")" y || return 0
  local c="$DIR/control" bin unitdir scope="--user" kind target=default.target sub
  kind=$(install_kind)
  mkdir -p "$c" "$DIR/bin"
  chmod 755 "$c"                                 # der Ordner selbst liegt auf dem Rechner, nur sein Inhalt ist im Container
  [ -e "$DIR/.update-helper" ] || [ -L "$DIR/.update-helper" ] || mkdir -m 700 "$DIR/.update-helper"
  for sub in request status; do
    if [ -L "$c/$sub" ] || { [ -e "$c/$sub" ] && [ ! -d "$c/$sub" ]; }; then rm -f -- "${c:?}/$sub"; fi
    mkdir -p "$c/$sub"
  done
  ctl_dir status chmod 755 . || true
  ctl_dir status rm -f -- .lock last-id last-run || true   # Zustand der Hilfe liegt ab v0.7.8 in .update-helper/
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
    "Environment=\"HOME=$HOME\"" "ExecStart=\"$bin\" --dir \"$DIR\" --name $NAME" "Nice=10" "TimeoutStartSec=2h" \
    > "$unitdir/$NAME-update.service"
  if [ "${NUORB_REQUIRE_ATTESTATION:-}" = 0 ]; then
    printf '%s\n' "# WARNING: origin of updates NOT verified cryptographically (NUORB_REQUIRE_ATTESTATION=0 at install time)" \
      "Environment=\"NUORB_REQUIRE_ATTESTATION=0\"" >> "$unitdir/$NAME-update.service"
  fi
  local verify=gh
  if ! gh_usable "${NUORB_GH:-gh}"; then
    if [ "${NUORB_REQUIRE_ATTESTATION:-}" = 0 ]; then
      verify=listed
      warn "$(t "WARNING: NUORB_REQUIRE_ATTESTATION=0. Updates from the admin panel run as root WITHOUT a cryptographic check of their origin (only checksum and a listed attestation). Run the installer again without the variable to switch the check back on." \
                "WARNUNG: NUORB_REQUIRE_ATTESTATION=0. Updates aus dem Admin-Panel laufen als root OHNE kryptografische Prüfung der Herkunft (nur Prüfsumme und gelistete Attestierung). Erneut installieren ohne die Variable schaltet die Prüfung wieder ein.")"
    else
      verify=""
      warn "$(t "Updates from the admin panel need a current GitHub CLI (gh with 'gh attestation verify', https://cli.github.com, no login) to verify each release before it runs as root. Not found or too old (distribution packages often are): the admin panel shows the update command instead. Install gh, then run the installer again." \
                "Updates aus dem Admin-Panel brauchen eine aktuelle GitHub-CLI (gh mit 'gh attestation verify', https://cli.github.com, ohne Anmeldung), damit jedes Release vor dem Lauf als root geprüft wird. Nicht gefunden oder zu alt (Pakete der Distribution sind es oft): Das Admin-Panel zeigt stattdessen den Befehl. gh installieren, dann den Installer erneut ausführen.")"
    fi
  fi
  # shellcheck disable=SC2086
  if systemctl $scope daemon-reload 2>/dev/null && systemctl $scope enable --now "$NAME-update.path" >/dev/null 2>&1; then
    set_env NUORB_INSTALL_KIND "$kind"
    if [ -z "$verify" ]; then   # die Hilfe läuft (und lehnt jede Anforderung ab), das Panel zeigt den Befehl
      ctl_dir status rm -f -- helper.json || true
      return 0
    fi
    ctl_publish helper.json "$(printf '{"variant":"%s","version":1,"auto_rollback":%s}' "$kind" \
      "$([ "${NUORB_AUTO_ROLLBACK:-1}" = 1 ] && echo true || echo false)")" \
      || warn "$(t "control/status is not a plain folder, the admin panel shows the command instead." \
                   "control/status ist kein normaler Ordner, das Admin-Panel zeigt stattdessen den Befehl.")"
    ok "$(t "Updates from the admin panel: on" "Updates aus dem Admin-Panel: an") ($NAME-update.path)"
    if [ -n "$scope" ] && ! loginctl show-user "$(id -un)" -p Linger 2>/dev/null | grep -q yes; then
      loginctl enable-linger "$(id -un)" 2>/dev/null \
        || warn "$(t "Without lingering the helper only runs while you are logged in. Fix:" "Ohne Lingering läuft die Hilfe nur, solange du angemeldet bist. Abhilfe:") sudo loginctl enable-linger $(id -un)"
    fi
  else
    warn "$(t "The update helper could not be started (systemd). The admin panel shows the command instead." \
              "Die Update-Hilfe ließ sich nicht starten (systemd). Das Admin-Panel zeigt stattdessen den Befehl.")"
    ctl_dir status rm -f -- helper.json || true
  fi
}

# ------------------------------------------------------------------ files
# Erst alles in einen Zwischenordner laden und prüfen, dann übernehmen: Fehlt eine Datei im Release oder passt sie nicht,
# bleibt die alte Installation vollständig.
fetch_files() {
  step "$(t "Preparing $DIR" "$DIR vorbereiten")"
  mkdir -p "$DIR" "$DIR/control"   # Bind-Quelle anlegen, sonst legt Docker sie als root an (Löschen ginge dann nicht)
  local f src
  STAGE=$(mktemp -d "$DIR/.stage.XXXXXX")
  if [ -n "$SOURCE" ]; then
    for f in compose.yaml .env.example README.md; do cp "$SOURCE/$f" "$STAGE/$f"; done
  else
    resolve_release
    release_file compose.yaml "$STAGE/compose.yaml"
    release_file env.example "$STAGE/.env.example"
    release_file README.md "$STAGE/README.md"
  fi
  if [ "$CODING" = 1 ]; then
    mkdir -p "$STAGE/sandbox/egress"
    for f in compose.sandbox.yaml uds-relay.py ssh_config.nuorb-sandbox.conf egress/allowlist.txt; do
      if [ -n "$SOURCE" ]; then cp "$SOURCE/sandbox/$f" "$STAGE/sandbox/$f"; else release_file "${f##*/}" "$STAGE/sandbox/$f"; fi
    done
  fi
  for f in compose.yaml .env.example README.md; do mv -f -- "$STAGE/$f" "$DIR/$f"; done
  if [ -n "$SOURCE" ]; then src="$SOURCE"; else src="$RELEASE, $(t "checksums ok" "Prüfsummen ok")"; fi
  ok "compose.yaml, .env.example, README.md ($src)"
  if [ "$CODING" = 1 ]; then
    mkdir -p "$DIR/sandbox/egress"
    for f in compose.sandbox.yaml uds-relay.py ssh_config.nuorb-sandbox.conf; do mv -f -- "$STAGE/sandbox/$f" "$DIR/sandbox/$f"; done
    # Die Liste der erlaubten Ziele darf man anpassen: eine geänderte bleibt, die neue liegt daneben
    f="$DIR/sandbox/egress/allowlist.txt"
    if [ ! -f "$f" ] || cmp -s "$STAGE/sandbox/egress/allowlist.txt" "$f"; then mv -f -- "$STAGE/sandbox/egress/allowlist.txt" "$f"
    else
      mv -f -- "$STAGE/sandbox/egress/allowlist.txt" "$f.new"
      warn "$(t "Keeping your list of allowed targets: $f (the new default is in allowlist.txt.new)" \
                "Deine Liste der erlaubten Ziele bleibt: $f (die neue Vorgabe liegt in allowlist.txt.new)")"
    fi
    # Fest, egal welche umask hier gilt: Diese Dateien lesen andere Benutzer in den Containern, schreiben darf sie nur der Besitzer
    chmod 755 "$DIR/sandbox" "$DIR/sandbox/egress"
    chmod 644 "$DIR"/sandbox/{compose.sandbox.yaml,uds-relay.py,ssh_config.nuorb-sandbox.conf} "$f"
    ok "Coding: $DIR/sandbox/"
  fi
  rm -rf -- "$STAGE"; STAGE=""
  # zweite Instanz bzw. Entwicklungs-Image: eigene Namen über compose.override.yaml
  if needs_override; then
    {
      echo "# Written by install.sh ($(date +%F)). Do not edit, run the installer again instead."
      [ "$NAME" != nuorb ] && echo "name: $NAME"
      echo "services:"
      echo "  nuorb:"
      [ "$NAME" != nuorb ] && echo "    container_name: $NAME"
      if [ -n "$IMAGE" ]; then echo "    image: $IMAGE"; echo "    pull_policy: never"; fi
      if [ "$VOL_PREFIX" != nuorb ]; then
        echo "volumes:"
        for v in data models state ollama; do printf '  %s:\n    name: %s_%s\n' "$v" "$VOL_PREFIX" "$v"; done
      fi
    } > "$DIR/compose.override.yaml"
    ok "compose.override.yaml ($NAME)"
  elif [ -f "$DIR/compose.override.yaml" ] && own_override; then rm -f "$DIR/compose.override.yaml"; fi   # nie eine eigene Datei
}

write_compose_files() {   # COMPOSE_FILE in der .env: NuOrb, eigene Namen, Coding, dann eigene Dateien des Benutzers
  local list="compose.yaml" f extra
  [ -f "$DIR/compose.override.yaml" ] && list="$list:compose.override.yaml"
  if [ "$CODING" = 1 ]; then
    list="$list:$CODING_FILE"
    # Den Namen bei einer vorhandenen Installation nie ändern: Daran hängen die Coding-Daten und die Projekte
    if ! coding_installed && [ -z "$(get_env NUORB_SANDBOX_PREFIX)" ]; then set_env NUORB_SANDBOX_PREFIX "$NAME"; fi
  fi
  extra=$(extra_compose_files)
  while IFS= read -r f; do [ -z "$f" ] || list="$list:$f"; done <<< "$extra"
  # Ohne Coding und ohne eigene Dateien findet Compose die Dateien selbst, außer die Zeile gibt es schon
  if [ "$CODING" = 1 ] || [ -n "$(get_env COMPOSE_FILE)" ]; then set_env COMPOSE_FILE "$list"; fi
  if [ "$CODING" = 1 ]; then ok "$(t "Coding: on" "Coding: an")"; fi
}

# ------------------------------------------------------------------ settings (.env)
detect_ip() {
  local ip
  ip=$(ip -4 route get 1.1.1.1 2>/dev/null | sed -n 's/.* src \([0-9.]*\).*/\1/p' | head -1 || true)
  [ -n "$ip" ] || ip=$(hostname -I 2>/dev/null | awk '{print $1}' || true)
  printf '%s' "$ip"
}
set_env() {   # set_env KEY VALUE  (in $DIR/.env)
  # Nur eingebaute Befehle sehen den Wert: Er steht nie in der Prozessliste und bleibt wörtlich, auch mit \n (Review
  # 3d Z10; awk -v tat beides nicht). Echte Zeilenumbrüche werden abgelehnt, sie ergäben weitere Einstellungen.
  # Atomar: Kopie im selben Ordner, dann umbenennen. cp -p übernimmt Rechte und Besitzer. Geht das nicht: Abbruch.
  local f="$DIR/.env" k="$1" v="$2" tmp line found=0 bad=0
  case "$v" in *$'\n'*|*$'\r'*) fail "$(t "$k: line breaks are not allowed, nothing was changed." "$k: Zeilenumbrüche sind nicht erlaubt, es wurde nichts geändert.")" ;; esac
  [ -L "$f" ] && f=$(readlink -f "$f")
  [ -e "$f" ] || ( umask 077; : > "$f" )
  tmp=$(mktemp "${f%/*}/.env.XXXXXX") || fail "$(t "Cannot write $f." "$f lässt sich nicht schreiben.")"
  if cp -p -- "$f" "$tmp" && [ "$(stat -c %u:%g:%a "$f")" = "$(stat -c %u:%g:%a "$tmp")" ]; then
    {
      while IFS= read -r line || [ -n "$line" ]; do
        case "$line" in "$k="*) line="$k=$v"; found=1 ;; esac
        printf '%s\n' "$line" || { bad=1; break; }
      done < "$f"
      if [ "$found" = 0 ]; then printf '%s=%s\n' "$k" "$v" || bad=1; fi
    } > "$tmp" || bad=1
    if [ "$bad" = 0 ] && mv -f -- "$tmp" "$f"; then return 0; fi
  fi
  rm -f -- "$tmp"
  fail "$(t "Cannot update $f (disk full, owner or permissions?), nothing was changed." "$f lässt sich nicht ändern (Speicher voll, Besitzer oder Rechte?), es wurde nichts geändert.")"
}
get_env() { sed -n "s/^$1=//p" "$DIR/.env" 2>/dev/null | tail -1 || true; }   # ohne .env leer (set -e, pipefail)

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
llm_curl() {  # llm_curl KEY curl-Argumente...: für den Sprachmodell-Server, mit oder ohne Schlüssel (KEY leer)
  # -q (muss zuerst stehen): ~/.curlrc nicht lesen. --noproxy: kein Proxy aus der Umgebung, er sähe den Schlüssel.
  # Die Kopfzeile kommt über stdin (printf ist eingebaut), so steht der Schlüssel nie in der Prozessliste. Kein
  # Here-String: ältere Bash-Versionen legen dafür eine Zwischendatei an. Das alles kann schon curl 7.x (Debian 11).
  local k="$1"; shift
  if [ -z "$k" ]; then curl -q --noproxy '*' "$@"; return; fi
  case "$k" in *$'\n'*|*$'\r'*) return 2 ;; esac
  k=${k//\\/\\\\}; k=${k//\"/\\\"}
  printf 'header = "Authorization: Bearer %s"\n' "$k" | curl -q --noproxy '*' -K - "$@"
}
llm_probe() {  # llm_probe BASE [KEY] -> "TYP|SERVER|HTTP"  (TYP ollama|openai|"", HTTP von /v1/models)
  local b="$1" k="${2:-}" code body
  # Merkmale immer am JSON prüfen: manche Web-Apps beantworten jeden Pfad mit HTML und Status 200
  if llm_curl "" -fsS -m 3 "$b/api/version" 2>/dev/null | grep -q '"version"' && llm_curl "" -fsS -m 3 "$b/api/tags" 2>/dev/null | grep -q '"models"'; then
    echo "ollama|Ollama|200"; return
  fi
  body=$(llm_curl "$k" -s -m 4 -w '\n%{http_code}' "$b/v1/models" 2>/dev/null || true)
  code=${body##*$'\n'}; body=${body%$'\n'*}
  case "$code" in
    401|403) echo "openai|OpenAI-kompatibel|$code"; return ;;
    200) printf '%s' "$body" | grep -q '"data"' || { echo "||nojson"; return; } ;;
    *) echo "||${code:-000}"; return ;;
  esac
  if printf '%s' "$body" | grep -q '"owned_by":"llamacpp"' || llm_curl "$k" -fsS -m 3 "$b/props" 2>/dev/null | grep -q default_generation_settings; then echo "openai|llama.cpp|200"
  elif printf '%s' "$body" | grep -q '"owned_by":"vllm"' || llm_curl "$k" -fsS -m 3 "$b/version" 2>/dev/null | grep -q '"version"'; then echo "openai|vLLM|200"
  elif llm_curl "$k" -fsS -m 3 "$b/api/v0/models" 2>/dev/null | grep -q '"data"'; then echo "openai|LM Studio|200"
  elif llm_curl "" -fsS -m 3 -o /dev/null "$b/readyz" 2>/dev/null; then echo "openai|LocalAI|200"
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
  local models model
  if [ "$ltype" = ollama ]; then models=$(llm_curl "" -fsS -m 4 "$url/api/tags" 2>/dev/null | json_ids)
  else models=$(llm_curl "$key" -fsS -m 4 "$url/v1/models" 2>/dev/null | json_ids); fi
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
source_version() {   # Version aus dem Inhalt: gleicher Quellcode ergibt dieselbe Version (Rechte und Zeiten zählen nicht)
  ( cd "$SOURCE" && LC_ALL=C && export LC_ALL && find Dockerfile requirements.txt compose.yaml src app rootfs licenses patches \
      sandbox/Dockerfile sandbox/entrypoint.sh sandbox/gitconfig sandbox/sshd_config sandbox/compose.sandbox.yaml sandbox/uds-relay.py \
      sandbox/ssh_config.nuorb-sandbox.conf sandbox/egress/Dockerfile sandbox/egress/squid.conf \
      -type f ! -path '*/__pycache__/*' ! -name '*.pyc' -print0 | sort -z | xargs -0 sha256sum | sha256sum | cut -c1-12 )
}
build_images() {   # alle Images mit derselben Version bauen. localhost/… kann nie von Docker Hub kommen.
  local v rev args=()
  v=$(source_version) && [ "${#v}" = 12 ] || fail "$(t "Could not read the source code in $SOURCE." "Der Quellcode in $SOURCE lässt sich nicht lesen.")"
  v="dev-$v"
  # Nur wenn diese Dateien wirklich zu einem Git-Checkout gehören (ein entpacktes Archiv kann in einem fremden liegen)
  rev=""
  if git -C "$SOURCE" ls-files --error-unmatch Dockerfile >/dev/null 2>&1; then rev=$(git -C "$SOURCE" rev-parse HEAD 2>/dev/null || true); fi
  if [ -n "$rev" ] && [ -n "$(git -C "$SOURCE" status --porcelain -- . 2>/dev/null)" ]; then rev="$rev-modified"; fi
  args=(--label "org.opencontainers.image.version=$v" --label "org.opencontainers.image.revision=${rev:-unknown}")
  [ -z "${NUORB_BUILD_NETWORK:-}" ] || args+=(--network "$NUORB_BUILD_NETWORK")
  ok "$(t "Building version $v from $SOURCE (this takes several minutes)" "Version $v aus $SOURCE bauen (dauert einige Minuten)")"
  "${DOCKER[@]}" build -q "${args[@]}" --build-arg "NUORB_BUILD=$v" -t "localhost/nuorb:$v" "$SOURCE" >/dev/null \
    || fail "$(t "Building NuOrb failed, nothing was changed." "Der Build von NuOrb ist fehlgeschlagen, es wurde nichts geändert.")"
  if [ "$CODING" = 1 ]; then
    "${DOCKER[@]}" build -q "${args[@]}" -t "localhost/nuorb-sandbox:$v" "$SOURCE/sandbox" >/dev/null \
      && "${DOCKER[@]}" build -q "${args[@]}" -t "localhost/nuorb-egress:$v" "$SOURCE/sandbox/egress" >/dev/null \
      || fail "$(t "Building the sandbox or the proxy failed, nothing was changed." \
                   "Der Build der Sandbox oder des Proxys ist fehlgeschlagen, es wurde nichts geändert.")"
  fi
  BUILT="$v"
}
BUILT=""

start() {
  step "$(t "Downloading and starting NuOrb" "NuOrb laden und starten")"
  # Alle Images haben dieselbe Version, festgelegt statt latest (Update: neues Release, neue Version)
  local pin=0 svcs=()
  # Digests nur zurücksetzen, wenn gleich neue kommen: erst per Tag laden, dann den geprüften festlegen (pin_image)
  set_env NUORB_IMAGE_DIGEST ""
  if [ "$CODING" = 1 ] || [ -n "$(get_env NUORB_SANDBOX_DIGEST)" ]; then set_env NUORB_SANDBOX_DIGEST ""; set_env NUORB_EGRESS_DIGEST ""; fi
  if [ -n "$BUILT" ]; then
    set_env NUORB_REGISTRY localhost; set_env NUORB_VERSION "$BUILT"; set_env NUORB_PULL_POLICY never
  else
    if [ -n "$REGISTRY" ]; then set_env NUORB_REGISTRY "$REGISTRY"
    elif [ "$(get_env NUORB_REGISTRY)" = localhost ]; then set_env NUORB_REGISTRY ""; fi
    [ -z "$(get_env NUORB_PULL_POLICY)" ] || set_env NUORB_PULL_POLICY missing
    if [ -n "$IMG_VERSION" ]; then set_env NUORB_VERSION "$IMG_VERSION"; pin=1
    elif [ -z "$SOURCE" ] && [ -z "$IMAGE" ] && [ -n "$RELEASE" ]; then set_env NUORB_VERSION "${RELEASE#v}"; pin=1
    elif [ -n "$SOURCE" ]; then case "$(get_env NUORB_VERSION)" in dev-*|*-dev.*) set_env NUORB_VERSION "" ;; esac; fi
  fi
  write_compose_files
  read -r -a svcs <<< "$(coding_services)"
  if [ -z "$IMAGE$BUILT" ]; then dc pull --quiet "${svcs[@]}" || fail "$(t "Image download failed (internet? Docker Hub/GHCR reachable?)." "Download des Images fehlgeschlagen (Internet? Docker Hub/GHCR erreichbar?).")"; fi
  [ "$pin" = 1 ] && pin_image
  if [ "$pin" = 1 ] && [ "$CODING" = 1 ]; then pin_image sandbox NUORB_SANDBOX_DIGEST; pin_image egress NUORB_EGRESS_DIGEST; fi
  local img; img=$(svc_image nuorb || true)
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
  CNAME_NOW="$cname"
  local run0; run0=$(run_state "$cname")
  printf '  %s' "$(t "Waiting until NuOrb is ready " "Warte, bis NuOrb bereit ist ")"
  local i st prog
  for i in $(seq 1 150); do
    st=$("${DOCKER[@]}" inspect "$cname" --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' 2>/dev/null || echo "?")
    [ "$st" = healthy ] && break
    [ "$st" = exited ] && { echo; fail "$(t "The container stopped:" "Der Container hat sich beendet:")" "cd $DIR && docker compose logs --tail 50"; }
    if [ $((i % 5)) -eq 0 ]; then
      prog=$("${DOCKER[@]}" exec "$cname" sh -c 'cat /opt/nuorb-state/hermes/models-status.json 2>/dev/null || cat /opt/data/nuorb/models-status.json 2>/dev/null' | tr -d '\n ' | sed -n '/"state":"loading"/s/.*"done_mb":\([0-9]*\).*"total_mb":\([0-9]*\).*/\1\/\2 MB/p' || true)
      printf '%s' "${prog:+ [$prog]}"
    fi
    printf '.'; sleep 2
  done
  echo
  if [ "$st" = healthy ] && stable "$cname" "$run0"; then READY=1; ok "$(t "NuOrb is running." "NuOrb läuft.")"; else not_ready "$cname"; fi
  if [ "$CODING" = 1 ]; then coding_check; fi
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

run_state() { "${DOCKER[@]}" inspect "$1" --format '{{.RestartCount}} {{.State.StartedAt}}' 2>/dev/null || true; }
stable() {   # stable CONTAINER STAND: seit „up“ kein Neustart und nach der Wartezeit noch gesund (T5: einmal „healthy“
  # sagt noch nichts). Verglichen wird mit dem Stand direkt nach „up“: Frühere Neustarts zählen nicht.
  sleep "${NUORB_STABLE_WAIT:-20}"
  [ -n "$2" ] && [ "$(run_state "$1")" = "$2" ] || return 1
  [ "$("${DOCKER[@]}" inspect "$1" --format '{{if .State.Health}}{{.State.Health.Status}}{{end}}' 2>/dev/null || true)" = healthy ]
}
not_ready() {   # not_ready CONTAINER: sagt, woran es liegt, statt „bereit“
  local why
  why=$("${DOCKER[@]}" inspect "$1" --format '{{range .State.Health.Log}}{{println .Output}}{{end}}' 2>/dev/null | grep -v '^[[:space:]]*$' | tail -1 | cut -c1-300 || true)
  # Nach einem Neustart ist das Protokoll des Healthchecks leer: dann die letzte Fehlerzeile von NuOrb selbst
  [ -n "$why" ] || why=$("${DOCKER[@]}" logs --tail 400 "$1" 2>&1 | grep -E '\[nuorb[a-z-]*\].*ERROR|ERROR:' | tail -1 | tr -d '\000-\010\013-\037' | cut -c1-300 || true)
  warn "$(t "NuOrb is NOT ready: it does not become healthy or keeps restarting." "NuOrb ist NICHT bereit: Es wird nicht gesund oder startet ständig neu.")"
  [ -z "$why" ] || printf '      %s\n' "$why"
  cmdline "cd $DIR && docker compose ps && docker compose logs --tail 80 nuorb"
}
coding_check() {   # Ist die Sandbox wirklich abgeschottet? Sonst bleibt sie aus. Andere Wege für Coding gibt es nicht.
  local pre sb eg i st="" bad="" nets want why=""
  pre=$(coding_prefix); want="${pre}_sandbox_internal"
  sb=$(dc ps -q sandbox 2>/dev/null | head -1 || true); eg=$(dc ps -q egress 2>/dev/null | head -1 || true)
  if [ -z "$sb" ] || [ -z "$eg" ]; then bad="$(t "sandbox or proxy did not start" "Sandbox oder Proxy sind nicht gestartet")"
  else
    for i in $(seq 1 "${NUORB_CODING_WAIT:-45}"); do
      st=$("${DOCKER[@]}" inspect "$sb" "$eg" --format '{{if .State.Health}}{{.State.Health.Status}}{{end}}' 2>/dev/null | tr '\n' ' ' || true)
      [ "$st" = "healthy healthy " ] && break
      sleep 2
    done
    nets=$("${DOCKER[@]}" inspect "$sb" --format '{{range $k, $v := .NetworkSettings.Networks}}{{$k}} {{end}}' 2>/dev/null || true)
    if [ "$st" != "healthy healthy " ]; then bad="$(t "sandbox or proxy not healthy" "Sandbox oder Proxy sind nicht gesund") ($st)"
    elif [ "$nets" != "$want " ]; then bad="$(t "the sandbox is in other networks" "Die Sandbox hängt in anderen Netzen"): $nets"
    elif [ "$("${DOCKER[@]}" network inspect "$want" --format '{{.Internal}} {{.EnableIPv6}} {{index .Options "com.docker.network.bridge.inhibit_ipv4"}}' 2>/dev/null || true)" != "true false true" ]; then
      bad="$(t "the network $want is not isolated" "Das Netz $want ist nicht abgeschottet")"
    elif [ "$("${DOCKER[@]}" inspect "$sb" --format '{{.HostConfig.Privileged}} {{.HostConfig.ReadonlyRootfs}} {{.Config.User}} {{.HostConfig.CapDrop}} {{.HostConfig.CapAdd}}' 2>/dev/null || true)" != "false true 10100:10100 [ALL] []" ]; then
      bad="$(t "the sandbox runs with other rights than intended" "Die Sandbox läuft mit anderen Rechten als vorgesehen")"
    elif ! "${DOCKER[@]}" exec "$sb" sh -c '[ -r /proc/net/route ] && ! awk "NR > 1 && \$2 == \"00000000\" { f = 1 } END { exit !f }" /proc/net/route' 2>/dev/null; then
      bad="$(t "the sandbox has a default route" "Die Sandbox hat eine Standardroute")"
    fi
  fi
  if [ -n "$bad" ]; then
    dc stop sandbox egress >/dev/null 2>&1 || true
    ulog "coding off: $bad"
    warn "$(t "Coding stays OFF, sandbox and proxy were stopped: $bad" "Coding bleibt AUS, Sandbox und Proxy wurden gestoppt: $bad")"
    cmdline "cd $DIR && docker compose logs --tail 50 sandbox egress"
    CODING_READY=0
    return 0
  fi
  ok "$(t "Coding sandbox: healthy and isolated (no default route, only the internal network)" \
          "Coding-Sandbox: gesund und abgeschottet (keine Standardroute, nur das interne Netz)")"
  # Das Coding-Gateway prüft sich vor dem Start selbst. Es braucht nach dem Start noch etwas.
  for i in $(seq 1 20); do
    why=$("${DOCKER[@]}" exec "$CNAME_NOW" sh -c 'if [ -s /run/nuorb/coding-blocked ]; then head -c 300 /run/nuorb/coding-blocked; elif [ -f /run/nuorb/coding-ready ]; then echo READY; fi' 2>/dev/null || true)
    [ "$why" = READY ] && break
    sleep 2
  done
  CODING_READY=1
  if [ "$why" != READY ]; then
    CODING_READY=0
    warn "$(t "The coding gateway is not ready, coding tasks wait: ${why:-no status}" "Das Coding-Gateway ist nicht bereit, Coding-Aufgaben warten: ${why:-kein Zustand}")"
  fi
}
CODING_READY=0
CNAME_NOW=""

finish() {
  local code host="$IP" bind again
  # Nur an eine Adresse gebunden (--bind): dann gilt diese, unter der Heimnetz-Adresse antwortet nichts
  bind=$(get_env NUORB_BIND 2>/dev/null || true)
  case "$bind" in ""|0.0.0.0|::|"[::]") ;; "["*) host=$bind ;; *:*) host="[$bind]" ;; *) host=$bind ;; esac
  code=$("${DOCKER[@]}" exec "$CNAME" sh -c 'cat /opt/nuorb-state/nuorb/admin/setup-code.txt 2>/dev/null || cat /opt/data/nuorb/admin/setup-code.txt 2>/dev/null' || true)
  printf '\n%s' "$B$G"
  printf '  ══════════════════════════════════════════════════════════════\n'
  printf '   NuOrb %s\n' "$(if [ "$READY" = 1 ]; then t "is ready" "ist bereit"; else t "is NOT ready (see above)" "ist NICHT bereit (siehe oben)"; fi)"
  printf '  ══════════════════════════════════════════════════════════════%s\n' "$N"
  printf '   %s  %shttps://%s:%s%s\n' "$(t "Admin panel:" "Verwaltung: ")" "$B" "$host" "$ADMIN_PORT" "$N"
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
  local ms; ms=$("${DOCKER[@]}" exec "$CNAME" sh -c 'cat /opt/nuorb-state/hermes/models-status.json 2>/dev/null || cat /opt/data/nuorb/models-status.json 2>/dev/null' 2>/dev/null | tr -d '\n ' || true)
  case "$ms" in *'"state":"ready"'*|"") ;; *)
    printf '\n   %s\n' "$(t "Speech models (~530 MB) are still downloading. The setup page shows the progress; voice works afterwards." \
                             "Die Sprachmodelle (~530 MB) laden noch. Die Einrichtung zeigt den Fortschritt; Sprache geht danach.")" ;;
  esac
  if [ "$CODING" = 1 ] && [ "$CODING_READY" = 1 ]; then
    printf '\n   %s\n' "$(t "Coding is on. Before the first task: confirm the model address under AI access, choose the coding model under Settings, create a project." \
                             "Coding ist an. Vor der ersten Aufgabe: unter KI-Zugänge die Modelladresse bestätigen, unter Einstellungen das Coding-Modell wählen, ein Projekt anlegen.")"
  elif [ "$CODING" = 1 ]; then printf '\n   %s\n' "$(t "Coding is NOT available (see above)." "Coding ist NICHT verfügbar (siehe oben).")"; fi
  printf '\n   %s %s\n' "$(t "Folder:" "Ordner:")" "$DIR"
  # Der Befehl muss genau diese Installation treffen, nie die Standardinstallation auf demselben Rechner
  if [ -n "$SOURCE$IMAGE" ]; then
    printf '   %s %s\n' "$(t "Update/repair:" "Update/Reparatur:")" \
      "$(t "run the same install.sh command again with all its options (--build, --source, --image, --name, --dir)." \
           "denselben install.sh-Befehl mit allen Optionen noch einmal ausführen (--build, --source, --image, --name, --dir).")"
  else
    again=""
    [ "$NAME" = nuorb ] || again=" --name $NAME"
    [ "$DIR" = "$HOME/nuorb" ] || again="$again --dir $(printf '%q' "$DIR")"
    printf '   %s curl -fsSL https://github.com/%s/releases/latest/download/install.sh | bash%s\n' \
      "$(t "Update/repair:" "Update/Reparatur:")" "$REPO" "${again:+ -s --$again}"
  fi
  printf '   %s\n\n' "$(t "Never open ports $UI_PORT/$ADMIN_PORT to the internet; use a VPN when away." "Ports $UI_PORT/$ADMIN_PORT nie ins Internet freigeben; unterwegs ein VPN nutzen.")"
}

# ------------------------------------------------------------------ main
# Für Tests: nur die Funktionen laden (NUORB_LIB_ONLY=1 source install.sh)
if [ "${NUORB_LIB_ONLY:-}" = 1 ]; then return 0 2>/dev/null || exit 0; fi
bootstrap
printf '%sNuOrb%s · %s\n' "$B" "$N" "$(t "self-hosted voice assistant · installer" "selbst gehosteter Sprachassistent · Installation")"
check_docker
old_install_check
old_generation_check   # vor uninstall und rollback: eine ältere Installation ändert dieser Installer nie
[ "$UNINSTALL" = 1 ] && uninstall
[ "$ROLLBACK" = 1 ] && rollback
arch_check
preflight
leftover_volumes
if [ "$BUILD" = 1 ]; then   # vor jeder Änderung: Scheitert der Build, bleibt alles, wie es ist
  step "$(t "Building the images" "Images bauen")"
  build_images
fi
backup_before_update
fetch_files
configure
check_ports
firewall
start
setup_update_helper
finish
# Neuinstallation: klarer Fehler. Beim Update Ende mit 0: Die Update-Hilfe prüft selbst und kehrt bei Bedarf zurück.
[ "$READY" = 1 ] || [ "$UPDATE" = 1 ] || exit 1
