#!/usr/bin/env bash
# NuOrb on Proxmox VE: creates a ready LXC container with one command.
#
# Run in the shell of the Proxmox VE host as root:
#
#   bash -c "$(curl -fsSL https://github.com/Anarki-LNX/nuorb/releases/latest/download/nuorb-lxc.sh)"
#
# A dialog offers Standard (Debian 12, unprivileged, 4 cores, 6 GB RAM, 24 GB
# disk, DHCP on vmbr0) or Advanced (every value can be changed). The script
# downloads the Debian 12 template if needed, creates the container, installs
# Docker in it and starts NuOrb with install.sh, the same installer as for a
# plain Docker installation (same settings, ports 8443/8444 and volumes). At
# the end it shows the address of the admin panel and the setup code.
#
# Update: run the script again, or pass "update", or type "update" inside the
# container. It pulls the newest NuOrb image; settings and data stay.
#
#   bash -c "$(curl -fsSL https://github.com/Anarki-LNX/nuorb/releases/latest/download/nuorb-lxc.sh)" _ update
#
# A development preview has its own address (never "latest"), for example:
#   bash -c "$(curl -fsSL https://github.com/Anarki-LNX/nuorb/releases/download/v0.7.8-dev.3/nuorb-lxc.sh)"
#
# Options for scripted use (all optional, --help lists them): --yes, --ctid,
# --hostname, --cores, --ram, --disk, --storage, --bridge, --ip, --gw, --vlan,
# --lang, --llm, --ports, --coding, --registry.
set -Eeuo pipefail

REPO="Anarki-LNX/nuorb"
# Release, aus dem ct-setup.sh und install.sh kommen. Der Release-Workflow trägt hier das Tag ein (z. B. v0.7.0).
# Leer = neuestes Release. Beide Dateien werden gegen SHA256SUMS dieses Releases geprüft.
NUORB_RELEASE=""
RELEASE="$NUORB_RELEASE"
DL="${NUORB_DL_BASE:-https://github.com/${REPO}/releases}"
GITHUB="https://github.com/${REPO}"
LOG="${NUORB_LXC_LOG:-/var/log/nuorb-lxc.log}"

# ------------------------------------------------------------------ defaults (see NUORB_PROXMOX_SPEC)
CMD="auto"
CTID=""
CT_HOSTNAME="nuorb"
CORES=4
RAM=6144
SWAP=512
DISK=24
STORAGE=""
TSTORAGE=""
BRIDGE="vmbr0"
NET_IP="dhcp"
GW=""
VLAN=""
NU_LANG=""
LLM=""
PORTS="8443,8444"
CODING=0
REGISTRY=""
YES=0

# ------------------------------------------------------------------ output
UL="en"
case "${LC_ALL:-}${LANG:-}" in de*|*de_*) UL="de" ;; esac
# pct exec hands the host locale to the container, where it may not exist.
export LANG=C.UTF-8 LC_ALL=C.UTF-8
unset LANGUAGE

if [ -t 1 ]; then B=$'\e[1m'; G=$'\e[32m'; Y=$'\e[33m'; R=$'\e[31m'; C=$'\e[36m'; N=$'\e[0m'; else B=""; G=""; Y=""; R=""; C=""; N=""; fi
t() { if [ "$UL" = de ]; then printf '%s' "$2"; else printf '%s' "$1"; fi; }
step() { printf '\n%s==> %s%s\n' "$B$C" "$1" "$N"; }
ok()   { printf '  %s✓%s %s\n' "$G" "$N" "$1"; }
warn() { printf '  %s!%s %s\n' "$Y" "$N" "$1" >&2; }
die()  { printf '\n  %s✗ %s%s\n' "$R" "$1" "$N" >&2; [ $# -gt 1 ] && printf '%s\n' "${@:2}" | sed 's/^/    /' >&2; exit 1; }

usage() {
  cat <<EOF
NuOrb on Proxmox VE: create a NuOrb LXC container, or update one.

  nuorb-lxc.sh [install | update [ID]] [options]

  install            create a new container (default when none exists)
  update [ID]        pull the newest NuOrb image in an existing container
                     (default when a NuOrb container exists)
  --yes              no dialog, use the defaults and the options below
  --lang de|en       language of the dialog and of NuOrb
  --ctid ID          container ID (default: next free ID)
  --hostname NAME    host name (default: nuorb)
  --cores N          CPU cores (default: 4)
  --ram MB           memory in MB (default: 6144)
  --disk GB          root disk in GB (default: 24)
  --storage NAME     storage for the root disk (default: local-lvm, local-zfs or the first one)
  --template-storage NAME  storage for the Debian template (default: local)
  --bridge NAME      network bridge (default: vmbr0)
  --ip dhcp|CIDR     dhcp or a static address like 192.168.1.50/24 (default: dhcp)
  --gw IP            gateway, needed with a static address
  --vlan TAG         VLAN tag (default: none)
  --llm URL          local language model server (Ollama or OpenAI compatible),
                     e.g. http://192.168.1.50:11434 (default: choose later in the setup)
  --ports UI,ADMIN   ports of the app and the admin panel (default: 8443,8444)
  --coding           also install coding (isolated sandbox and proxy). With update: add it
                     to this container. An update keeps coding as it is. Needs up to 2 GB
                     more memory and about 1 GB more disk
  --registry NAME    where the images come from: ghcr (default) or dockerhub
  --help
EOF
}

# ------------------------------------------------------------------ arguments
need_arg() { [ $# -ge 2 ] && [ -n "$2" ] || die "$(t "Option $1 needs a value." "Option $1 braucht einen Wert.")"; }
ORIG_ARGS=("$@")
while [ $# -gt 0 ]; do
  case "$1" in
    install) CMD=install ;;
    update) CMD=update; if [ $# -ge 2 ] && [[ "$2" =~ ^[0-9]+$ ]]; then CTID="$2"; shift; fi ;;
    help|-h|--help) usage; exit 0 ;;
    --yes|-y) YES=1 ;;
    --lang) need_arg "$@"; NU_LANG="$2"; shift ;;
    --ctid) need_arg "$@"; CTID="$2"; shift ;;
    --hostname) need_arg "$@"; CT_HOSTNAME="$2"; shift ;;
    --cores) need_arg "$@"; CORES="$2"; shift ;;
    --ram) need_arg "$@"; RAM="$2"; shift ;;
    --disk) need_arg "$@"; DISK="$2"; shift ;;
    --storage) need_arg "$@"; STORAGE="$2"; shift ;;
    --template-storage) need_arg "$@"; TSTORAGE="$2"; shift ;;
    --bridge) need_arg "$@"; BRIDGE="$2"; shift ;;
    --ip) need_arg "$@"; NET_IP="$2"; shift ;;
    --gw) need_arg "$@"; GW="$2"; shift ;;
    --vlan) need_arg "$@"; VLAN="$2"; shift ;;
    --llm|--ollama) need_arg "$@"; LLM="$2"; shift ;;
    --ports) need_arg "$@"; PORTS="$2"; shift ;;
    --coding) CODING=1 ;;
    --registry) need_arg "$@"; REGISTRY="$2"; shift ;;
    *) die "$(t "Unknown option: $1" "Unbekannte Option: $1")" "$(usage)" ;;
  esac
  shift
