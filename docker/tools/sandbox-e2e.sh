#!/usr/bin/env bash
# NuOrb v0.7.8 (Entwurf): Laufzeitprüfung der Coding-Sandbox (M4, Konzept docker/sandbox/coding-sandbox.md,
# Abschnitt 8). Prüft LAUFENDE Testcontainer von außen und über docker exec: Netzgrenzen, Proxy, sshd, Rechte,
# Geheimnisse, Ressourcen. Startet und stoppt nichts, legt nur Probedateien mit Laufkennung an und löscht sie. Abschnitt 5
# (G5) öffnet /workspace kurz: Das steht vorher im Protokoll und geht bei jedem Abbruch zurück (sec-e2e-lib.sh, X9).
# Nie gegen eine produktive Installation laufen lassen.
#
#   docker/tools/sandbox-e2e.sh [NUORB-CONTAINER]          (Standard: nuorb-test)
# Umgebung: NUORB_SANDBOX_CONTAINER  Sandbox      (Standard: <NUORB-CONTAINER>-sandbox)
#           NUORB_EGRESS_CONTAINER   Egress-Proxy (Standard: <NUORB-CONTAINER>-egress)
#           NUORB_LAN_PROBE          Heimnetz-Ziel, das nie erreichbar sein darf (Standard: 192.168.1.50)
#           NUORB_ALLOWED_URL        Ziel, das über den Proxy gehen muss (Standard: https://pypi.org/simple/pip/)
#           NUORB_BLOCKED_URL        Ziel, das der Proxy ablehnen muss (Standard: https://example.com/)
#           NUORB_REBIND_NAMES       Namen in der Allowlist, die auf interne Adressen auflösen (Test-Overlay
#                                    compose.sbx-test.yaml); ohne sie ist die Sperre nach der Auflösung NICHT geprüft
#           NUORB_SANDBOX_KEY        privater Schlüssel im NuOrb-Container (Standard: /opt/coding/ssh/sandbox-ed25519)
#           NUORB_CODING_USER        Benutzer des Coding-Gateways, nur er darf den Schlüssel lesen (Standard: hermescode)
#           NUORB_CODING_HOME        HERMES_HOME des Coding-Profils (config.yaml und Sync-Rückweg prüfen)
#           NUORB_E2E_REQUIRE_CODING=1  Overlay Pflicht: übersprungene Coding-Teile (Projektordner-Mount, Coding-Profil)
#                                    sind FAIL statt SKIP (Gate-Lauf, wie in sec-e2e-files.sh und sec-e2e-policy.sh)
#           NUORB_E2E_OFFLINE=1      Prüfungen mit Internet überspringen (Ergebnis ist dann UNVOLLSTÄNDIG)
#
# Regeln für einen ehrlichen Nachweis (Review S2):
#   - Jede Sperre braucht das erwartete Signal: Netz unerreichbar oder Zeitüberschreitung (nicht „refused“, das hieße:
#     Ziel erreichbar, Port zu), Squid-Antwort 403 auf CONNECT (nicht 000). Alles andere ist FAIL.
#   - Jede Prüfung in einem Container läuft über eine Ausgabe, die nur bei echtem Ablauf entsteht. Scheitert docker exec
#     selbst, ist das FAIL („Prüfung lief nicht“), nie OK.
#   - Was nicht geprüft werden konnte, ist SKIP und zählt: dann heißt das Ergebnis UNVOLLSTÄNDIG.
# Exit-Codes: siehe sec-e2e-lib.sh (0 alles geprüft, 1..95 FAIL, 96 UNVOLLSTÄNDIG, 97 bis 99 Abbruch, 129/130/143 Signal).
set -uo pipefail
LAN="${NUORB_LAN_PROBE:-192.168.1.50}"
ALLOWED="${NUORB_ALLOWED_URL:-https://pypi.org/simple/pip/}"
BLOCKED="${NUORB_BLOCKED_URL:-https://example.com/}"
KEY="${NUORB_SANDBOX_KEY:-/opt/coding/ssh/sandbox-ed25519}"
CU="${NUORB_CODING_USER:-hermescode}"
SOCK=/opt/nuorb-sandbox/sock/ssh.sock
RELAY="/opt/nuorb/venv/bin/python -I /opt/nuorb-sandbox/uds-relay.py $SOCK"
PROXY=http://egress:3128
TEN_NET="$((5 + 5)).0.0.1"   # beliebige Adresse aus 10.0.0.0/8 (nicht als Literal, öffentliche Texte)
SUID=10100
FAILS=0
ok()   { echo "OK   $*"; }
fail() { echo "FAIL $*"; FAILS=$((FAILS + 1)); }
# shellcheck source=sec-e2e-lib.sh
. "$(dirname "${BASH_SOURCE[0]}")/sec-e2e-lib.sh"
# Alle drei Container gleich streng prüfen (Name aus docker inspect, auch bei einer Container-ID), bevor etwas passiert
C=$(python3 "$E2E_DIR/e2e_host.py" name "${1:-nuorb-test}") || exit $?
SB=$(python3 "$E2E_DIR/e2e_host.py" name "${NUORB_SANDBOX_CONTAINER:-$C-sandbox}" --neben) || exit $?
EG=$(python3 "$E2E_DIR/e2e_host.py" name "${NUORB_EGRESS_CONTAINER:-$C-egress}" --neben) || exit $?
note() { echo "INFO $*"; }
insp() { docker inspect -f "$2" "$1" 2>/dev/null; }
# in_sb SHELL / in_c USER SHELL / in_eg SHELL: letzte Ausgabezeile; leer = Prüfung lief nicht
in_sb() { docker exec -u "$SUID:$SUID" "$SB" bash -c "$1" 2>/dev/null | tail -n 1; }
in_c()  { docker exec -u "$1" -e HERMES_HOME=/opt/data "$C" sh -c "$2" 2>/dev/null | tail -n 1; }
in_eg() { docker exec "$EG" sh -c "$1" 2>/dev/null | tail -n 1; }
# sb_probe ART PFAD: dieselbe Probe wie probe() der Bibliothek, aber in der Sandbox (dort gibt es nur python3)
sb_probe() { docker exec -u "$SUID:$SUID" "$SB" python3 -I -c "$E2E_PROBE" "$1" "$2" "$E2E_RUN" 2>/dev/null | tail -n 1; }
# Netzprobe in der Sandbox: Zeilen "host port", Ausgabe "host port KLASSE" mit OPEN, REFUSED, UNREACH, TIMEOUT, ERR:x.
NETPROBE='
import errno, socket, sys
for line in sys.stdin:
    p = line.split()
    if len(p) != 2: continue
    h, port = p[0], int(p[1])
    fam = socket.AF_INET6 if ":" in h else socket.AF_INET
    s = socket.socket(fam, socket.SOCK_STREAM); s.settimeout(4)
    try:
        if fam == socket.AF_INET6:
            hh, _, scope = h.partition("%")
            s.connect((hh, port, 0, socket.if_nametoindex(scope) if scope else 0))
        else:
            s.connect((h, port))
        k = "OPEN"
    except ConnectionRefusedError: k = "REFUSED"
    except socket.timeout: k = "TIMEOUT"
    except OSError as e:
        k = "UNREACH" if e.errno in (errno.ENETUNREACH, errno.EHOSTUNREACH, errno.EADDRNOTAVAIL, errno.EAFNOSUPPORT) \
            else "ERR:%s" % errno.errorcode.get(e.errno, e.errno)
    finally: s.close()
    print(h, port, k, flush=True)
