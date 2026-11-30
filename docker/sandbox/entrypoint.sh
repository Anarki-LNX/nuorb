#!/bin/bash
# NuOrb Coding-Sandbox: Start als coder (ohne root, ohne Capabilities).
#  1. eigener Host-Schlüssel je Start (nur im tmpfs /run, nie im Image oder Volume)
#  2. authorized_keys in einem eigenen Ordner aus dem schreibgeschützten Volume coding_pub ableiten und laufend
#     nachführen (Review Welle 3 W11): NuOrb zieht den Schlüssel bei jedem Start zurück und veröffentlicht ihn erst,
#     wenn er zum aktuellen privaten Schlüssel passt. Ein alter Schlüssel gilt so spätestens nach 2 s nicht mehr, egal
#     in welcher Reihenfolge die Container starten und auch nach einem bloßen Neustart von NuOrb.
#  3. sshd lauscht nur auf 127.0.0.1:2222 IN der Sandbox, socat reicht den Unix-Socket im Volume dorthin durch.
#     Von außen gibt es keinen TCP-Port. Wer sich verbinden will, braucht Zugriff auf das Socket-Volume und den Schlüssel.
set -euo pipefail
KEYS=/run/sshd-keys
SOCK_DIR=/opt/nuorb-sandbox/sock
SOCK="$SOCK_DIR/ssh.sock"
AUTH_SRC=/etc/nuorb-sandbox/sandbox-ed25519.pub

# Nur den Schlüssel selbst übernehmen (erste Zeile, Typ und Base64), Optionen aus dem Mount verwerfen und immer
# „restrict“ voranstellen: kein Forwarding, kein PTY-Zwang, kein ~/.ssh/rc, auch wenn sshd_config einmal lockerer
# wäre. Keine oder keine gültige Datei: keine Ausgabe.
auth_line() {
  head -c 4096 "$AUTH_SRC" 2>/dev/null | head -n 1 | grep -oE '^ssh-ed25519 [A-Za-z0-9+/=]+' | sed 's/^/restrict /' || true
}
AUTH_CUR=none
# authorized_keys an die Quelle angleichen (atomar ersetzt). Kein gültiger Schlüssel: leere Datei, niemand kommt hinein.
sync_key() {
  local line
  line=$(auth_line)
  [ "$line" != "$AUTH_CUR" ] || return 0
  (umask 077; printf '%s' "${line:+$line$'\n'}" > "$KEYS/.authorized_keys.new")
  mv -f "$KEYS/.authorized_keys.new" "$KEYS/authorized_keys"
  AUTH_CUR=$line
  if [ -n "$line" ]; then echo "nuorb-sandbox: Schlüssel übernommen" >&2
  else echo "nuorb-sandbox: kein gültiger Schlüssel veröffentlicht, Anmeldung gesperrt" >&2; fi
}
# Ende der Schlüsselfunktionen

[ "$(id -u)" != 0 ] || { echo "nuorb-sandbox: läuft als root, Abbruch" >&2; exit 1; }
# Den öffentlichen Schlüssel veröffentlicht der NuOrb-Container (nuorb_coding.py prepare) erst nach dem Start der
# Sandbox: bis 300 s warten
for _i in $(seq 300); do [ -n "$(auth_line)" ] && break; sleep 1; done
[ -n "$(auth_line)" ] || { echo "nuorb-sandbox: kein gültiger ssh-ed25519-Schlüssel in $AUTH_SRC, Abbruch" >&2; exit 1; }

# Projektcode nur für nuorb im NuOrb-Container lesbar (Gruppe 10010, ro-Mount /opt/nuorb-sbx/work), nicht für
# hermes oder hermescode: /workspace 2750 coder:10010, neue Dateien und Ordner mit umask 027 (sshd vererbt sie den
# Sitzungen, UsePAM no). setgid: neue Ordner erben die Gruppe. Das ist nur die erste Schicht (coder könnte die Wurzel
# selbst öffnen); die Grenze ist der Elternordner /opt/nuorb-sbx im NuOrb-Image, root:nuorb 0750 (Review Gate D G5).
chgrp 10010 /workspace && chmod 2750 /workspace || { echo "nuorb-sandbox: /workspace nicht einstellbar (Gruppe 10010?)" >&2; exit 1; }

umask 077
mkdir -p "$KEYS"
rm -f "$KEYS"/*
ssh-keygen -q -t ed25519 -N '' -C nuorb-sandbox-host -f "$KEYS/ssh_host_ed25519_key"
sync_key
chmod 0600 "$KEYS"/*

/usr/sbin/sshd -t -f /etc/ssh/sshd_config.nuorb
umask 027

rm -f "$SOCK"
/usr/sbin/sshd -D -e -f /etc/ssh/sshd_config.nuorb &
# mode=0666: verbinden darf, wer den Socket sieht (im NuOrb-Container nur schreibgeschützt eingehängt), anmelden nur
# mit dem Schlüssel. unlink-early: alter Socket von einem früheren Start stört nicht.
socat -lf /dev/stderr "UNIX-LISTEN:$SOCK,fork,unlink-early,mode=0666,backlog=16" TCP:127.0.0.1:2222,connect-timeout=5 &
# Schlüssel nachführen (siehe oben). sshd liest authorized_keys bei jeder Anmeldung neu, bestehende Sitzungen bleiben.
while sleep 2; do sync_key; done &
# Endet einer der drei Prozesse, endet die Sandbox (restart-Policy von Compose startet neu): ohne die Schleife gälte
# ein alter Schlüssel weiter
wait -n
echo "nuorb-sandbox: sshd, socat oder die Schlüsselschleife beendet, Container stoppt" >&2
exit 1