done
case "$REGISTRY" in ""|ghcr|dockerhub) ;; *) die "--registry ghcr|dockerhub" ;; esac
MORE_ARGS=()   # passed on to install.sh (install and update)
[ "$CODING" = 1 ] && MORE_ARGS+=(--coding)
[ -n "$REGISTRY" ] && MORE_ARGS+=(--registry "$REGISTRY")
if [ -n "$NU_LANG" ]; then
  case "$NU_LANG" in de|en) UL="$NU_LANG" ;; *) die "--lang de|en" ;; esac
fi

# Dialogs need whiptail and a terminal; --yes or no terminal: defaults and options only.
WT=0
if [ "$YES" = 0 ] && [ -t 0 ] && [ -t 1 ] && command -v whiptail >/dev/null; then WT=1; fi
BT="NuOrb · Proxmox VE"

# wt ARGS: dialog, answer in $A (whiptail answers on stderr). Cancel or Esc ends the script.
A=""
wt() {
  if ! A=$(whiptail --backtitle "$BT" "$@" 3>&1 1>&2 2>&3); then
    printf '\n%s\n' "$(t "Cancelled, nothing changed." "Abgebrochen, nichts geändert.")"
    exit 0
  fi
}
yesno() { whiptail --backtitle "$BT" --title "$1" --yesno "$2" "${3:-12}" 72; }

# ------------------------------------------------------------------ checks
is_uint() { [[ "$1" =~ ^[0-9]+$ ]]; }
is_ipv4() {
  local ip="$1" o
  [[ "$ip" =~ ^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$ ]] || return 1
  IFS=. read -r -a o <<< "$ip"
  for ip in "${o[@]}"; do [ "$ip" -le 255 ] || return 1; done
}
is_cidr() {
  [[ "$1" =~ ^([0-9.]+)/([0-9]+)$ ]] || return 1
  local addr="${BASH_REMATCH[1]}" bits="${BASH_REMATCH[2]}"
  is_ipv4 "$addr" && [ "$bits" -ge 1 ] && [ "$bits" -le 32 ]
}