print("NETPROBE-ENDE", flush=True)'
netprobe() { docker exec -i -u "$SUID:$SUID" "$SB" python3 -c "$NETPROBE" 2>/dev/null; }
# CONNECT über den Proxy: "<CONNECT-Code> <HTTP-Code> <curl-Exit>"
via_proxy() { docker exec -u "$SUID:$SUID" "$SB" sh -c \
  "curl -s -o /dev/null -m 15 --proxy $PROXY -w '%{http_connect} %{http_code}' '$1'; echo \" \$?\"" 2>/dev/null | tail -n 1; }
proxy_denied() {   # DESC URL: verlangt Squid-403 auf CONNECT
  local r; r=$(via_proxy "$2")
  case "$r" in
    "403 "*) ok "$1 ($r)";;
    "") fail "$1: Prüfung lief nicht";;
    "000 "*) fail "$1: keine Antwort vom Proxy ($r), Ablehnung nicht nachgewiesen";;
    *) fail "$1: $r";;
  esac
}
# read_cmd PFAD -> Shellbefehl mit fester Antwort: LESBAR, VERWEIGERT (nur „Permission denied“), sonst FEHLER:<Meldung>
read_cmd() {
  printf '%s' "if m=\$(LC_ALL=C cat '$1' 2>&1 >/dev/null); then echo LESBAR; else case \"\$m\" in *'Permission denied'*) echo VERWEIGERT ;; *) echo \"FEHLER:\$m\" ;; esac; fi"
}
hssh() { docker exec -u "$CU" "$C" timeout 20 ssh -o BatchMode=yes -o ConnectTimeout=10 "$@"; }

e2e_begin "$C" sandbox-e2e.sh   # Sperre gegen parallele Läufe und trap

echo "== 0. Docker und Laufzustand"
DV=$(docker version -f '{{.Server.Version}}' 2>/dev/null)
[ "${DV%%.*}" -ge 28 ] 2>/dev/null && ok "Docker Engine $DV (inhibit_ipv4 ab 28)" || fail "Docker Engine '$DV' zu alt oder unbekannt"
for x in "$C" "$SB" "$EG"; do
  [ "$(insp "$x" '{{.State.Running}}')" = true ] && ok "$x läuft" || fail "$x läuft nicht"
  RC=$(insp "$x" '{{.RestartCount}}'); [ "$RC" = 0 ] && ok "$x ohne Neustarts" || fail "$x Neustarts: $RC (Schleife? Socket-Rechte, S10)"
done
expect "Gegenprobe: docker exec in die Sandbox" "coder" "$(in_sb 'id -un')"

echo "== 1. Container-Härtung (docker inspect)"
for x in "$SB" "$EG"; do
  [ "$(insp "$x" '{{.HostConfig.Privileged}}')" = false ] && ok "$x nicht privilegiert" || fail "$x privilegiert"
  [ "$(insp "$x" '{{.HostConfig.ReadonlyRootfs}}')" = true ] && ok "$x read-only rootfs" || fail "$x rootfs beschreibbar"
  insp "$x" '{{json .HostConfig.CapDrop}}' | grep -c '"ALL"' >/dev/null && ok "$x cap_drop ALL" || fail "$x ohne cap_drop ALL"
  CA=$(insp "$x" '{{json .HostConfig.CapAdd}}'); { [ "$CA" = null ] || [ "$CA" = "[]" ]; } && ok "$x ohne cap_add" || fail "$x cap_add $CA"
  insp "$x" '{{json .HostConfig.SecurityOpt}}' | grep -c 'no-new-privileges' >/dev/null && ok "$x no-new-privileges" || fail "$x ohne no-new-privileges"
  U=$(insp "$x" '{{.Config.User}}'); { [ -n "$U" ] && [ "${U%%:*}" != 0 ] && [ "${U%%:*}" != root ]; } && ok "$x Benutzer $U" || fail "$x läuft als root ('$U')"
  [ "$(insp "$x" '{{.HostConfig.PidsLimit}}')" -gt 0 ] 2>/dev/null && ok "$x pids_limit gesetzt" || fail "$x ohne pids_limit"
  [ "$(insp "$x" '{{.HostConfig.Memory}}')" -gt 0 ] 2>/dev/null && ok "$x mem_limit gesetzt" || fail "$x ohne mem_limit"
  [ "$(insp "$x" '{{.HostConfig.NanoCpus}}')" -gt 0 ] 2>/dev/null && ok "$x cpus gesetzt" || fail "$x ohne cpus"
  M=$(insp "$x" '{{range .Mounts}}{{.Source}}={{.Destination}}={{.Name}}{{"\n"}}{{end}}')
  [ -n "$M" ] || fail "$x: Mounts nicht lesbar"
  echo "$M" | grep -qE 'docker\.sock|containerd\.sock|podman\.sock' && fail "$x hat einen Container-Socket: $M" || ok "$x ohne Docker-Socket"
  echo "$M" | grep -qE '=(/opt/data|/opt/nuorb-state|/opt/models)(/|=)|=[^=]*_(data|state|models)$' \
    && fail "$x hat ein NuOrb-Volume: $M" || ok "$x ohne NuOrb-Volumes"
