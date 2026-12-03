#!/usr/bin/env bash
# Prepares Debian 12 for NuOrb inside a Proxmox LXC container.
#
# Used in two places, so both ways end with the same system:
#   * proxmox/nuorb-lxc.sh runs it in a freshly created container (as root).
#   * proxmox/build-template.sh runs it with --template in a chroot to build the
#     ready made template nuorb-lxc-<version>-amd64.tar.zst.
#
# It installs Docker Engine and Compose from download.docker.com, the GitHub CLI gh
# from cli.github.com (origin check of NuOrb releases, no login), the command
# `update` (pulls the newest NuOrb image, keeps settings and data) and a short
# notice with the addresses at login. With --template it also installs a first
# boot service that runs the NuOrb installer once the container has network.
#
# NuOrb itself is installed by install.sh from the repository root, with the
# same questions, ports and volumes as a plain Docker installation.
set -Eeuo pipefail

export DEBIAN_FRONTEND=noninteractive LANG=C.UTF-8 LC_ALL=C.UTF-8
unset LANGUAGE

TEMPLATE=0
case "${1:-}" in
  --template) TEMPLATE=1 ;;
  "") ;;
  *) echo "usage: ct-setup.sh [--template]" >&2; exit 2 ;;
esac

[ "$(id -u)" -eq 0 ] || { echo "ct-setup.sh: run as root" >&2; exit 1; }
# shellcheck disable=SC1091
. /etc/os-release
[ "${ID:-}" = debian ] || { echo "ct-setup.sh: Debian is needed, found ${ID:-unknown}" >&2; exit 1; }
CODENAME="${VERSION_CODENAME:-bookworm}"
ARCH="$(dpkg --print-architecture)"

say() { printf ':: %s\n' "$*"; }

# ------------------------------------------------------------------ Debian
say "updating Debian ${VERSION_ID:-} (${CODENAME})"
apt-get update -qq
apt-get -y -qq -o Dpkg::Options::=--force-confold dist-upgrade >/dev/null
apt-get install -y -qq --no-install-recommends ca-certificates curl gnupg iproute2 >/dev/null

# ------------------------------------------------------------------ Docker
say "installing Docker Engine and Compose (download.docker.com)"
install -m 0755 -d /etc/apt/keyrings
curl -fsSL --retry 3 https://download.docker.com/linux/debian/gpg -o /etc/apt/keyrings/docker.asc
chmod a+r /etc/apt/keyrings/docker.asc
printf 'deb [arch=%s signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/debian %s stable\n' \
  "$ARCH" "$CODENAME" > /etc/apt/sources.list.d/docker.list
apt-get update -qq
apt-get install -y -qq docker-ce docker-ce-cli containerd.io docker-compose-plugin >/dev/null
# small logs, the NuOrb compose file limits its own logs as well
if [ ! -s /etc/docker/daemon.json ]; then
  mkdir -p /etc/docker
  printf '{\n  "log-driver": "json-file",\n  "log-opts": { "max-size": "10m", "max-file": "3" }\n}\n' > /etc/docker/daemon.json
fi
if [ "$TEMPLATE" = 1 ]; then
  systemctl enable docker.service containerd.service >/dev/null 2>&1 || true
else
  systemctl enable --now docker >/dev/null 2>&1 || true
  if ! docker info >/dev/null 2>&1; then
    echo "Docker does not start in this container." >&2
    echo "On the Proxmox host: pct set <ID> -features nesting=1,keyctl=1 and restart the container." >&2
    exit 1
  fi
fi