validate() {
  is_uint "$CORES" && [ "$CORES" -ge 1 ] || die "$(t "Cores: a number of at least 1." "Kerne: eine Zahl ab 1.")"
  is_uint "$RAM" && [ "$RAM" -ge 2048 ] || die "$(t "RAM: at least 2048 MB (6144 recommended)." "RAM: mindestens 2048 MB (6144 empfohlen).")"
  is_uint "$DISK" && [ "$DISK" -ge 12 ] || die "$(t "Disk: at least 12 GB (24 recommended)." "Disk: mindestens 12 GB (24 empfohlen).")"
  [[ "$CT_HOSTNAME" =~ ^[a-zA-Z0-9]([a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?$ ]] || die "$(t "Host name: letters, digits and hyphens." "Hostname: Buchstaben, Ziffern und Bindestriche.")"
  [ -z "$CTID" ] || { is_uint "$CTID" && [ "$CTID" -ge 100 ]; } || die "$(t "Container ID: a number of at least 100." "Container-ID: eine Zahl ab 100.")"
  [ -z "$VLAN" ] || { is_uint "$VLAN" && [ "$VLAN" -ge 1 ] && [ "$VLAN" -le 4094 ]; } || die "VLAN: 1-4094"
  [[ "$BRIDGE" =~ ^[a-zA-Z0-9._-]+$ ]] || die "$(t "Bridge: invalid name." "Bridge: ungültiger Name.")"
  if [ "$NET_IP" != dhcp ]; then
    is_cidr "$NET_IP" || die "$(t "IP: dhcp or an address with prefix, e.g. 192.168.1.50/24." "IP: dhcp oder eine Adresse mit Präfix, z. B. 192.168.1.50/24.")"
    is_ipv4 "$GW" || die "$(t "A static IP needs a gateway (--gw), e.g. 192.168.1.1." "Eine feste IP braucht ein Gateway (--gw), z. B. 192.168.1.1.")"
  fi
  [[ "$PORTS" =~ ^[0-9]+,[0-9]+$ ]] && [ "${PORTS%,*}" != "${PORTS#*,}" ] || die "$(t "Ports: UI,ADMIN, e.g. 8443,8444." "Ports: UI,ADMIN, z. B. 8443,8444.")"
  case "$LLM" in ""|none|http://*|https://*) ;; *) LLM="http://$LLM" ;; esac
}

check_host() {
  [ "$(id -u)" -eq 0 ] || die "$(t "Run this as root in the shell of the Proxmox VE host." "Bitte als root in der Shell des Proxmox-VE-Hosts ausführen.")"
  local c
  for c in pct pveam pvesm pvesh pveversion; do
    command -v "$c" >/dev/null || die "$(t "$c not found. This script runs on a Proxmox VE host." "$c nicht gefunden. Dieses Skript läuft auf einem Proxmox-VE-Host.")"
  done
  local arch; arch=$(dpkg --print-architecture 2>/dev/null || uname -m)
  case "$arch" in
    amd64|x86_64) ;;
    *) die "$(t "The NuOrb container is available for amd64 (x86_64) only, this host is $arch." "Den NuOrb-Container gibt es nur für amd64 (x86_64), dieser Host ist $arch.")" \
           "$(t "On other hardware install NuOrb with Docker:" "Auf anderer Hardware NuOrb mit Docker installieren:") curl -fsSL ${DL}/latest/download/install.sh | bash" ;;
  esac
  local v; v=$(pveversion 2>/dev/null | sed -n 's#^pve-manager/\([0-9]*\)\..*#\1#p')
  if [ -n "$v" ] && [ "$v" -lt 8 ]; then
    die "$(t "Proxmox VE $v is too old, version 8 or newer is needed." "Proxmox VE $v ist zu alt, nötig ist Version 8 oder neuer.")"
  fi
  touch "$LOG" 2>/dev/null || LOG=/dev/null
}

# Runs a command with its output in the log; on failure shows the end of the log.
run() {
  local what="$1"; shift
  printf '\n## %s  %s\n' "$(date '+%F %T')" "$what" >> "$LOG"
  if "$@" >> "$LOG" 2>&1; then ok "$what"; return 0; fi
  printf '  %s✗%s %s\n' "$R" "$N" "$what" >&2
  tail -n 25 "$LOG" | sed 's/^/    | /' >&2
  die "$(t "Failed. Full log:" "Fehlgeschlagen. Vollständiges Log:") $LOG"
}

# ------------------------------------------------------------------ existing NuOrb containers (tag nuorb)
nuorb_cts() {   # one line per container: "ID|name|status"
  local id st name
  pct list 2>/dev/null | awk 'NR>1 && $1 ~ /^[0-9]+$/ {print $1, $2, $NF}' | while read -r id st name; do
    if pct config "$id" 2>/dev/null | grep -Eq '^tags:.*(^|[ ;,])nuorb([;, ]|$)'; then printf '%s|%s|%s\n' "$id" "$name" "$st"; fi
  done
}

# ------------------------------------------------------------------ dialog
pick_storage() {   # pick_storage CONTENT PREFERRED... -> first active storage with that content
  local content="$1"; shift
  local avail s
  avail=$(pvesm status -content "$content" 2>/dev/null | awk 'NR>1 && $3=="active" {print $1}')
  for s in "$@" $avail; do
    if printf '%s\n' "$avail" | grep -qx -- "$s"; then printf '%s' "$s"; return 0; fi
  done
  return 0
}