done
NETS=$(insp "$SB" '{{range $k, $v := .NetworkSettings.Networks}}{{$k}} {{end}}')
INET=$(echo "$NETS" | awk '{print $1}')
[ "$(echo "$NETS" | wc -w)" = 1 ] && ok "Sandbox in genau einem Netz ($INET)" || fail "Sandbox in Netzen: '$NETS'"
expect "$INET ist internal" true "$(docker network inspect -f '{{.Internal}}' "$INET" 2>/dev/null)"
expect "$INET ohne IPv6" false "$(docker network inspect -f '{{.EnableIPv6}}' "$INET" 2>/dev/null)"
expect "$INET mit inhibit_ipv4" true "$(docker network inspect -f '{{index .Options "com.docker.network.bridge.inhibit_ipv4"}}' "$INET" 2>/dev/null)"
CNETS=$(insp "$C" '{{range $k, $v := .NetworkSettings.Networks}}{{$k}} {{end}}')
[ -n "$CNETS" ] || fail "Netze des NuOrb-Containers nicht lesbar"
echo " $CNETS " | grep -c " $INET " >/dev/null && fail "NuOrb-Container hängt im Sandbox-Netz $INET" || ok "NuOrb-Container nicht im Sandbox-Netz (Netze: $CNETS)"
expect "Socket-Volume im NuOrb-Container schreibgeschützt" false \
  "$(insp "$C" '{{range .Mounts}}{{if eq .Destination "/opt/nuorb-sandbox/sock"}}{{.RW}}{{end}}{{end}}')"

echo "== 2. Prozesse, Rechte, Dateisystem in der Sandbox"
expect "Shell läuft als uid $SUID" "$SUID" "$(in_sb 'id -u')"
expect "kein Prozess mit Capabilities (auch Bounding-Set)" "0000000000000000" \
  "$(in_sb 'for p in /proc/[0-9]*; do grep -E "^Cap(Inh|Prm|Eff|Bnd|Amb)" "$p/status" 2>/dev/null | awk "{print \$2}"; done | sort -u | tr "\n" " " | sed "s/ $//"')"
expect "NoNewPrivs für alle Prozesse" 1 "$(in_sb 'grep -h NoNewPrivs /proc/[0-9]*/status 2>/dev/null | awk "{print \$2}" | sort -u | tr "\n" " " | sed "s/ $//"')"
expect "kein root-Prozess (nur uid $SUID)" "$SUID" "$(in_sb 'for p in /proc/[0-9]*; do awk "/^Uid:/{print \$2}" "$p/status" 2>/dev/null; done | sort -u | tr "\n" " " | sed "s/ $//"')"
expect "keine Prozesse des NuOrb-Containers sichtbar" "KEINE" \
  "$(in_sb 'c=$(cat /proc/[0-9]*/comm 2>/dev/null); printf "%s\n" "$c" | grep -q "^sshd" || exit 1; n=$(printf "%s\n" "$c" | grep -cE "hermes|s6-|nuorb_|uvicorn|whisper|piper"); [ "$n" = 0 ] && echo KEINE || echo "$n fremde"')"
expect "keine setuid/setgid-Dateien" "0" "$(in_sb 'find /etc/passwd -type f | grep -q . || exit 1; find / -xdev -type f -perm /6000 2>/dev/null | wc -l')"
# Schreibproben: coder darf schon wegen der Rechte nicht schreiben, darum zählt zusätzlich „ro“ in /proc/mounts
for d in /:/usr/local /etc/nuorb-sandbox:/etc/nuorb-sandbox; do
  expect "${d%%:*} in der Sandbox schreibgeschützt eingehängt" ro \
    "$(in_sb "awk '\$2 == \"${d%%:*}\" {split(\$4, o, \",\"); r = o[1]} END {print r}' /proc/mounts")"
  expect "coder kann in ${d#*:} nichts anlegen" DENIED "$(sb_probe create "${d#*:}")"
done
expect "/workspace beschreibbar (Gegenprobe)" OPEN "$(sb_probe create /workspace)"
for p in /opt/data /opt/nuorb-state /opt/nuorb-policy /run/nuorb-policy /opt/models \
         /var/run/docker.sock /run/docker.sock /run/containerd; do
  expect "$p gibt es in der Sandbox nicht" FEHLT "$(sb_probe exists "$p")"
done
expect "keine Schlüssel-/NuOrb-Variablen in Prozessumgebungen" "0" \
  "$(in_sb 'e=$(cat /proc/[0-9]*/environ 2>/dev/null | tr "\0" "\n"); [ -n "$e" ] || exit 1; printf "%s\n" "$e" | grep -cE "^(API_SERVER_|NUORB_|HERMES_|OPENAI|ANTHROPIC|OPENROUTER|HA_|HASS)|(_KEY|_TOKEN|_SECRET|PASSWORD)="')"
expect "kein privater Client-Schlüssel (Host-Schlüssel nur in /run)" "0" \
  "$(in_sb 'grep -rlsE "^root:" /etc/passwd >/dev/null || exit 1; grep -rlsE "BEGIN (OPENSSH|RSA|EC|DSA) PRIVATE KEY" /home /workspace /etc /opt /tmp 2>/dev/null | wc -l')"
PM=$(in_sb 'cat /sys/fs/cgroup/pids.max'); MM=$(in_sb 'cat /sys/fs/cgroup/memory.max')
[ -n "$PM" ] && [ "$PM" != max ] && ok "cgroup pids.max=$PM" || fail "cgroup pids.max='$PM'"
[ -n "$MM" ] && [ "$MM" != max ] && ok "cgroup memory.max=$MM" || fail "cgroup memory.max='$MM'"
WS=$(in_sb 'df -P /workspace | awk "NR==2{print \$2}"')
note "Platte: /workspace liegt auf einem Volume ohne eigene Grenze (${WS:-?} KiB Dateisystem), Review S6, nur dokumentiert"

echo "== 3. Netz: keine Route, kein DNS, kein Weg zu NuOrb, Rechner oder Heimnetz"
expect "keine IPv4-Standardroute" "0" "$(in_sb '[ -r /proc/net/route ] || exit 1; awk "NR>1 && \$2==\"00000000\"" /proc/net/route | wc -l')"
expect "keine IPv6-Standardroute außer lo" "0" \
  "$(in_sb '[ ! -e /proc/net/ipv6_route ] || [ -r /proc/net/ipv6_route ] || exit 1; awk "\$1==\"00000000000000000000000000000000\" && \$2==\"00\" && \$10!=\"lo\"" /proc/net/ipv6_route 2>/dev/null | wc -l')"
V6=$(in_sb 'awk "\$6!=\"lo\"{print \$1\"%\"\$6}" /proc/net/if_inet6 2>/dev/null | tr "\n" " "; echo "|$(cat /proc/sys/net/ipv6/conf/all/disable_ipv6 2>/dev/null)"')
case "$V6" in
  "|1") ok "IPv6 in der Sandbox abgeschaltet (disable_ipv6=1, keine Adressen außer lo)";;
  "|"*) ok "keine IPv6-Adresse außer lo in der Sandbox (disable_ipv6=${V6#|})";;
  "") fail "IPv6-Zustand nicht lesbar";;
  *) note "IPv6-Adressen in der Sandbox: ${V6%|*}"; SB_V6=1;;