# ------------------------------------------------------------------ GitHub CLI (origin check of NuOrb releases)
# From v0.7.8 install.sh --yes (update, first start, nuorb-lxc.sh) only installs a release after a current gh has
# verified its origin (gh attestation verify, no login). The Debian package is too old for that, so gh comes from the
# apt repository of cli.github.com. The key is only used if every primary key in it is known and the current one is
# there (same list in install.sh, a test compares them). On failure the repository and key are removed again and the
# setup stops with a clear message. install.sh repairs a missing gh in such a container on its own (lxc_ensure_gh).
NUORB_GH_KEY_URL="https://cli.github.com/packages/githubcli-archive-keyring.gpg"
NUORB_GH_KEY_FPRS="7F38BBB59D064DBCB3D84D725612B36462313325 2C6106201985B60E6C7AC87323F3D4EA75716059"   # current first
NUORB_GH_ROOT="${NUORB_GH_ROOT:-}"   # tests only: root for /etc/apt
gh_usable() {   # gh_usable GH: gh can verify the way install.sh and the update helper ask for
  local help
  command -v "$1" >/dev/null 2>&1 || return 1
  help=$(GH_PROMPT_DISABLED=1 "$1" attestation verify --help 2>/dev/null) || return 1
  case "$help" in *--source-ref*) ;; *) return 1 ;; esac
  case "$help" in *--deny-self-hosted-runners*) ;; *) return 1 ;; esac
  case "$help" in *--signer-workflow*) return 0 ;; *) return 1 ;; esac
}
write_gh_pin() {   # write_gh_pin FILE: apt takes only gh from cli.github.com, dist-upgrade never replaces other packages from there
  local pref="$1"
  printf '%s\n' "# NuOrb: from cli.github.com only gh, never other packages (written by ct-setup.sh)" \
    "Package: gh" "Pin: origin cli.github.com" "Pin-Priority: 500" "" \
    "Package: *" "Pin: origin cli.github.com" "Pin-Priority: 100" > "$pref" || return 1
}
ensure_gh() {   # ensure_gh: a current gh afterwards, else rc 1 and nothing left behind
  local tmp key="$NUORB_GH_ROOT/etc/apt/keyrings/githubcli-archive-keyring.gpg"
  local list="$NUORB_GH_ROOT/etc/apt/sources.list.d/github-cli.list" fprs f good=0
  local pref="$NUORB_GH_ROOT/etc/apt/preferences.d/nuorb-github-cli"   # pinning: only gh from there
  # source already there (also by hand after the instructions of cli.github.com): add the pinning
  if [ -f "$list" ] && [ ! -f "$pref" ]; then install -d -m 0755 "${pref%/*}" && write_gh_pin "$pref" || true; fi
  gh_usable gh && return 0
  tmp=$(mktemp -d) || return 1
  if curl -fsSL --retry 3 "$NUORB_GH_KEY_URL" -o "$tmp/key.gpg"; then
    fprs=$(GNUPGHOME="$tmp" gpg --batch --show-keys --with-colons "$tmp/key.gpg" 2>/dev/null \
             | awk -F: '$1 == "pub" {p = 1; next} $1 == "fpr" && p {print $10; p = 0}') || fprs=""
    good=1
    [ -n "$fprs" ] || good=0
    for f in $fprs; do case " $NUORB_GH_KEY_FPRS " in *" $f "*) ;; *) good=0 ;; esac; done   # only known keys
    case "$fprs" in *"${NUORB_GH_KEY_FPRS%% *}"*) ;; *) good=0 ;; esac                          # current one there
    [ "$good" = 1 ] || echo "the key of cli.github.com has an unknown fingerprint, not used" >&2
  fi
  if [ "$good" = 1 ] && install -d -m 0755 "${key%/*}" "${list%/*}" "${pref%/*}" && write_gh_pin "$pref" \
     && install -m 0644 "$tmp/key.gpg" "$key" \
     && printf 'deb [arch=%s signed-by=%s] https://cli.github.com/packages stable main\n' \
          "$ARCH" "/etc/apt/keyrings/githubcli-archive-keyring.gpg" > "$list" \
     && apt-get update -qq && apt-get install -y -qq gh >/dev/null && gh_usable gh; then
    rm -rf "$tmp"
    return 0
  fi
  rm -f "$list" "$key" "$pref"; rm -rf "$tmp"
  return 1
}
say "installing the GitHub CLI gh (cli.github.com) for the origin check of NuOrb releases"
if ! ensure_gh; then
  echo "Could not install a current GitHub CLI gh from cli.github.com. NuOrb was not installed." >&2
  echo "NuOrb releases are only installed after gh has verified their origin (no login needed)." >&2
  echo "Fix: check the internet connection and run the setup again, or install gh by hand:" >&2
  echo "  https://github.com/cli/cli/blob/trunk/docs/install_linux.md" >&2
  exit 1
fi