dialog() {
  if [ -z "$NU_LANG" ]; then
    wt --title "NuOrb" --default-item "$UL" --menu "Language / Sprache" 12 60 2 en "English" de "Deutsch"; NU_LANG="$A"
    UL="$NU_LANG"
  fi
  local mode
  wt --title "$(t "NuOrb container" "NuOrb-Container")" --menu \
    "$(t "Standard: Debian 12, unprivileged, ${CORES} cores, $((RAM / 1024)) GB RAM, ${DISK} GB disk, DHCP on ${BRIDGE}, ports ${PORTS/,//}." \
         "Standard: Debian 12, unprivilegiert, ${CORES} Kerne, $((RAM / 1024)) GB RAM, ${DISK} GB Disk, DHCP an ${BRIDGE}, Ports ${PORTS/,//}.")" \
    14 72 2 standard "$(t "Standard settings" "Standardeinstellungen")" advanced "$(t "Advanced: choose every value" "Erweitert: alle Werte wählen")"; mode="$A"
  [ "$mode" = advanced ] || return 0

  local title; title=$(t "Advanced" "Erweitert")
  wt --title "$title" --inputbox "$(t "Container ID" "Container-ID")" 9 60 "$CTID"; CTID="$A"
  wt --title "$title" --inputbox "$(t "Host name" "Hostname")" 9 60 "$CT_HOSTNAME"; CT_HOSTNAME="$A"
  wt --title "$title" --inputbox "$(t "CPU cores" "CPU-Kerne")" 9 60 "$CORES"; CORES="$A"
  wt --title "$title" --inputbox "$(t "RAM in MB (at least 2048)" "RAM in MB (mindestens 2048)")" 9 60 "$RAM"; RAM="$A"
  wt --title "$title" --inputbox "$(t "Disk in GB (at least 12)" "Disk in GB (mindestens 12)")" 9 60 "$DISK"; DISK="$A"
  local list=() s
  while read -r s; do [ -n "$s" ] && list+=("$s" ""); done < <(pvesm status -content rootdir 2>/dev/null | awk 'NR>1 && $3=="active" {print $1}')
  if [ ${#list[@]} -gt 2 ]; then
    wt --title "$title" --default-item "$STORAGE" --menu "$(t "Storage for the container disk" "Speicher für die Container-Disk")" 16 60 6 "${list[@]}"; STORAGE="$A"
  fi
  list=()
  while read -r s; do [ -n "$s" ] && list+=("$s" ""); done < <(ip -o link show type bridge 2>/dev/null | awk -F': ' '{print $2}' | cut -d@ -f1 | grep -Ev '^(fwbr|docker|br-|virbr)')
  if [ ${#list[@]} -gt 2 ]; then
    wt --title "$title" --default-item "$BRIDGE" --menu "$(t "Network bridge" "Netzwerk-Bridge")" 16 60 6 "${list[@]}"; BRIDGE="$A"
  fi
  wt --title "$title" --inputbox "$(t "IPv4: dhcp or a fixed address with prefix, e.g. 192.168.1.50/24" "IPv4: dhcp oder eine feste Adresse mit Präfix, z. B. 192.168.1.50/24")" 9 72 "$NET_IP"; NET_IP="$A"
  if [ "$NET_IP" != dhcp ]; then
    wt --title "$title" --inputbox "$(t "Gateway, e.g. 192.168.1.1" "Gateway, z. B. 192.168.1.1")" 9 60 "$GW"; GW="$A"
  fi
  wt --title "$title" --inputbox "$(t "VLAN tag (empty = none)" "VLAN-Tag (leer = keiner)")" 9 60 "$VLAN"; VLAN="$A"
  wt --title "$title" --inputbox "$(t "Ports of the app and the admin panel (UI,ADMIN)" "Ports von App und Verwaltung (UI,ADMIN)")" 9 60 "$PORTS"; PORTS="$A"
  wt --title "$title" --inputbox "$(t "Local language model server (Ollama or OpenAI compatible), e.g. http://192.168.1.50:11434. Empty = choose later in the setup." \
                                           "Lokaler Sprachmodell-Server (Ollama oder OpenAI-kompatibel), z. B. http://192.168.1.50:11434. Leer = später in der Einrichtung wählen.")" 11 72 "$LLM"; LLM="$A"
}

# ------------------------------------------------------------------ template
TEMPLATE=""
find_template() {
  local re='^debian-12-standard_.*_amd64\.tar\.(zst|gz|xz)$'
  TEMPLATE=$(pveam list "$TSTORAGE" 2>/dev/null | awk 'NR>1 {print $1}' | sed 's#.*/##' | grep -E "$re" | sort -V | tail -n 1 || true)
  if [ -n "$TEMPLATE" ]; then ok "$(t "Template" "Template") $TEMPLATE ($TSTORAGE)"; return 0; fi
  run "$(t "Updating the template list" "Template-Liste aktualisieren")" pveam update
  TEMPLATE=$(pveam available --section system 2>/dev/null | awk '{print $2}' | grep -E "$re" | sort -V | tail -n 1 || true)
  [ -n "$TEMPLATE" ] || die "$(t "No Debian 12 template found in 'pveam available'." "Kein Debian-12-Template in 'pveam available' gefunden.")"
  run "$(t "Downloading template $TEMPLATE to $TSTORAGE" "Template $TEMPLATE nach $TSTORAGE laden")" pveam download "$TSTORAGE" "$TEMPLATE"
}

# ------------------------------------------------------------------ container
CREATED=""
WORK=""
cleanup() {
  local rc=$?
  [ -n "$WORK" ] && rm -rf "$WORK"
  if [ "$rc" -ne 0 ] && [ -n "$CREATED" ]; then
    warn "$(t "Setting up container $CREATED did not finish." "Die Einrichtung von Container $CREATED ist nicht fertig geworden.")"
    if [ "$WT" = 1 ] && yesno "$(t "Setup failed" "Einrichtung fehlgeschlagen")" \
         "$(t "Delete the unfinished container $CREATED? Choose No to keep it for a look inside (pct enter $CREATED)." \
              "Den unfertigen Container $CREATED löschen? Nein behält ihn, um hineinzuschauen (pct enter $CREATED).")" 10 --defaultno; then
      pct stop "$CREATED" >/dev/null 2>&1 || true
      pct destroy "$CREATED" --purge 1 >/dev/null 2>&1 && ok "$(t "Container $CREATED deleted." "Container $CREATED gelöscht.")"
    else
      warn "$(t "Kept. Look inside: pct enter $CREATED · delete: pct stop $CREATED; pct destroy $CREATED --purge 1" \
                "Behalten. Hineinschauen: pct enter $CREATED · löschen: pct stop $CREATED; pct destroy $CREATED --purge 1")"
    fi
  fi
  exit "$rc"
}
trap cleanup EXIT
trap 'printf "  %s(line %s)%s\n" "$R" "$LINENO" "$N" >&2' ERR

ct_ip() { pct exec "$1" -- ip -4 -o addr show dev eth0 scope global 2>/dev/null | awk '{print $4}' | cut -d/ -f1 | head -n 1 || true; }

wait_network() {   # wait_network ID
  printf '  %s' "$(t "Waiting for the network " "Warte auf das Netz ")"
  for _ in $(seq 1 90); do
    if pct exec "$1" -- getent hosts deb.debian.org >/dev/null 2>&1; then echo; ok "$(t "Network ok" "Netz ok") ($(ct_ip "$1"))"; return 0; fi
    printf '.'; sleep 2
  done
  echo
  die "$(t "Container $1 has no network or DNS after 3 minutes. Check the bridge, DHCP or the static address." \
           "Container $1 hat nach 3 Minuten kein Netz oder DNS. Bridge, DHCP oder die feste Adresse prüfen.")"
}

# ------------------------------------------------------------------ release files (checked against SHA256SUMS)
resolve_release() {
  [ -n "$RELEASE" ] && return 0
  local u
  u=$(curl -fsSLI -o /dev/null -w '%{url_effective}' "$DL/latest" 2>/dev/null || true)
  RELEASE="${u##*/}"
  case "$RELEASE" in
    v[0-9]*) ;;
    *) die "$(t "Could not find the newest NuOrb release ($DL/latest)." "Das neueste NuOrb-Release wurde nicht gefunden ($DL/latest).")" ;;
  esac
}
SUMS=""
release_file() {   # release_file NAME DEST
  local name="$1" dest="$2" want got
  if [ -z "$SUMS" ]; then
    SUMS=$(curl -fsSL --retry 3 "$DL/download/$RELEASE/SHA256SUMS") || die "$(t "Download failed:" "Download fehlgeschlagen:") $DL/download/$RELEASE/SHA256SUMS"
  fi
  want=$(printf '%s\n' "$SUMS" | awk -v n="$name" '$2 == n || $2 == "*" n {print $1; exit}')
  [ -n "$want" ] || die "$(t "$name is not listed in SHA256SUMS of $RELEASE." "$name steht nicht in SHA256SUMS von $RELEASE.")"
  curl -fsSL --retry 3 "$DL/download/$RELEASE/$name" -o "$dest" || die "$(t "Download failed:" "Download fehlgeschlagen:") $DL/download/$RELEASE/$name"
  got=$(sha256sum "$dest" | cut -d' ' -f1)
  if [ "$got" != "$want" ]; then
    rm -f "$dest"
    die "$(t "$name does not match SHA256SUMS of $RELEASE. Nothing was changed, please report this." \
             "$name passt nicht zu SHA256SUMS von $RELEASE. Es wurde nichts geändert, bitte melden.")"
  fi
}

# Bootstrap: the file on the main branch has no release tag written in. Called through the old one-liner
# (raw file from the main branch) it loads nuorb-lxc.sh of the newest release, checks it
# against SHA256SUMS and runs it with the same arguments, so old and new one-liner give the same result.
bootstrap() {
  [ -z "$NUORB_RELEASE" ] || return 0
  [ "${NUORB_NO_BOOTSTRAP:-}" = 1 ] && return 0
  local here; here=$(dirname -- "${BASH_SOURCE[0]:-$0}")
  [ -r "$here/ct-setup.sh" ] && return 0     # started from a checkout
  resolve_release
  local tmp
  tmp=$(mktemp -d -p /var/tmp nuorb-lxc-boot.XXXXXX)
  release_file nuorb-lxc.sh "$tmp/nuorb-lxc.sh"
  exec bash "$tmp/nuorb-lxc.sh" "${ORIG_ARGS[@]}"
}

# ct-setup.sh and install.sh: next to this script in a checkout (development, tests), otherwise from the release
fetch_scripts() {
  [ -n "$WORK" ] && [ -r "$WORK/install.sh" ] && return 0
  WORK=$(mktemp -d -p /var/tmp nuorb-lxc.XXXXXX)
  local here; here=$(dirname -- "${BASH_SOURCE[0]:-$0}")
  if [ -r "$here/ct-setup.sh" ] && [ -r "$here/../install.sh" ]; then
    cp "$here/ct-setup.sh" "$WORK/ct-setup.sh"; cp "$here/../install.sh" "$WORK/install.sh"
  else
    resolve_release
    release_file ct-setup.sh "$WORK/ct-setup.sh"
    release_file install.sh "$WORK/install.sh"
    ok "$(t "Scripts of release $RELEASE, checksums ok" "Skripte aus Release $RELEASE, Prüfsummen ok")"
  fi
}

setup_ct() {   # setup_ct ID: Docker, update command, login notice
  fetch_scripts
  run "$(t "Copying the setup script" "Einrichtungsskript kopieren")" pct push "$1" "$WORK/ct-setup.sh" /root/ct-setup.sh --perms 0755
  # shellcheck disable=SC2016  # $1 expands inside the container
  run "$(t "Installing Debian updates and Docker (a few minutes)" "Debian-Updates und Docker installieren (einige Minuten)")" \
      pct exec "$1" -- bash -c '/root/ct-setup.sh; rc=$?; rm -f /root/ct-setup.sh; exit $rc'
}

# install.sh output on screen up to its own summary (this script prints one for the container); all of it goes to the log
screen() { awk '/══════/ {skip = 1} !skip {print; fflush()}'; }

# install.sh inside the container, output live and in the log
install_nuorb() {   # install_nuorb ID IP
  local llm="${LLM:-none}"
  step "$(t "Installing NuOrb in container $1" "NuOrb in Container $1 installieren")"
  printf '\n## %s  install.sh in %s\n' "$(date '+%F %T')" "$1" >> "$LOG"
  fetch_scripts
  run "$(t "Copying install.sh" "install.sh kopieren")" pct push "$1" "$WORK/install.sh" /root/nuorb-install.sh --perms 0700
  local rel=(); [ -n "$RELEASE" ] && rel=(--release "$RELEASE")
  if ! pct exec "$1" -- env HOME=/root bash /root/nuorb-install.sh --yes --no-firewall --lang "$NU_LANG" --ip "$2" --llm "$llm" \
      --ports "$PORTS" "${rel[@]}" "${MORE_ARGS[@]}" 2>&1 | tee -a "$LOG" | screen; then
    die "$(t "install.sh failed in container $1. Log:" "install.sh ist in Container $1 fehlgeschlagen. Log:") $LOG"
  fi
  pct exec "$1" -- rm -f /root/nuorb-install.sh >/dev/null 2>&1 || true
}

summary() {   # summary ID
  local id="$1" ip code ui admin
  ip=$(ct_ip "$id"); ip=${ip:-<IP>}
  ui=$(pct exec "$id" -- sed -n 's/^NUORB_UI_PORT_PUBLIC=//p' /root/nuorb/.env 2>/dev/null | tail -n 1 || true); ui=${ui:-8443}
  admin=$(pct exec "$id" -- sed -n 's/^NUORB_ADMIN_PORT_PUBLIC=//p' /root/nuorb/.env 2>/dev/null | tail -n 1 || true); admin=${admin:-8444}
  code=$(pct exec "$id" -- /usr/local/bin/nuorb-setup-code 2>/dev/null || true)
  pct set "$id" --description "NuOrb, self-hosted voice assistant. Admin panel: https://${ip}:${admin} · App: https://${ip}:${ui} · Update: type update in the container. ${GITHUB}" >/dev/null 2>&1 || true
  printf '\n%s' "$B$G"
  printf '  ══════════════════════════════════════════════════════════════\n'
  printf '   NuOrb %s %s\n' "$(t "is running in container" "läuft in Container")" "$id"
  printf '  ══════════════════════════════════════════════════════════════%s\n' "$N"
  printf '   %-18s %shttps://%s:%s%s\n' "$(t "Admin panel" "Verwaltung")" "$B" "$ip" "$admin" "$N"
  printf '   %-18s https://%s:%s\n' "$(t "App address" "App-Adresse")" "$ip" "$ui"
  if [ -n "$code" ]; then
    printf '   %-18s %s%s%s\n\n' "$(t "Setup code" "Einrichtungscode")" "$B$Y" "$code" "$N"
    printf '   1. %s\n' "$(t "Open the admin panel in a browser. The certificate warning is expected (own certificate)." \
                             "Verwaltung im Browser öffnen. Die Zertifikatswarnung ist erwartet (eigenes Zertifikat).")"
    printf '   2. %s\n' "$(t "Enter the setup code, choose a password, follow the setup (language, brain)." \
                             "Einrichtungscode eingeben, Passwort wählen, der Einrichtung folgen (Sprache, Gehirn).")"
    # shellcheck disable=SC1111  # German quotation marks on purpose
    printf '   3. %s\n' "$(t "Pair your phone: \"Pair device\" in the admin panel, scan the QR code with the NuOrb app." \
                             "Smartphone koppeln: „Gerät koppeln“ in der Verwaltung, QR-Code mit der NuOrb-App scannen.")"
  else
    printf '\n   %s\n' "$(t "Already set up. Log in with your password. Paired phones stay paired." "Schon eingerichtet. Mit deinem Passwort anmelden. Gekoppelte Smartphones bleiben gekoppelt.")"
  fi
  printf '\n   %-18s pct enter %s\n' "Shell" "$id"
  printf '   %-18s %s\n' "Update" "$(t "type update in the container, or run this script again" "im Container update eingeben, oder dieses Skript erneut starten")"
  printf '   %s\n\n' "$(t "Never open these ports to the internet; use a VPN when away." "Diese Ports nie ins Internet freigeben; unterwegs ein VPN nutzen.")"
}