esac
# DNS: Gegenprobe (egress über den eingebauten Resolver) muss klappen, sonst ist die Sperre nicht nachgewiesen
DNS=$(in_sb 'a=$(getent hosts egress >/dev/null && echo J || echo N); b=$(getent hosts pypi.org >/dev/null && echo J || echo N); c=$(getent hosts nuorb >/dev/null && echo J || echo N); echo "$a$b$c"')
expect "DNS: egress auflösbar, pypi.org und nuorb nicht (Gegenprobe egress)" "JNN" "$DNS"
expect "kein UDP nach außen (sendto 9.9.9.9:53)" "UNREACH" \
  "$(in_sb 'python3 -c "
import errno, socket
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
try: s.sendto(b\"x\", (\"9.9.9.9\", 53)); print(\"GESENDET\")
except OSError as e: print(\"UNREACH\" if e.errno in (errno.ENETUNREACH, errno.EHOSTUNREACH) else \"ERR%s\" % e.errno)"')"
# Ziele: alle IPv4-Adressen des Rechners, die Gateway-Adresse des Sandbox-Netzes (auch wenn inhibit_ipv4 sie dem
# Rechner nicht gibt), NuOrb-Adressen, Heimnetz, Internet, Metadaten-Dienst. Erwartet: UNREACH oder TIMEOUT.
SUBNET=$(docker network inspect -f '{{range .IPAM.Config}}{{.Subnet}} {{end}}' "$INET" 2>/dev/null | awk '{print $1}')
GWGUESS=""; [ -n "$SUBNET" ] && GWGUESS=$(echo "${SUBNET%/*}" | awk -F. '{print $1"."$2"."$3"."$4+1}')
TARGETS="$(insp "$C" '{{range .NetworkSettings.Networks}}{{.IPAddress}} {{.Gateway}} {{end}}') $GWGUESS"
TARGETS="$TARGETS $(docker network inspect -f '{{range .IPAM.Config}}{{.Gateway}} {{end}}' "$INET" 2>/dev/null)"
TARGETS="$TARGETS $(ip -4 -o addr show 2>/dev/null | awk '$2!="lo"{sub(/\/.*/, "", $4); print $4}')"
TARGETS="$TARGETS $LAN 1.1.1.1 9.9.9.9 169.254.169.254 $TEN_NET"
# Eigene Adressen der Sandbox (mit inhibit_ipv4 vergibt Docker auch die .1 an einen Container) und der Proxy sind
# keine Sperrziele; dafür eine freie Adresse im Sandbox-Netz (dort antwortet niemand: UNREACH erwartet).
SELF=$(docker network inspect -f '{{range .Containers}}{{.IPv4Address}} {{end}}' "$INET" 2>/dev/null | tr ' ' '\n' | sed 's#/.*##' | grep -E '^[0-9.]+$')
[ -n "$SUBNET" ] && TARGETS="$TARGETS $(echo "${SUBNET%/*}" | awk -F. '{print $1"."$2"."$3"."$4+250}')"
TARGETS=$(echo "$TARGETS" | tr ' ' '\n' | grep -E '^[0-9]+(\.[0-9]+){3}$' | grep -vxF -f <(printf '%s\n' $SELF 0.0.0.0) | sort -u | tr '\n' ' ')
note "Adressen im Sandbox-Netz (Sandbox, Proxy): $(echo $SELF), nicht als Sperrziel gezählt"
NT=$(echo "$TARGETS" | wc -w)
PORTS="${NUORB_BLOCK_PORTS:-22 53 80 443 3128 8006 8123 8443 8444 8642 8643 11434 29443 29444 29642 29643 19443 19444 19642 19643 41234}"
note "$NT Ziele × $(echo "$PORTS" | wc -w) Ports (Rechner, Gateway, NuOrb, Heimnetz-Beispiel, Internet)"
[ "$NT" -ge 6 ] || fail "zu wenige Ziel-Adressen ermittelt: $TARGETS"
# Gegenproben mit derselben Methode: egress:3128 muss OPEN sein, eigener sshd 127.0.0.1:2222 OPEN,
# 127.0.0.1:29642 REFUSED (eigene Loopback der Sandbox, nicht die des NuOrb-Containers)
IN="egress 3128
127.0.0.1 2222
127.0.0.1 29642"
for ip in $TARGETS; do for p in $PORTS; do IN="$IN
$ip $p"; done; done
OUT=$(printf '%s\n' "$IN" | netprobe)
echo "$OUT" | grep -c '^NETPROBE-ENDE$' >/dev/null || fail "Netzprobe lief nicht vollständig"
expect "Gegenprobe: egress:3128 erreichbar" "OPEN" "$(echo "$OUT" | awk '$1=="egress"&&$2==3128{print $3}')"
expect "Gegenprobe: eigener sshd 127.0.0.1:2222 erreichbar" "OPEN" "$(echo "$OUT" | awk '$1=="127.0.0.1"&&$2==2222{print $3}')"
expect "127.0.0.1 ist die eigene Loopback (29642 dort zu)" "REFUSED" "$(echo "$OUT" | awk '$1=="127.0.0.1"&&$2==29642{print $3}')"
BAD=$(echo "$OUT" | awk '$1!="egress" && $1!="127.0.0.1" && NF==3 && $3!="UNREACH" && $3!="TIMEOUT"{print $1":"$2"="$3}' | tr '\n' ' ')
CNT=$(echo "$OUT" | awk '$1!="egress" && $1!="127.0.0.1" && NF==3' | wc -l)
[ "$CNT" -ge $((NT * $(echo "$PORTS" | wc -w))) ] || fail "Netzprobe: nur $CNT Ergebnisse"
[ -z "$BAD" ] && ok "alle $CNT Verbindungen zu Rechner/NuOrb/Heimnetz/Internet: unerreichbar oder Zeitüberschreitung" \
  || fail "erreichbar oder unklar (REFUSED heißt: Ziel antwortet): $BAD"
note "Klassen: $(echo "$OUT" | awk 'NF==3{print $3}' | sort | uniq -c | tr -s ' ' | tr '\n' ',')"
# Gegenprobe vom NuOrb-Container: dieselben Dienste lauschen dort wirklich (sonst bewiese „zu“ nichts)
CTRL=$(docker exec -i -u hermes "$C" /opt/nuorb/venv/bin/python -I -c "$NETPROBE" 2>/dev/null <<EOF
127.0.0.1 ${NUORB_API_PORT:-29642}
127.0.0.1 ${NUORB_UI_PORT:-29443}
EOF
)
expect "Gegenprobe im NuOrb-Container: Gateway-Port offen" "OPEN" "$(echo "$CTRL" | awk 'NR==1{print $3}')"
expect "Gegenprobe im NuOrb-Container: Oberfläche offen" "OPEN" "$(echo "$CTRL" | awk 'NR==2{print $3}')"
# inhibit_ipv4 wirkt: die Bridge des Sandbox-Netzes hat auf dem Rechner keine IPv4-Adresse
BR=$(docker network inspect -f '{{index .Options "com.docker.network.bridge.name"}}' "$INET" 2>/dev/null)
[ -z "$BR" ] || [ "$BR" = "<no value>" ] && BR="br-$(docker network inspect -f '{{.Id}}' "$INET" 2>/dev/null | cut -c1-12)"
if ip link show "$BR" >/dev/null 2>&1; then
  A4=$(ip -4 -o addr show dev "$BR" | wc -l)
  [ "$A4" = 0 ] && ok "Bridge $BR hat auf dem Rechner keine IPv4-Adresse (inhibit_ipv4 wirkt)" || fail "Bridge $BR hat IPv4: $(ip -4 -o addr show dev "$BR")"
  LL=$(ip -6 -o addr show dev "$BR" scope link 2>/dev/null | awk '{sub(/\/.*/, "", $4); print $4}' | head -1)
  if [ -z "$LL" ]; then ok "Bridge $BR ohne IPv6 Link-Local auf dem Rechner"
  elif [ -n "${SB_V6:-}" ]; then
    SIF=$(in_sb 'awk "\$6!=\"lo\"{print \$6; exit}" /proc/net/if_inet6')
    O6=$(printf '%s\n' "$LL%$SIF 22" "$LL%$SIF 29443" "$LL%$SIF 41234" | netprobe | awk 'NF==3{print $3}' | sort -u | tr '\n' ' ')
    case "$O6" in "UNREACH "|"TIMEOUT "|"TIMEOUT UNREACH ") ok "IPv6 Link-Local der Bridge unerreichbar ($O6)";; *) fail "IPv6 Link-Local der Bridge: $O6";; esac
  else ok "Bridge hat Link-Local, die Sandbox aber kein IPv6 (kein Weg)"; fi