# ------------------------------------------------------------------ release helper (install.sh checked against SHA256SUMS)
mkdir -p /usr/local/lib/nuorb
cat > /usr/local/lib/nuorb/release.sh <<'EOF'
# NuOrb: install.sh aus einem Release laden und gegen dessen SHA256SUMS prüfen (für update und den ersten Start).
NUORB_DL="${NUORB_DL_BASE:-https://github.com/Anarki-LNX/nuorb/releases}"
nuorb_release_latest() {   # gibt das Tag des neuesten Releases aus, z. B. v0.7.0
  local u t
  u=$(curl -fsSLI -o /dev/null -w '%{url_effective}' "$NUORB_DL/latest" 2>/dev/null) || return 1
  t="${u##*/}"
  case "$t" in v[0-9]*) printf '%s\n' "$t" ;; *) return 1 ;; esac
}
nuorb_fetch_install() {   # nuorb_fetch_install TAG ZIEL
  local tag="$1" dest="$2" sums want got
  sums=$(curl -fsSL --retry 3 "$NUORB_DL/download/$tag/SHA256SUMS") || { echo "SHA256SUMS of $tag not found" >&2; return 1; }
  want=$(printf '%s\n' "$sums" | awk '$2 == "install.sh" || $2 == "*install.sh" {print $1; exit}')
  [ -n "$want" ] || { echo "install.sh is not listed in SHA256SUMS of $tag" >&2; return 1; }
  curl -fsSL --retry 3 "$NUORB_DL/download/$tag/install.sh" -o "$dest" || return 1
  got=$(sha256sum "$dest" | cut -d' ' -f1)
  if [ "$got" != "$want" ]; then rm -f "$dest"; echo "install.sh does not match SHA256SUMS of $tag, nothing changed" >&2; return 1; fi
}
EOF
chmod 0644 /usr/local/lib/nuorb/release.sh

# ------------------------------------------------------------------ update command
say "installing the command: update"
cat > /usr/local/bin/update <<'EOF'
#!/usr/bin/env bash
# NuOrb update inside the Proxmox container: updates Debian and Docker, installs
# the newest NuOrb release and restarts it. Settings and data stay.
#   update --release v0.7.8-dev.3   a development preview (only the same or a newer one)
#   update --switch-to-release      from a development preview to the newest release
# On a development preview a plain update stays on that preview (Debian, Docker and the same NuOrb version, options like
# --coding apply). It never goes to a release by itself: a release could be older, and older installers do not check that.
# NUORB_UPDATE_TOOL=2 (nuorb-lxc.sh renews older versions of this command)
set -Eeuo pipefail
[ "$(id -u)" -eq 0 ] || { echo "update: run as root" >&2; exit 1; }
export DEBIAN_FRONTEND=noninteractive LANG=C.UTF-8 LC_ALL=C.UTF-8 HOME=/root
# shellcheck disable=SC1091
. /usr/local/lib/nuorb/release.sh
TAG="${NUORB_RELEASE:-}" SWITCH=0 ARGS=()
while [ $# -gt 0 ]; do
  case "$1" in
    --release) [ $# -ge 2 ] || { echo "update: --release needs a tag, e.g. v0.7.8-dev.3" >&2; exit 1; }; TAG="$2"; shift ;;
    --switch-to-release) SWITCH=1; ARGS+=("$1") ;;
    *) ARGS+=("$1") ;;
  esac
  shift
done
DEV='^v[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4}-dev\.[0-9]{1,4}$'
if [ -n "$TAG" ] && ! [[ "$TAG" =~ ^v[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4}(-dev\.[0-9]{1,4})?$ ]]; then
  echo "update: $TAG is not a NuOrb release (vX.Y.Z or vX.Y.Z-dev.N)" >&2; exit 1
fi
CUR=$(sed -n 's/^NUORB_VERSION=//p' /root/nuorb/.env 2>/dev/null | tail -n 1 || true)
if [ "$SWITCH" = 0 ]; then
  case "$CUR" in
    *-dev.*|dev-*)
      if [ -z "$TAG" ] && [[ "v$CUR" =~ $DEV ]]; then
        TAG="v$CUR"
        echo ":: this container runs the development preview $CUR and stays on it (newer preview: update --release vX.Y.Z-dev.N)"
      elif ! [[ "$TAG" =~ $DEV ]]; then
        echo "This container runs NuOrb $CUR (development version). Nothing was changed." >&2
        echo "  a newer preview:          update --release vX.Y.Z-dev.N   (https://github.com/Anarki-LNX/nuorb/releases)" >&2
        echo "  to a release (once one is newer than this version): update --switch-to-release" >&2
        exit 1
      fi ;;
  esac