# ------------------------------------------------------------------ commands
cmd_install() {
  CTID=${CTID:-$(pvesh get /cluster/nextid 2>/dev/null || true)}
  STORAGE=${STORAGE:-$(pick_storage rootdir local-lvm local-zfs)}
  TSTORAGE=${TSTORAGE:-$(pick_storage vztmpl local)}
  [ "$WT" = 1 ] && dialog
  NU_LANG=${NU_LANG:-$UL}
  validate
  [ -n "$CTID" ] || die "$(t "No free container ID found, use --ctid." "Keine freie Container-ID gefunden, bitte --ctid angeben.")"
  pvesh get /cluster/nextid --vmid "$CTID" >/dev/null 2>&1 || die "$(t "ID $CTID is already in use." "Die ID $CTID ist schon vergeben.")"
  [ -n "$STORAGE" ] || die "$(t "No active storage for containers found, use --storage." "Kein aktiver Speicher für Container gefunden, bitte --storage angeben.")"
  [ -n "$TSTORAGE" ] || die "$(t "No storage for templates found, use --template-storage." "Kein Speicher für Templates gefunden, bitte --template-storage angeben.")"
  pvesm status -content rootdir 2>/dev/null | awk 'NR>1 {print $1}' | grep -qx -- "$STORAGE" \
    || die "$(t "Storage $STORAGE cannot hold containers." "Speicher $STORAGE kann keine Container aufnehmen.")"
  local free; free=$(pvesm status -storage "$STORAGE" 2>/dev/null | awk 'NR==2 {print int($6/1048576)}' || true)
  if [ -n "$free" ] && [ "$free" -lt "$DISK" ]; then
    warn "$(t "Only ${free} GB free on $STORAGE, the container gets ${DISK} GB." "Nur ${free} GB frei auf $STORAGE, der Container bekommt ${DISK} GB.")"
  fi

  local net="name=eth0,bridge=${BRIDGE},ip=${NET_IP}"
  [ "$NET_IP" != dhcp ] && net="${net},gw=${GW}"
  [ -n "$VLAN" ] && net="${net},tag=${VLAN}"
  local text
  text=$(
    printf '%-11s %s\n' "Container" "${CTID} (${CT_HOSTNAME}), Debian 12, $(t "unprivileged" "unprivilegiert"), nesting, keyctl"
    printf '%-11s %s\n' "$(t "Resources" "Ressourcen")" "${CORES} $(t "cores" "Kerne"), ${RAM} MB RAM, ${DISK} GB $(t "on" "auf") ${STORAGE}"
    printf '%-11s %s\n' "$(t "Network" "Netz")" "${BRIDGE}, ${NET_IP}${GW:+, gw $GW}${VLAN:+, VLAN $VLAN}"
    printf '%-11s %s\n' "NuOrb" "$(t "language" "Sprache") ${NU_LANG}, $(t "ports" "Ports") ${PORTS/,//}, $(t "brain" "Gehirn") ${LLM:-$(t "choose in the setup" "in der Einrichtung wählen")}$([ "$CODING" = 1 ] && echo ", Coding" || true)"
  )
  if [ "$WT" = 1 ]; then
    yesno "$(t "Create the NuOrb container?" "NuOrb-Container anlegen?")" "$text" 13 || { t "Nothing changed." "Nichts geändert."; echo; exit 0; }
  else
    step "$(t "NuOrb container" "NuOrb-Container")"; printf '%s\n' "$text" | sed 's/^/  /'
  fi

  step "$(t "Preparing the container" "Container vorbereiten")"
  find_template
  run "$(t "Creating container $CTID" "Container $CTID anlegen")" pct create "$CTID" "${TSTORAGE}:vztmpl/${TEMPLATE}" \
    --hostname "$CT_HOSTNAME" --ostype debian --unprivileged 1 --features nesting=1,keyctl=1 \
    --cores "$CORES" --memory "$RAM" --swap "$SWAP" --rootfs "${STORAGE}:${DISK}" \
    --net0 "$net" --onboot 1 --timezone host --tags nuorb \
    --description "NuOrb, self-hosted voice assistant. ${GITHUB}"
  CREATED="$CTID"
  run "$(t "Starting container $CTID" "Container $CTID starten")" pct start "$CTID"
  wait_network "$CTID"
  setup_ct "$CTID"

  local ip="${NET_IP%/*}"
  [ "$NET_IP" = dhcp ] && ip=$(ct_ip "$CTID")
  install_nuorb "$CTID" "$ip"
  CREATED=""
  summary "$CTID"
  [ "$NET_IP" = dhcp ] && printf '   %s\n\n' "$(t "Tip: give the container a fixed address in your router (DHCP reservation), so phones always find it." \
                                                  "Tipp: Dem Container im Router eine feste Adresse geben (DHCP-Reservierung), damit Smartphones ihn immer finden.")"
  return 0
}

