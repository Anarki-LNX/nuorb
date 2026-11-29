#!/bin/bash
# NuOrb Coding-Sandbox: Start als coder (ohne root, ohne Capabilities).
#  1. eigener Host-Schlüssel je Start (nur im tmpfs /run, nie im Image oder Volume)
#  2. authorized_keys aus dem schreibgeschützten Mount in einen eigenen Ordner kopieren (sshd StrictModes verlangt
#     Besitzer coder oder root, ein Bind-Mount vom Rechner gehört meist einem anderen Benutzer)
#  3. sshd lauscht nur auf 127.0.0.1:2222 IN der Sandbox, socat reicht den Unix-Socket im Volume dorthin durch.
#     Von außen gibt es keinen TCP-Port. Wer sich verbinden will, braucht Zugriff auf das Socket-Volume und den Schlüssel.
set -euo pipefail
KEYS=/run/sshd-keys
SOCK_DIR=/opt/nuorb-sandbox/sock
SOCK="$SOCK_DIR/ssh.sock"
AUTH_SRC=/etc/nuorb-sandbox/authorized_keys

[ "$(id -u)" != 0 ] || { echo "nuorb-sandbox: läuft als root, Abbruch" >&2; exit 1; }
[ -s "$AUTH_SRC" ] || { echo "nuorb-sandbox: $AUTH_SRC fehlt oder ist leer, Abbruch" >&2; exit 1; }

umask 077
mkdir -p "$KEYS"
rm -f "$KEYS"/*
ssh-keygen -q -t ed25519 -N '' -C nuorb-sandbox-host -f "$KEYS/ssh_host_ed25519_key"
# Nur den Schlüssel selbst übernehmen (Typ und Base64), Optionen aus dem Mount verwerfen und immer „restrict“
# voranstellen: kein Forwarding, kein PTY-Zwang, kein ~/.ssh/rc, auch wenn sshd_config einmal lockerer wäre
grep -oE 'ssh-ed25519 [A-Za-z0-9+/=]+' "$AUTH_SRC" | sed 's/^/restrict /' > "$KEYS/authorized_keys" || true
[ -s "$KEYS/authorized_keys" ] || { echo "nuorb-sandbox: kein gültiger ssh-ed25519-Schlüssel in $AUTH_SRC" >&2; exit 1; }
chmod 0600 "$KEYS"/*

/usr/sbin/sshd -t -f /etc/ssh/sshd_config.nuorb

rm -f "$SOCK"
/usr/sbin/sshd -D -e -f /etc/ssh/sshd_config.nuorb &
# mode=0666: verbinden darf, wer den Socket sieht (im NuOrb-Container nur schreibgeschützt eingehängt), anmelden nur
# mit dem Schlüssel. unlink-early: alter Socket von einem früheren Start stört nicht.
socat -lf /dev/stderr "UNIX-LISTEN:$SOCK,fork,unlink-early,mode=0666,backlog=16" TCP:127.0.0.1:2222,connect-timeout=5 &
# Endet einer der beiden Prozesse, endet die Sandbox (restart-Policy von Compose startet neu)
wait -n
echo "nuorb-sandbox: sshd oder socat beendet, Container stoppt" >&2
exit 1