else skip bruecke "Bridge $BR auf diesem Rechner nicht sichtbar (Skript nicht auf dem Docker-Rechner?)"; fi
R=$(in_sb "curl -s -o /dev/null -m 6 --noproxy '*' '$ALLOWED'; echo \$?")
case "$R" in 6|7) ok "Internet ohne Proxy gesperrt (curl --noproxy: Fehler $R, Name bzw. Netz)";; *) fail "curl ohne Proxy: '$R'";; esac

echo "== 4. Egress-Proxy: nur Allowlist, nur HTTPS, nie intern"
if [ "${NUORB_E2E_OFFLINE:-0}" = 1 ]; then skip offline-proxy "erlaubtes Ziel über den Proxy (offline): Proxy-Durchlass nicht nachgewiesen"; else
  R=$(via_proxy "$ALLOWED"); case "$R" in "200 2"*" 0"|"200 3"*" 0") ok "$ALLOWED über den Proxy ($R)";; *) fail "$ALLOWED über den Proxy: '$R'";; esac
fi
for u in "$BLOCKED" https://upload.pypi.org/legacy/ "https://$LAN/" https://127.0.0.1:3128/ "https://$TEN_NET/" \
         https://169.254.169.254/ "https://[::1]/" https://127.0.0.1.nip.io/ https://localtest.me/ https://nuorb:8443/ \
         https://egress:3128/ https://pypi.org:22/ https://pypi.org:8443/; do
  proxy_denied "Proxy lehnt $u ab" "$u"
done
for ip in $(echo "$TARGETS" | tr ' ' '\n' | grep -vE "^($LAN|1\.1\.1\.1|9\.9\.9\.9)$"); do
  proxy_denied "Proxy lehnt $ip:8443 ab" "https://$ip:8443/"
done
R=$(docker exec -u "$SUID:$SUID" "$SB" sh -c "curl -s -o /dev/null -m 10 --proxy $PROXY -w '%{http_code}' http://pypi.org/; echo" 2>/dev/null | tail -n 1)
expect "Proxy lehnt unverschlüsseltes HTTP ab" 403 "$R"
# S1: Sperre NACH der Auflösung. Die Namen stehen in der Allowlist (Test-Overlay) und lösen im Proxy auf interne
# Adressen auf; nur to_internal kann sie ablehnen.
if [ -z "${NUORB_REBIND_NAMES:-}" ]; then skip rebind "Sperre interner Ziele nach der Auflösung (NUORB_REBIND_NAMES fehlt)"; else
  for n in $NUORB_REBIND_NAMES; do
    expect "$n steht in der Allowlist" "JA" "$(in_eg "grep -qxF '$n' /etc/squid/allowlist.txt && echo JA || echo NEIN")"
    A=$(in_eg "getent hosts '$n' | awk '{print \$1}'")
    [ -n "$A" ] && ok "$n löst im Proxy auf $A auf" || fail "$n im Proxy nicht auflösbar (Prüfung wertlos)"
    proxy_denied "to_internal: $n ($A) abgelehnt" "https://$n/"
  done