fi
echo ":: updating Debian and Docker"
apt-get update -qq
apt-get -y -qq -o Dpkg::Options::=--force-confold dist-upgrade >/dev/null
[ -n "$TAG" ] || TAG=$(nuorb_release_latest) || { echo "newest NuOrb release not found (internet?)" >&2; exit 1; }
echo ":: updating NuOrb to $TAG"
nuorb_fetch_install "$TAG" /root/nuorb-install.sh
bash /root/nuorb-install.sh --yes --no-firewall --release "$TAG" "${ARGS[@]}"
rm -f /root/nuorb-install.sh
docker image prune -f >/dev/null 2>&1 || true
EOF
chmod 0755 /usr/local/bin/update

# ------------------------------------------------------------------ setup code and password reset
cat > /usr/local/bin/nuorb-setup-code <<'EOF'
#!/usr/bin/env bash
# Prints the NuOrb setup code (exists only while no admin password is set).
# since v0.7.8 the state is in its own volume (/opt/nuorb-state), before that in /opt/data
code=$(docker exec nuorb sh -c 'if [ -d /opt/nuorb-state/nuorb/admin ]; then cat /opt/nuorb-state/nuorb/admin/setup-code.txt; else cat /opt/data/nuorb/admin/setup-code.txt; fi' 2>/dev/null | tr -d '[:space:]')
if [ -n "$code" ]; then echo "$code"; exit 0; fi
if ! docker inspect nuorb >/dev/null 2>&1; then echo "NuOrb is not installed or not running (docker ps)." >&2; exit 1; fi
echo "No setup code: the admin password is already set. Forgot it? Run: nuorb-reset-password" >&2
exit 1
EOF
cat > /usr/local/bin/nuorb-reset-password <<'EOF'
#!/usr/bin/env bash
# Removes the NuOrb admin password and creates a new setup code. Settings,
# memory and paired phones stay. The old password file is kept as a backup.
set -Eeuo pipefail
[ "$(id -u)" -eq 0 ] || { echo "nuorb-reset-password: run as root" >&2; exit 1; }
if [ "${1:-}" != --yes ]; then
  read -r -p "Remove the NuOrb admin password and create a new setup code? [y/N] " a
  case "$a" in y|Y|yes|j|J|ja) ;; *) echo "Nothing changed."; exit 0 ;; esac
fi
docker exec -u 0 nuorb sh -c 'd=/opt/nuorb-state/nuorb/admin; [ -d "$d" ] || d=/opt/data/nuorb/admin; cd "$d" && if [ -f auth.json ]; then mv auth.json "auth.json.bak-$(date +%Y%m%d%H%M%S)"; fi; rm -f sessions.json'
docker restart nuorb >/dev/null
for _ in $(seq 1 60); do
  code=$(nuorb-setup-code 2>/dev/null || true)
  [ -n "$code" ] && break
  sleep 2
done
[ -n "${code:-}" ] || { echo "NuOrb did not create a setup code yet. Try again in a minute: nuorb-setup-code" >&2; exit 1; }
echo "New setup code: $code"
echo "Open the admin panel, enter the code and choose a new password."
EOF
chmod 0755 /usr/local/bin/nuorb-setup-code /usr/local/bin/nuorb-reset-password
# pct exec on the host does not search /usr/local/bin: links so that "pct exec <ID> -- nuorb-setup-code" works
ln -sf /usr/local/bin/nuorb-setup-code /usr/bin/nuorb-setup-code
ln -sf /usr/local/bin/nuorb-reset-password /usr/bin/nuorb-reset-password
ln -sf /usr/local/bin/update /usr/bin/update

# ------------------------------------------------------------------ login notice
cat > /etc/profile.d/nuorb.sh <<'EOF'
# NuOrb: addresses and setup code at login (written by proxmox/ct-setup.sh)
nuorb_notice() {
  local ip env=/root/nuorb/.env ui=8443 admin=8444 code=""
  ip=$(ip -4 -o addr show dev eth0 scope global 2>/dev/null | awk '{print $4}' | cut -d/ -f1 | head -n 1)
  if [ -r "$env" ]; then
    ui=$(sed -n 's/^NUORB_UI_PORT_PUBLIC=//p' "$env" | tail -1); ui=${ui:-8443}
    admin=$(sed -n 's/^NUORB_ADMIN_PORT_PUBLIC=//p' "$env" | tail -1); admin=${admin:-8444}
  fi
  echo
  if [ -f /var/lib/nuorb/firstboot-running ]; then
    echo "  NuOrb is being installed. Progress: tail -f /var/log/nuorb-firstboot.log"
  elif [ -f /var/lib/nuorb/firstboot-failed ]; then
    echo "  NuOrb installation failed. Details: /var/log/nuorb-firstboot.log, try again: update"
  fi
  echo "  NuOrb admin panel  https://${ip:-<IP>}:${admin}"
  echo "  NuOrb app          https://${ip:-<IP>}:${ui}"
  code=$(nuorb-setup-code 2>/dev/null || true)
  [ -n "$code" ] && echo "  Setup code         ${code}"
  echo "  Commands           update · update --coding (adds coding) · nuorb-setup-code · nuorb-reset-password"
  echo
}
[ "$(id -u)" -eq 0 ] && case "$-" in *i*) nuorb_notice ;; esac
unset -f nuorb_notice
EOF

