#!/usr/bin/env bash
# NuOrb Coding-Sandbox (PoC): Schlüsselpaar für hermes -> Sandbox erzeugen. Nur lokal (ssh-keygen), kein Netz.
#   docker/sandbox/make-keys.sh [ZIELORDNER]     (Standard: docker/sandbox/keys, per .gitignore ausgeschlossen)
# Ergebnis: id_ed25519 (privat, gehört später nur hermes im NuOrb-Container), authorized_keys (öffentlich, für die
# Sandbox). Den privaten Schlüssel NICHT per Bind-Mount einhängen, sondern so in den Testcontainer legen:
#   docker exec -u hermes nuorb-test mkdir -p -m 0700 /opt/data/coding/ssh
#   docker exec -i -u root nuorb-test install -o hermes -g hermes -m 0600 /dev/stdin \
#     /opt/data/coding/ssh/id_ed25519 < ZIELORDNER/id_ed25519
# In Phase 1 erzeugt nuorb-init das Paar selbst (Abschnitt 4 im Konzept), dieses Skript ist nur für den PoC.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
dir="${1:-$here/keys}"
umask 077
mkdir -p "$dir"
if [ -e "$dir/id_ed25519" ]; then
  echo "$dir/id_ed25519 gibt es schon, nichts geändert." >&2
else
  ssh-keygen -q -t ed25519 -N '' -C nuorb-coding -f "$dir/id_ed25519"
fi
# restrict: kein Forwarding, kein PTY-Zwang, kein ~/.ssh/rc (die Sandbox stellt es zusätzlich selbst voran)
printf 'restrict %s\n' "$(cut -d' ' -f1,2 "$dir/id_ed25519.pub")" > "$dir/authorized_keys"
chmod 0644 "$dir/authorized_keys" "$dir/id_ed25519.pub"
echo "Fertig: $dir/id_ed25519 (privat), $dir/authorized_keys (für die Sandbox)"