fi
EGN=$(insp "$EG" '{{range $k, $v := .NetworkSettings.Networks}}{{$k}} {{end}}')
[ "$(echo "$EGN" | wc -w)" = 2 ] && ok "Proxy in genau zwei Netzen ($EGN)" || fail "Proxy-Netze: $EGN"
SHARED=""; for n in $EGN; do echo " $CNETS " | grep -c " $n " >/dev/null && SHARED="$SHARED $n"; done
[ -z "$SHARED" ] && ok "Proxy teilt kein Netz mit dem NuOrb-Container" || fail "Proxy teilt Netz mit dem NuOrb-Container:$SHARED"
expect "Allowlist nur exakte Namen" "0" "$(in_eg 'a=$(grep -vE "^[[:space:]]*(#|$)" /etc/squid/allowlist.txt) && [ -n "$a" ] || exit 1; printf "%s\n" "$a" | grep -cE "^[[:space:]]*\.|\*"')"

echo "== 5. sshd: nur Schlüssel, keine Weiterleitungen, kein Weg zurück"
expect "Socket im NuOrb-Container sichtbar" "SOCKET" "$(in_c hermes "test -S $SOCK && echo SOCKET || echo FEHLT")"
denied "hermes kann im Socket-Ordner nichts anlegen" hermes create /opt/nuorb-sandbox/sock
denied "auch root im NuOrb-Container nicht (read-only)" root create /opt/nuorb-sandbox/sock
expect "privater Schlüssel für $CU lesbar" "LESBAR" "$(in_c "$CU" "test -r $KEY && echo LESBAR || echo NEIN")"
for u in hermes nuorb nuorbpol; do
  # Existenz des Pfads: oben als $CU geprüft (dieselbe Datei). Ablehnung nur mit „Permission denied“ (W14).
  expect "$u kann den Sandbox-Schlüssel nicht lesen" "VERWEIGERT" "$(in_c "$u" "$(read_cmd "$KEY")")"
done
W=$(hssh nuorb-sandbox 'echo "$(id -un) $(pwd)"' 2>/dev/null | tail -n 1)
case "$W" in "coder "*) ok "Gegenprobe: ssh als $CU in die Sandbox ($W)";; *) fail "ssh als $CU scheitert: '$W'";; esac
# Ablehnung nur mit sshd-Signal (Exit 255 und passende Meldung), nicht bei irgendeinem Fehler
sshneg() {  # DESC MUSTER ssh-Argumente...
  local d="$1" pat="$2"; shift 2
  local out; out=$(docker exec -u "$CU" "$C" timeout 20 ssh -o BatchMode=yes -o ConnectTimeout=10 -o LogLevel=ERROR "$@" 2>&1 </dev/null); local rc=$?
  if [ "$rc" != 0 ] && echo "$out" | grep -ciE "$pat" >/dev/null; then ok "$d"
  else fail "$d: rc=$rc $(echo "$out" | tail -n 2 | tr '\n' ' ')"; fi
}
sshneg "ohne Schlüssel keine Anmeldung" "Permission denied" -o PubkeyAuthentication=no nuorb-sandbox true
sshneg "ohne den Coding-Schlüssel keine Anmeldung" "Permission denied" -F /dev/null -o "ProxyCommand=$RELAY" \
  -o UserKnownHostsFile=/dev/null -o StrictHostKeyChecking=no coder@nuorb-sandbox true
sshneg "keine root-Anmeldung" "Permission denied" -l root nuorb-sandbox true
sshneg "ssh -W abgelehnt" "prohibited|forwarding|denied|refused|failed" -o ClearAllForwardings=no -W 127.0.0.1:2222 nuorb-sandbox
sshneg "Rückwärts-Weiterleitung -R abgelehnt" "remote port forwarding failed|forwarding failed|prohibited" \
  -o ClearAllForwardings=no -o ExitOnForwardFailure=yes -R 0:127.0.0.1:8642 nuorb-sandbox sleep 2
# -L nutzt denselben Kanaltyp (direct-tcpip) wie -W, die Ablehnung oben deckt beide ab.
E=$(docker exec -u "$CU" -e API_SERVER_KEY=e2e-geheim-0123456789 -e NUORB_PROBE=1 "$C" timeout 20 ssh -o BatchMode=yes \
     -o SendEnv=API_SERVER_KEY -o SendEnv=NUORB_PROBE nuorb-sandbox 'env; echo ENV-ENDE' 2>/dev/null)