# ------------------------------------------------------------------ first boot (template only)
if [ "$TEMPLATE" = 1 ]; then
  say "installing the first boot service"
  mkdir -p /var/lib/nuorb /etc/nuorb
  if [ -n "${NUORB_RELEASE:-}" ]; then printf '%s\n' "$NUORB_RELEASE" > /etc/nuorb/release; fi
  cat > /usr/local/sbin/nuorb-firstboot <<'EOF'
#!/usr/bin/env bash
# Runs once at the first start of a container made from the NuOrb template:
# waits for network and Docker, then installs NuOrb with install.sh.
set -uo pipefail
export LANG=C.UTF-8 LC_ALL=C.UTF-8 HOME=/root
STATE=/var/lib/nuorb
# shellcheck disable=SC1091
. /usr/local/lib/nuorb/release.sh
mkdir -p "$STATE"; rm -f "$STATE/firstboot-failed"; touch "$STATE/firstboot-running"
failed() { echo "NuOrb first boot: $*"; rm -f "$STATE/firstboot-running"; touch "$STATE/firstboot-failed"; exit 1; }
for _ in $(seq 1 150); do getent hosts github.com >/dev/null 2>&1 && break; sleep 2; done
getent hosts github.com >/dev/null 2>&1 || failed "no network or DNS after 5 minutes"
for _ in $(seq 1 30); do docker info >/dev/null 2>&1 && break; sleep 2; done
docker info >/dev/null 2>&1 || failed "Docker does not run. On the Proxmox host: pct set <ID> -features nesting=1,keyctl=1, then restart the container."
LANG_ARG=()
[ -r /etc/nuorb/lang ] && LANG_ARG=(--lang "$(tr -cd 'a-z' < /etc/nuorb/lang)")
# Release des Templates (beim Bauen eingetragen), sonst das neueste
# (auch eine Vorabversion vX.Y.Z-dev.N; ein ungültiger Eintrag fällt nie still auf das neueste Release zurück)
TAG=""
if [ -s /etc/nuorb/release ]; then
  TAG=$(head -n 1 /etc/nuorb/release | tr -d '[:space:]')
  [[ "$TAG" =~ ^v[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4}(-dev\.[0-9]{1,4})?$ ]] || failed "invalid release in /etc/nuorb/release: $TAG"
fi
[ -n "$TAG" ] || TAG=$(nuorb_release_latest) || failed "newest NuOrb release not found"
nuorb_fetch_install "$TAG" /root/nuorb-install.sh || failed "could not download or check install.sh of $TAG"
bash /root/nuorb-install.sh --yes --no-firewall --llm none --release "$TAG" "${LANG_ARG[@]}" || failed "install.sh failed"
rm -f /root/nuorb-install.sh "$STATE/firstboot-running"
touch "$STATE/firstboot-done"
EOF
  chmod 0755 /usr/local/sbin/nuorb-firstboot
  cat > /etc/systemd/system/nuorb-firstboot.service <<'EOF'
[Unit]
Description=NuOrb: install on first start
Wants=network-online.target docker.service
After=network-online.target docker.service
ConditionPathExists=!/var/lib/nuorb/firstboot-done

[Service]
# simple, not oneshot: the image download takes minutes and must not hold up the boot
Type=simple
ExecStart=/usr/local/sbin/nuorb-firstboot
StandardOutput=append:/var/log/nuorb-firstboot.log
StandardError=append:/var/log/nuorb-firstboot.log
TimeoutStartSec=0

[Install]
WantedBy=multi-user.target
EOF
  systemctl enable nuorb-firstboot.service >/dev/null 2>&1 \
    || ln -sf /etc/systemd/system/nuorb-firstboot.service /etc/systemd/system/multi-user.target.wants/nuorb-firstboot.service
fi

apt-get clean
rm -rf /var/lib/apt/lists/*
say "done"