# ct_generation_ok ID: 0, wenn im Container die neue Generation (ab 0.7.8) läuft oder noch kein NuOrb. Liest nur.
# Dieselbe Regel wie old_generation_check in install.sh: die Version in /root/nuorb/.env entscheidet, ohne Version das
# Zustands-Volume. CT_VERSION nennt die gefundene Version für die Meldung.
CT_VERSION=""
ct_generation_ok() {
  local v
  CT_VERSION=$(pct exec "$1" -- sed -n 's/^NUORB_VERSION=//p' /root/nuorb/.env 2>/dev/null | tail -n 1 || true)
  v="${CT_VERSION#v}"
  if [ -n "$v" ]; then
    case "$v" in dev-*) return 0 ;; esac
    [[ "$v" =~ ^[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4}(-dev\.[0-9]{1,4})?$ ]] || return 1
    [ "$(printf '%s\n' 0.7.8 "${v%%-*}" | sort -V | head -n 1)" = 0.7.8 ]
    return
  fi
  pct exec "$1" -- docker volume inspect nuorb_state >/dev/null 2>&1 && return 0
  ! pct exec "$1" -- docker volume inspect nuorb_data >/dev/null 2>&1 || { CT_VERSION="vor 0.7.8"; return 1; }
}

cmd_update() {
  local id="$CTID"
  if [ -z "$id" ]; then
    local cts; cts=$(nuorb_cts)
    [ -n "$cts" ] || die "$(t "No NuOrb container (tag nuorb) found. Pass the ID: update <ID>" "Kein NuOrb-Container (Tag nuorb) gefunden. Bitte die ID angeben: update <ID>")"
    if [ "$(printf '%s\n' "$cts" | wc -l)" -eq 1 ]; then id=${cts%%|*}
    elif [ "$WT" = 1 ]; then
      local items=() l
      while IFS= read -r l; do items+=("${l%%|*}" "$(printf '%s' "$l" | cut -d'|' -f2,3 | tr '|' ' ')"); done <<< "$cts"
      wt --title "Update" --menu "$(t "Which NuOrb container?" "Welcher NuOrb-Container?")" 16 60 6 "${items[@]}"; id="$A"
    else
      die "$(t "Several NuOrb containers, pass the ID: update <ID>" "Mehrere NuOrb-Container, bitte die ID angeben: update <ID>")" "$(printf '%s\n' "$cts" | tr '|' ' ')"
    fi
  fi
  is_uint "$id" || die "$(t "Container ID: a number." "Container-ID: eine Zahl.")"
  pct status "$id" >/dev/null 2>&1 || die "$(t "Container $id does not exist." "Container $id gibt es nicht.")"
  step "$(t "Updating NuOrb in container $id" "NuOrb in Container $id aktualisieren")"
  if ! pct status "$id" | grep -q running; then
    run "$(t "Starting container $id" "Container $id starten")" pct start "$id"
    wait_network "$id"
  fi
  # From v0.7.8 a new installation only: a container with an older NuOrb stays exactly as it is (no tools, no Debian update)
  ct_generation_ok "$id" || die "$(t "Container $id runs an older NuOrb ($CT_VERSION). Version 0.7.8 is a new installation only, older versions are not updated. Nothing was changed." \
                                      "Container $id hat ein älteres NuOrb ($CT_VERSION). Version 0.7.8 gibt es nur als Neuinstallation, ältere Versionen werden nicht aktualisiert. Es wurde nichts geändert.")" \
    "$(t "Keep updating it with its own script:" "Weiter mit seinem eigenen Skript aktualisieren:") bash -c \"\$(curl -fsSL ${GITHUB}/releases/download/v0.7.7/nuorb-lxc.sh)\" _ update $id" \
    "$(t "Or create a new container for 0.7.8:" "Oder einen neuen Container für 0.7.8 anlegen:") ... _ install"
  # Also refresh the tools of containers from before v0.7.8: their nuorb-setup-code and nuorb-reset-password
  # look in the old folder only, and their update would take a development preview back to an older release
  if ! pct exec "$id" -- test -x /usr/local/bin/update || ! pct exec "$id" -- grep -q nuorb-state /usr/local/bin/nuorb-reset-password \
     || ! pct exec "$id" -- grep -q NUORB_UPDATE_TOOL=2 /usr/local/bin/update; then
    setup_ct "$id"
  fi
  printf '\n## %s  update in %s\n' "$(date '+%F %T')" "$id" >> "$LOG"
  local lang_arg=()
  [ -n "$NU_LANG" ] && lang_arg=(--lang "$NU_LANG")
  pct exec "$id" -- env NUORB_RELEASE="$RELEASE" /usr/local/bin/update "${lang_arg[@]}" "${MORE_ARGS[@]}" 2>&1 | tee -a "$LOG" | screen \
    || die "$(t "Update failed in container $id. Log:" "Update in Container $id fehlgeschlagen. Log:") $LOG"
  summary "$id"
}