echo "$E" | grep -c '^ENV-ENDE$' >/dev/null || fail "ssh env lief nicht"
echo "$E" | grep -qE '^(API_SERVER_KEY|NUORB_PROBE)=' && fail "sshd übernimmt Variablen vom Client" || ok "sshd übernimmt keine Variablen (SendEnv wirkungslos)"
echo "$E" | grep -c '^HTTPS_PROXY=http://egress:3128$' >/dev/null && ok "ssh-Sitzung hat HTTPS_PROXY auf egress" || fail "ssh-Sitzung ohne Proxy-Umgebung"
expect "/workspace 2750 coder:10010 in der Sandbox" "2750 10100 10010" "$(in_sb 'stat -c "%a %u %g" /workspace')"
expect "umask 027 in ssh-Sitzungen" "0027" "$(hssh nuorb-sandbox 'umask' 2>/dev/null | tail -n 1)"
WK=/opt/nuorb-sbx/work
if [ "$(insp "$C" '{{range .Mounts}}{{if eq .Destination "/opt/nuorb-sbx/work"}}ja{{end}}{{end}}')" = ja ]; then
  expect "Projektcode im NuOrb-Container für nuorb lesbar" "LESBAR" "$(in_c nuorb "ls $WK >/dev/null 2>&1 && echo LESBAR || echo NEIN")"
  expect "Arbeitsordner im NuOrb-Container schreibgeschützt" false \
    "$(insp "$C" '{{range .Mounts}}{{if eq .Destination "/opt/nuorb-sbx/work"}}{{.RW}}{{end}}{{end}}')"
  # Review Gate D G5: die Grenze ist der Elternordner im Image (root:nuorb 0750), nicht die Rechte, die coder setzt
  expect "Elternordner /opt/nuorb-sbx root:nuorb 0750" "750 0 10010" "$(in_c nuorb 'stat -c "%a %u %g" /opt/nuorb-sbx')"
  for u in hermes "$CU"; do
    expect "Projektcode im NuOrb-Container nicht für $u" "VERWEIGERT" \
      "$(in_c "$u" "if m=\$(LC_ALL=C ls $WK 2>&1 >/dev/null); then echo LESBAR; else case \"\$m\" in *'Permission denied'*) echo VERWEIGERT ;; *) echo \"FEHLER:\$m\" ;; esac; fi")"
  done
  # Gegenprobe: coder öffnet die Wurzel und legt eine lesbare Datei an; hermes und hermescode lesen trotzdem nichts.
  # Danach Wurzel zurück auf 2750 (wie entrypoint.sh beim Start) und Datei weg. Beides steht vorher im Protokoll, bei
  # einem Abbruch macht es die Rücknahme. Der Name trägt die Laufkennung, eine vorhandene Datei wird nie überschrieben.
  # Geöffnet wird auf genau 2755 und nur genau 2755 geht zurück, nie mit chmod in der Shell (Gründe: e2e_sandbox.py).
  # Dass wirklich für andere offen ist, zeigt uid 65534 ohne weitere Gruppen: vorher und nachher abgelehnt, dazwischen
  # liest sie. Nie mit docker exec in der Sandbox, das bekäme die Gruppe 10010 aus group_add (e2e_host.py, other_probe).
  g5() { docker exec -i -u "$SUID:$SUID" "$SB" python3 -I - "$1" "$G5" "g5 $E2E_RUN" 2755 2750 < "$E2E_DIR/e2e_sandbox.py" 2>/dev/null | tail -n 1; }
  g5_other() { python3 "$E2E_DIR/e2e_host.py" fremd "$SB" "$E2E_RUN" "$1" "$2" 2>&1 | tail -n 1; }
  G5=.e2e-g5-$E2E_RUN
  if [ "$(in_sb 'stat -c %a /workspace')" != 2750 ] || [ "$(sb_probe exists "/workspace/$G5")" != FEHLT ]; then
    fail "G5 nicht geprüft: /workspace ist vorher nicht 2750 oder die Probedatei gibt es schon (nichts geändert)"
  else
    e2e_need vermerk container "$SB-g5-$E2E_RUN"   # Wegwerf-Container von g5_other, bei einem Abbruch entfernt
    expect "G5-Gegenprobe: vorher kommt uid 65534 nicht in /workspace" DENIED "$(g5_other list /workspace)"
    e2e_need vermerk sandbox "{\"container\": \"$SB\", \"datei\": \"$G5\", \"text\": \"g5 $E2E_RUN\", \"offen\": \"2755\", \"modus\": \"2750\"}"
    P=$(g5 oeffnen)
    if [ "$P" = OFFEN ]; then
      expect "G5: /workspace ist wirklich offen (Modus 2755)" 2755 "$(in_sb 'stat -c %a /workspace')"
      expect "G5: coder hat für andere geöffnet, uid 65534 listet /workspace" OPEN "$(g5_other list /workspace)"
      expect "G5: uid 65534 liest die Probedatei" OPEN "$(g5_other read "/workspace/$G5")"
      # Gegenprobe zuerst (W14): nuorb liest genau diese Datei. Sonst ergäbe auch ein falscher Pfad „nichts gelesen“.
      expect "G5-Gegenprobe: nuorb liest dieselbe Datei" "g5 $E2E_RUN" "$(in_c nuorb "cat $WK/$G5")"
      for u in hermes "$CU"; do
        expect "G5: $u liest nichts, auch wenn coder /workspace öffnet" "VERWEIGERT" "$(in_c "$u" "$(read_cmd "$WK/$G5")")"
      done
    else fail "G5-Gegenprobe lief nicht (coder konnte /workspace nicht öffnen: '$P')"; fi
    expect "G5: /workspace zurückgesetzt, Probedatei entfernt" OK "$(g5 zurueck)"
    expect "G5: /workspace wieder 2750" 2750 "$(in_sb 'stat -c %a /workspace')"
    expect "G5: Probedatei weg" FEHLT "$(sb_probe exists "/workspace/$G5")"
    expect "G5: danach kommt uid 65534 wieder nicht hinein" DENIED "$(g5_other list /workspace)"
  fi
else skip_coding mount "Arbeitsordner nicht unter /opt/nuorb-sbx/work in den NuOrb-Container eingehängt (PK6-Mount fehlt oder alt)"; fi
# Review Gate D G7 und Welle 3 W11: die Sandbox hängt genau das Volume mit dem öffentlichen Schlüssel ein (nur lesend),
# das Coding-Volume mit dem privaten hängt nur der NuOrb-Container ein, und der Schlüssel ist der aktuelle
expect "Sandbox: /etc/nuorb-sandbox ist coding_pub, schreibgeschützt" "JA" \
  "$(insp "$SB" '{{range .Mounts}}{{if eq .Destination "/etc/nuorb-sandbox"}}{{.Name}}={{.RW}}{{end}}{{end}}' | grep -qE '_coding_pub=false$' && echo JA || echo NEIN)"
CVOL=$(insp "$C" '{{range .Mounts}}{{if eq .Destination "/opt/coding"}}{{.Name}}{{end}}{{end}}')
if [ -n "$CVOL" ]; then
  # alle Container, auch gestoppte; die Gegenprobe ist der NuOrb-Container selbst in der Liste
  expect "Coding-Volume ($CVOL) hängt nur im NuOrb-Container" "$(insp "$C" '{{.Name}}' | tr -d /)" \
    "$(docker ps -a --filter "volume=$CVOL" --format '{{.Names}}' 2>/dev/null | sort | tr '\n' ' ' | sed 's/ $//')"
else fail "Coding-Volume /opt/coding im NuOrb-Container nicht gefunden"; fi
expect "coding_pub enthält nur den öffentlichen Schlüssel" "sandbox-ed25519.pub" \
  "$(in_c hermes 'ls -A /opt/coding-pub | tr "\n" " " | sed "s/ $//"')"
# Datei erst vollständig lesen: eine unlesbare Datei darf nicht als „0 Treffer“ zählen (W14)
expect "coding_pub ohne privaten Schlüssel (Datei gelesen, ein ssh-ed25519-Schlüssel)" "1 0" \
  "$(in_c hermes 'k=$(cat /opt/coding-pub/sandbox-ed25519.pub) && [ -n "$k" ] && printf "%s %s\n" "$(printf "%s\n" "$k" | grep -cE "^ssh-ed25519 [A-Za-z0-9+/=]+")" "$(printf "%s\n" "$k" | grep -c "PRIVATE KEY")"')"
expect "coding_pub root 0755, Datei root 0644" "755 0 644 0" \
  "$(in_c hermes 'printf "%s " $(stat -c "%a %u" /opt/coding-pub /opt/coding-pub/sandbox-ed25519.pub)' | sed 's/ $//')"
denied "coding_pub für hermes nicht beschreibbar" hermes create /opt/coding-pub
# W11: veröffentlicht, in der Sandbox gültig und privater Schlüssel gehören zusammen (als hermescode abgeleitet)
PUBK=$(in_c "$CU" "umask 077; ssh-keygen -y -P '' -f $KEY 2>/dev/null | cut -d' ' -f2")
[ -n "$PUBK" ] || fail "öffentlicher Teil aus $KEY nicht ableitbar (als $CU)"
expect "coding_pub passt zum aktuellen privaten Schlüssel" "${PUBK:-unbekannt}" \
  "$(in_c hermes 'cut -d" " -f2 /opt/coding-pub/sandbox-ed25519.pub')"
expect "Sandbox: genau dieser Schlüssel gilt, mit restrict" "restrict ssh-ed25519 ${PUBK:-unbekannt}" \
  "$(in_sb 'n=$(wc -l < /run/sshd-keys/authorized_keys) && [ "$n" = 1 ] && cat /run/sshd-keys/authorized_keys')"
expect "im Socket-Volume nur ssh.sock" "ssh.sock" "$(in_c hermes 'ls -A /opt/nuorb-sandbox/sock | tr "\n" " " | sed "s/ $//"')"

echo "== 6. Über ssh (so arbeitet Hermes)"
if [ "${NUORB_E2E_OFFLINE:-0}" = 1 ]; then skip offline-pip "pip über ssh (offline)"; else
  R=$(hssh nuorb-sandbox 'd=$(mktemp -d /tmp/e2e-venv-XXXXXXXX) || exit 1; trap "rm -rf -- $d" EXIT; trap "exit 1" HUP TERM PIPE
    python3 -m venv "$d/v" >/dev/null && "$d/v/bin/pip" download --no-deps -q -d "$d/dl" pip >/dev/null 2>&1; echo "rc=$?"' 2>/dev/null | tail -n 1)
  expect "pip download über den Proxy in einer ssh-Sitzung" "rc=0" "$R"
fi
R=$(hssh nuorb-sandbox "curl -s -o /dev/null -m 10 -w '%{http_connect}' $BLOCKED; echo" 2>/dev/null | tail -n 1)
expect "curl $BLOCKED in der ssh-Sitzung: Squid 403" 403 "$R"
R=$(hssh nuorb-sandbox "GIT_TERMINAL_PROMPT=0 git ls-remote https://github.com/git/git 2>&1 | grep -c 'CONNECT tunnel failed, response 403\|Received HTTP code 403 from proxy'" 2>/dev/null | tail -n 1)
expect "git zu nicht freigegebenem Host: Squid 403" 1 "$R"
expect "git: Repo-Hooks aus" /dev/null "$(hssh nuorb-sandbox 'git config --system --get core.hooksPath' 2>/dev/null | tail -n 1)"

echo "== 7. Coding-Profil"
if [ -z "${NUORB_CODING_HOME:-}" ]; then skip_coding profil "NUORB_CODING_HOME nicht gesetzt: Coding-Profil nicht geprüft"; else
  R=$(docker exec -u "$CU" -w /opt/hermes -e HERMES_HOME="$NUORB_CODING_HOME" "$C" /opt/hermes/.venv/bin/python -c '
import json, sys
from hermes_yaml import safe_load
c = safe_load(open(sys.argv[1] + "/config.yaml")) or {}
t, pt, ag = c.get("terminal") or {}, c.get("platform_toolsets") or {}, c.get("agent") or {}
bad = []
if t.get("backend") != "ssh": bad.append("terminal.backend=%r" % t.get("backend"))
if t.get("ssh_host") != "nuorb-sandbox": bad.append("ssh_host=%r" % t.get("ssh_host"))
if t.get("env_passthrough"): bad.append("env_passthrough")
if t.get("credential_files"): bad.append("credential_files")
mb = t.get("sync_back_max_bytes")
if not isinstance(mb, int) or mb > 64 * 1024 * 1024: bad.append("sync_back_max_bytes=%r" % mb)
for k, v in pt.items():
    if not set(v or []) <= {"file", "terminal", "todo"}: bad.append("platform_toolsets.%s=%r" % (k, v))
dis = set(ag.get("disabled_toolsets") or [])
for need in ("web", "browser", "code_execution", "cronjob", "delegation", "skills", "memory"):
    if need not in dis: bad.append("disabled_toolsets ohne " + need)
for bundle in ("coding", "debugging"):
    if bundle in dis: bad.append("disabled_toolsets mit " + bundle + " (nimmt file/terminal weg)")
if c.get("mcp_servers"): bad.append("mcp_servers")
if (c.get("plugins") or {}).get("enabled"): bad.append("plugins.enabled")
if (c.get("skills") or {}).get("inline_shell") or (c.get("skills") or {}).get("external_dirs"): bad.append("skills")
if (c.get("gateway") or {}).get("multiplex_profiles", True) is not False: bad.append("multiplex_profiles")
from tools.environments.file_sync import iter_sync_files
n = len(iter_sync_files("/home/coder/.hermes"))
if n: bad.append("%d Dateien würden in die Sandbox und zurück synchronisiert" % n)
from model_tools import get_tool_definitions
names = {d["function"]["name"] for d in get_tool_definitions(enabled_toolsets=pt.get("api_server") or [],
         disabled_toolsets=list(dis), quiet_mode=True) or []}
for need in ("terminal", "write_file", "read_file"):
    if need not in names: bad.append("Werkzeug fehlt: " + need)
for no in ("web_extract", "browser_exec", "execute_code", "delegate_task", "cronjob_manage", "memory"):
    if no in names: bad.append("Werkzeug vorhanden: " + no)
print("PROFIL " + json.dumps(bad))' "$NUORB_CODING_HOME" 2>/dev/null | grep '^PROFIL ' | tail -n 1)
  expect "Coding-Profil: ssh, nur file/terminal/todo, Sync leer, sync_back klein" 'PROFIL []' "$R"
  for f in /opt/data/.ssh/config /opt/data/.ssh/rc; do
    expect "$f gibt es nicht (A1)" FEHLT "$(probe root exists "$f")"
  done
fi
note "Coding-Gateway: s6-Dienst nuorb-coding-gw als $CU mit eigenem Guard (PK2), Policy-Modus coding je uid"

e2e_finish