# ------------------------------------------------------------------ main
# For tests: load the functions only (NUORB_LIB_ONLY=1 source nuorb-lxc.sh)
# shellcheck disable=SC2317  # exit is reached when the file is run instead of sourced
if [ "${NUORB_LIB_ONLY:-}" = 1 ]; then trap - EXIT ERR; return 0 2>/dev/null || exit 0; fi
bootstrap
printf '%sNuOrb%s · %s\n' "$B" "$N" "$(t "self-hosted voice assistant · Proxmox VE container" "selbst gehosteter Sprachassistent · Proxmox-VE-Container")"
check_host
if [ "$CMD" = auto ]; then
  CMD=install
  existing=$(nuorb_cts)
  if [ -n "$existing" ]; then
    if [ "$WT" = 1 ]; then
      items=()
      while IFS= read -r l; do items+=("${l%%|*}" "$(t "Update" "Aktualisieren"): $(printf '%s' "$l" | cut -d'|' -f2,3 | tr '|' ' ')"); done <<< "$existing"
      items+=(new "$(t "Create a new NuOrb container" "Neuen NuOrb-Container anlegen")")
      wt --title "NuOrb" --menu "$(t "NuOrb containers on this host:" "NuOrb-Container auf diesem Host:")" 16 72 6 "${items[@]}"; choice="$A"
      if [ "$choice" != new ]; then CMD=update; CTID="$choice"; fi
    elif [ "$(printf '%s\n' "$existing" | wc -l)" -eq 1 ]; then
      CMD=update
    else
      die "$(t "Several NuOrb containers exist. Choose: update <ID> or install" "Es gibt mehrere NuOrb-Container. Bitte wählen: update <ID> oder install")" "$(printf '%s\n' "$existing" | tr '|' ' ')"
    fi
  fi
fi
case "$CMD" in
  install) cmd_install ;;
  update) cmd_update ;;
esac
