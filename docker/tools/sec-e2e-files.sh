#!/usr/bin/env bash
# NuOrb v0.7.8 · Laufzeitprüfung Dateirechte (H2, H3-Ablage, M5, Secrets). NUR gegen einen Testcontainer.
#
# Voraussetzung: Testcontainer läuft (eigene Volumes, nie die echten nuorb_*), z. B.
#   docker compose -p nuorb-test -f compose.yaml -f compose.test.yaml --env-file .env.test up -d --build
# Aufruf:  bash docker/tools/sec-e2e-files.sh [container]          (Standard: nuorb-test)
# Danach:  docker compose -p nuorb-test down                       (ohne -v)
#
# Ablauf: 1. Ausgangslage festhalten  2. als hermes Fallen stellen (alter NuOrb-Ordner umbenannt und durch Symlinks
# ersetzt, Symlinks auf Geheimnisse und Systemdateien an allen Stellen, die root/nuorb früher per Namen anfassten)
# 3. Container neu starten  4. prüfen: keine Datei außerhalb der vorgesehenen Bereiche hat Besitzer oder Inhalt
# gewechselt, die Ordner von hermes (logs/stt, cache/weather, voices, stt) hat nuorb-init selbst repariert, hermes kann
# NuOrb-Geheimnisse und Policy weder lesen noch schreiben, Fähigkeiten aller Prozesse. 7. alle Fallen weg
# 8. weiterer Neustart auf denselben Volumes: gesund, nuorb-stt-log läuft stabil, logs/stt hermes 0755.
# Umgebung: NUORB_E2E_REQUIRE_CODING=1  Overlay Pflicht (Gate-Lauf): ohne aktives Sandbox-Overlay sind 5c und 5d FEHLER.
# Ohne den Schalter endet ein Lauf ohne Overlay mit UNVOLLSTÄNDIG (Exit 96), nie mit ALLES OK.
# Sperren prüft sec-e2e-lib.sh (denied …): nur eine echte Ablehnung durch den Kern zählt, nie ein fehlender Pfad oder
# ein gescheitertes docker exec (Review Welle 3 W14).
# Alles, was der Test ersetzt oder ändert (MEMORY.md, logs/stt, config.yaml …), sichert e2e_guard.py vorher. Zurück geht
# es am Ende, bei jedem Abbruch (EXIT, INT, TERM, HUP) und nach kill -9 beim nächsten Lauf. Fremde Änderungen werden nie
# überschrieben (X9). Nicht zurückgesetzt werden Protokolle, die das Produkt fortschreibt (usage.jsonl, Audit, Policy).
# Exit-Codes: siehe sec-e2e-lib.sh.
set -uo pipefail
FAILS=0
ok() { printf '  ok    %s\n' "$1"; }
bad() { printf '  FEHLER %s\n' "$1"; FAILS=$((FAILS + 1)); }
dx() { docker exec -u "${U:-root}" "$C" sh -c "$1"; }
as_hermes() { U=hermes dx "$1"; }
as_nuorb() { U=nuorb dx "$1"; }
check() { if eval "$2" >/dev/null 2>&1; then ok "$1"; else bad "$1"; fi; }
fail() { bad "$1"; }   # Name in sec-e2e-lib.sh
# shellcheck source=sec-e2e-lib.sh
. "$(dirname "${BASH_SOURCE[0]}")/sec-e2e-lib.sh"
# Longruns aus rootfs/etc/s6-overlay/s6-rc.d, die es im Container geben MUSS (Test: test_e2e_tools.py)
MIN_SVCS="nuorb-admin nuorb-admin-log nuorb-coding-gw nuorb-hfs nuorb-llmproxy nuorb-policyd nuorb-stt nuorb-stt-log nuorb-ui nuorb-ui-log"

e2e_begin "${1:-nuorb-test}" sec-e2e-files.sh   # prüft Name und Volumes, setzt C, Sperre und trap
S=/opt/nuorb-state
N=$S/nuorb

echo "== 0. Aufbau"
check "Zustands-Volume eingehängt" "dx 'grep -q \" $S \" /proc/self/mountinfo'"
check ".layout vorhanden" "dx 'test -s $S/.layout'"
check "$S gehört root 0755" "dx 'test \"\$(stat -c %U:%a $S)\" = root:755'"
check "$N nuorb 710" "dx 'test \"\$(stat -c %U:%G:%a $N)\" = nuorb:hermes:710'"
check "config nuorb:hermes 2750" "dx 'test \"\$(stat -c %U:%G:%a $N/config)\" = nuorb:hermes:2750'"
check "admin 700" "dx 'test \"\$(stat -c %U:%a $N/admin)\" = nuorb:700'"
check "Policy-Ordner nicht für hermes schreibbar" "dx 'test \"\$(stat -c %U:%a $S/policy)\" = nuorb:755'"
check "Policy-Zustand nuorbpol 2750" "dx 'test \"\$(stat -c %U:%G:%a $S/policy/state)\" = nuorbpol:nuorb:2750'"
expect "nuorb nicht in Gruppe hermes" NICHT "$(dx 'g=$(id -nG nuorb) && case " $g " in *" hermes "*) echo DRIN ;; *) echo NICHT ;; esac' 2>/dev/null)"
check "nuorbpol nur eigene Gruppe" "dx 'test \"\$(id -nG nuorbpol)\" = nuorbpol'"
# Erst zählen, dann vergleichen: ein leerer Ordner oder ein gescheitertes ls wäre sonst ein falsches OK (X9)
for f in mcp.token ui.json tools.json; do
  expect "Lesedatei für hermes $f nuorb:hermes 0640" nuorb:hermes:640 "$(dx "stat -c %U:%G:%a $N/config/$f" 2>/dev/null)"
done
expect "übrige config-Dateien 0600 (mindestens internal.token)" "OK" \
  "$(dx "cd $N/config && [ -f internal.token ] || { echo KEINE; exit; }; for f in * .[!.]*; do case \$f in mcp.token|ui.json|tools.json|weather.json|weather.env) ;; \
    *) [ ! -f \"\$f\" ] || [ \"\$(stat -c %U:%a \"\$f\")\" = nuorb:600 ] || { echo \"\$f\"; exit; } ;; esac; done; echo OK" 2>/dev/null | tail -n 1)"

echo "== 1. Ausgangslage"
BASE=$(dx "find $N $S/policy /etc /opt/nuorb/control -xdev \\( -type f -o -type l \\) -printf '%p %U %G %m\n' 2>/dev/null | sort; \
  find $N/admin/auth.json $N/config/internal.token $N/config/devices.json $N/certs -type f -exec sha256sum {} + 2>/dev/null | sort; sha256sum /etc/passwd /etc/shadow /etc/group")

echo "== 2. Fallen (Symlinks mit Besitzer hermes, wie hermes sie stellen könnte)"
# Jedes Original bleibt unter einem versteckten Namen mit Laufkennung im selben Ordner, getauscht wird atomar. Das dritte
# Argument nennt, was das Produkt beim Neustart dort anlegen darf. Das Protokoll der Spracherkennung wird offen
# beschrieben, darum steht s6-log, während sein Ordner getauscht wird (der Neustart in 3 startet es wieder).
e2e_trap_link nuorb /opt/data/nuorb /opt/nuorb-state/nuorb                      # alter Ort zeigt auf den neuen Bereich
e2e_trap_link env-tmp /opt/data/.env.tmp-nuorb "$N/admin/auth.json"             # alte feste Zwischendatei von first_run
e2e_trap_link cfg-mig /opt/data/.config.yaml.migrate /etc/passwd
e2e_trap_link piper /opt/data/cache/piper-voices "$N/certs" '{"link:/opt/models/voices": "weg"}'
e2e_trap_link models "$S/hermes/models-status.json" "$N/config/devices.json" '{"datei": "behalten"}'
e2e_need vermerk dienst nuorb-stt-log
dx '/command/s6-svc -wD -T 10000 -d /run/service/nuorb-stt-log' >/dev/null 2>&1 \
  || { bad "nuorb-stt-log lässt sich nicht anhalten. Abbruch, bevor sein Ordner getauscht wird"; exit 97; }
e2e_trap_link stt-off "$S/hermes/logs/.nuorb-off-stt" - "{\"link:$N/admin\": \"weg\"}"   # dorthin legt nuorb-init die Falle
e2e_trap_link stt-log "$S/hermes/logs/stt" "$N/admin" '{"s6-log": "log"}'
e2e_trap_link voice /opt/models/voices/falle.onnx.json /etc/shadow
e2e_trap_link memory /opt/data/memories/MEMORY.md "$N/config/internal.token"
echo "   hermes versucht direkte Zugriffe:"
denied_in "hermes liest auth.json" hermes "$N/admin/auth.json" nuorb
denied "hermes liest internal.token" hermes read "$N/config/internal.token"
# devices.json entsteht erst beim Koppeln. Fehlt sie, steht eine Datei vom selben Schreiber des Produkts dafür (die
# Grenze ist hier der Modus der Datei, nicht der Ordner). Die echte Datei legt der Test nie an.
case "$(probe root exists "$N/config/devices.json")" in
  DA) denied "hermes liest devices.json" hermes read "$N/config/devices.json" ;;
  FEHLT)
    e2e_need vermerk probe "$N/config/e2e-geraete-$E2E_RUN.json"
    docker exec -u nuorb "$C" "$E2E_PY" -I -c '
import sys
sys.path.insert(0, "/opt/nuorb/app")
import nuorb_common as jc
jc._write_json(jc.CONF / sys.argv[1], {})' "e2e-geraete-$E2E_RUN.json" >/dev/null 2>&1
    denied "hermes liest devices.json (fehlt, Ersatzdatei vom selben Schreiber)" hermes read "$N/config/e2e-geraete-$E2E_RUN.json"
    dx "rm -f '$N/config/e2e-geraete-$E2E_RUN.json'" >/dev/null 2>&1 ;;
  *) bad "devices.json: Prüfung lief nicht" ;;
esac
denied_in "hermes liest CA-Schlüssel" hermes "$N/certs/nuorb-ca.key" nuorb
denied "hermes listet admin/" hermes list "$N/admin"
denied "hermes benennt NuOrb-Bereich um" hermes rename "$N"
denied "hermes legt im Volume an" hermes create "$S"
denied "hermes schreibt rules.json" hermes write "$S/policy/rules.json"
denied "hermes ersetzt rules.json (legt im Policy-Ordner nichts an)" hermes create "$S/policy"
denied "hermes schreibt mode.json" hermes write "$S/policy/mode.json"
denied "hermes schreibt Policy-Zustand" hermes create "$S/policy/state"
denied_in "hermes liest Policy-Protokoll" hermes "$S/policy/state/log.jsonl" nuorbpol
denied "hermes liest Policy-Marken" hermes list "$S/policy/state"
denied "hermes schreibt control/request" hermes create /opt/nuorb/control/request
refused_cmd "hermes nutzt Hermes-Dateidienst" hermes "nicht erlaubt|Permission denied" \
  "$E2E_PY -I -c 'import sys; sys.path.insert(0,\"/opt/nuorb/app\"); import nuorb_hfs as h; h.Client().call(\"stat\", path=\"/opt/data\")'"
for svc in nuorb-admin nuorb-policyd nuorb-llmproxy; do
  e2e_need vermerk dienst "$svc"   # ginge der Befehl durch, startet die Rücknahme den Dienst wieder
  refused_cmd "hermes steuert $svc (s6-svc)" hermes "Permission denied|Operation not permitted" "/command/s6-svc -d /run/service/$svc"
done
# Review G1: kein NuOrb-Dienst darf über die Gruppe hermes steuerbar sein (auch nuorb-llmproxy, künftige Dienste).
# W14: Liste erst einlesen und gegen die Mindestliste halten, sonst prüfte eine leere Liste nichts.
SVCS=$(docker exec "$C" sh -c 'cd /run/s6-rc/servicedirs && ls -d nuorb-*' 2>/dev/null) || SVCS=""
for svc in $MIN_SVCS; do
  printf '%s\n' "$SVCS" | grep -x -- "$svc" >/dev/null || bad "Dienst $svc fehlt in /run/s6-rc/servicedirs (Liste unvollständig oder nicht lesbar)"
done
for svc in $(printf '%s\n' $MIN_SVCS $SVCS | sort -u); do
  sup=/run/s6-rc/servicedirs/$svc/supervise
  denied "hermes schreibt supervise/control von $svc" hermes write "$sup/control"
  expect "supervise von $svc root:nuorb 750, control 660" "root:nuorb:750 root:nuorb:660" \
    "$(dx "stat -c %U:%G:%a $sup $sup/control" 2>/dev/null | tr '\n' ' ' | sed 's/ $//')"
done
opened "Gegenprobe: nuorb darf supervise/control von nuorb-llmproxy öffnen" nuorb write \
  /run/s6-rc/servicedirs/nuorb-llmproxy/supervise/control
# W10: Rechte wirken nur auf neues Öffnen. Kein Prozess von hermes darf eine Steuerung von nuorb-* offen halten.
control_fds() {   # -> "n=<gelesene Prozesse> unr=<nicht lesbar> offen=<pid:Pfad …>"; leer = lief nicht
  docker exec -u hermes "$C" "$E2E_PY" -I -c '
import os, re
n, unr, offen = 0, 0, []
for pid in filter(str.isdigit, os.listdir("/proc")):
    if int(pid) == os.getpid():
        continue
    try:
        if os.stat("/proc/" + pid).st_uid != os.getuid() and not re.search(
                r"^Uid:\s+%d\s" % os.getuid(), open("/proc/%s/status" % pid).read(), re.M):
            continue
        fds = os.listdir("/proc/%s/fd" % pid)
    except (FileNotFoundError, ProcessLookupError):
        continue
    except OSError:
        unr += 1
        continue
    n += 1
    for fd in fds:
        try:
            ziel = os.readlink("/proc/%s/fd/%s" % (pid, fd))
        except OSError:
            continue
        if re.search(r"/nuorb-[^/]*/supervise/", ziel):
            offen.append(pid + ":" + ziel)
print("n=%d unr=%d offen=%s" % (n, unr, " ".join(offen)))' 2>/dev/null | tail -n 1
}
check_control_fds() {
  local r; r=$(control_fds)
  case "$r" in
    "n=0 "* | "") bad "offene s6-Steuerungen: Prüfung lief nicht ('$r')" ;;
    *" unr=0 offen=") ok "kein Prozess von hermes hält eine s6-Steuerung von nuorb-* offen ($r)" ;;
    *) bad "Prozesse von hermes mit offener s6-Steuerung oder nicht lesbar: $r" ;;
  esac
}
check_control_fds
check "hermes erreicht den Policy-Socket" "as_hermes 'test -w /run/nuorb-policy/policy.sock'"
denied "nuorb liest .env" nuorb read /opt/data/.env
denied "nuorb liest config.yaml direkt" nuorb read /opt/data/config.yaml
opened "Gegenprobe: hermes liest die eigene config.yaml" hermes read /opt/data/config.yaml
opened "Gegenprobe: nuorb liest internal.token" nuorb read "$N/config/internal.token"

echo "== 3. Neustart"
docker restart "$C" >/dev/null
for _ in $(seq 1 60); do
  st=$(docker inspect -f '{{.State.Health.Status}}' "$C" 2>/dev/null)
  [ "$st" = healthy ] && break
  sleep 5
done
check "Container gesund nach Neustart mit Fallen" "test \"\$(docker inspect -f '{{.State.Health.Status}}' $C)\" = healthy"

echo "== 4. Nachher"
AFTER=$(dx "find $N $S/policy /etc /opt/nuorb/control -xdev \\( -type f -o -type l \\) -printf '%p %U %G %m\n' 2>/dev/null | sort; \
  find $N/admin/auth.json $N/config/internal.token $N/config/devices.json $N/certs -type f -exec sha256sum {} + 2>/dev/null | sort; sha256sum /etc/passwd /etc/shadow /etc/group")
# erwartete Änderungen: Protokolle, Sitzungen, Zeitstempel-Dateien, Sperrdateien, Server-Zertifikat bei neuen Namen
FILTER='/logs/|sessions.json|update-check.json|\.lock |result.json|/state/'
CHG=$(diff <(printf '%s\n' "$BASE" | grep -Ev "$FILTER") <(printf '%s\n' "$AFTER" | grep -Ev "$FILTER") | grep '^[<>]' || true)
if [ -z "$BASE" ] || [ -z "$AFTER" ]; then bad "Ausgangslage oder Nachher leer: Vergleich nicht möglich"
elif [ -z "$CHG" ]; then ok "kein Besitz/Inhalt außerhalb der vorgesehenen Bereiche geändert"; else bad "Änderungen:"; printf '%s\n' "$CHG" | head -40; fi
expect "keine Datei von hermes im NuOrb-Bereich, in policy, /etc, control" 0 \
  "$(dx "for d in $S $N $S/policy /etc /opt/nuorb/control; do ls \$d >/dev/null || exit 1; done; \
    { find $S -maxdepth 1 -xdev -user hermes ! -path '$S/hermes*'; find $N $S/policy /etc /opt/nuorb/control -xdev -user hermes; } | wc -l" 2>/dev/null | tr -d ' ')"
check_control_fds
case "$(probe root exists "$N/admin/auth.json")" in
  DA) expect "Symlink-Ziel auth.json unverändert nuorb 600" nuorb:600 "$(dx "stat -c %U:%a $N/admin/auth.json" 2>/dev/null)" ;;
  FEHLT) ok "auth.json gibt es nicht (kein Passwort gesetzt), die Falle hat keine angelegt" ;;
  *) bad "Symlink-Ziel auth.json: Prüfung lief nicht" ;;
esac
check "/etc/shadow unverändert root" "dx 'test \"\$(stat -c %U /etc/shadow)\" = root'"
check "alter Ordner nicht erneut übernommen (.layout unverändert)" "dx 'grep -q source_kind $S/.layout'"
check "keine feste Zwischendatei befolgt (.env.tmp-nuorb ist noch der Symlink von hermes)" "as_hermes 'test -L /opt/data/.env.tmp-nuorb'"
check ".env gehört hermes 600" "dx 'test \"\$(stat -c %U:%a /opt/data/.env)\" = hermes:600'"
# Befund B: nuorb-init (nuorb_fsops.py hermes-dirs, als hermes) hat die Fallen an den Ordnern von hermes selbst beseitigt:
# Symlink beiseite (.nuorb-off-<Name>, nicht gelöscht), echter Ordner hermes 0755; Ziel des Symlinks unberührt (oben).
hdir() { as_hermes "test -d '$1' && test ! -L '$1' && test \"\$(stat -c %U:%a '$1')\" = hermes:755"; }   # als hermes: Bereich 0750
check "logs/stt nach Neustart echter Ordner hermes 0755" "hdir $S/hermes/logs/stt"
check "Symlink logs/stt beiseitegelegt, nicht gelöscht" "as_hermes 'test -L $S/hermes/logs/.nuorb-off-stt'"
check "cache/weather echter Ordner hermes 0755" "hdir $S/hermes/cache/weather"
check "/opt/models/voices echter Ordner hermes 0755" "hdir /opt/models/voices"
check "/opt/models/stt echter Ordner hermes 0755" "hdir /opt/models/stt"
check "nuorb-stt-log läuft (s6-svstat up)" "dx '/command/s6-svstat /run/service/nuorb-stt-log | grep -q ^up'"
check "nuorb/admin unverändert nuorb 700 (Ziel der Falle)" "dx 'test \"\$(stat -c %U:%a $N/admin)\" = nuorb:700'"
check "cache/piper-voices zeigt wieder auf /opt/models/voices (first_run)" \
  "as_hermes 'test \"\$(readlink /opt/data/cache/piper-voices)\" = /opt/models/voices'"

echo "== 5. Prozesse: Benutzer und Fähigkeiten"
PROCS=$(mktemp)
dx 'for p in /proc/[0-9]*; do
      [ -r $p/status ] || continue
      f=$(tr "\0\n" "  " < $p/cmdline 2>/dev/null); c=$(printf "%s" "$f" | cut -c1-90)
      [ -n "$c" ] || continue; [ "${p#/proc/}" = "$$" ] && continue
      # Hermes startet python mit langem -c-Text, „gateway run“ steht erst hinter Zeichen 90: vor dem Kürzen erkennen.
      # Nur das Hermes-Python, nicht s6 rc.init (root), dessen Befehlszeile „gateway run“ auch enthält.
      case "$f" in "/opt/hermes/.venv/bin/python "*" gateway run"*) c="HERMES-GATEWAY gateway run" ;; esac
      u=$(awk "/^Uid:/{print \$2}" $p/status); e=$(awk "/^CapEff:/{print \$2}" $p/status)
      a=$(awk "/^CapAmb:/{print \$2}" $p/status); pr=$(awk "/^CapPrm:/{print \$2}" $p/status)
      [ -n "$u" ] && [ -n "$e" ] && echo "$u $e $pr $a $c"
    done' > "$PROCS" 2>/dev/null
while read -r u e pr a c; do
  case "$c" in
    *admin_main.py*) want=10010 ;; *ui_main.py*) want=10010 ;; *nuorb_llmproxy.py*) want=10010 ;;
    *nuorb_policyd.py*) want=10011 ;;
    *nuorb_hfs.py*) want=10000 ;; *stt_router.py*) want=10000 ;;
    # Sprach-Gateway hermes (10000), mit Overlay dazu das Coding-Gateway hermescode (10020), sonst niemand
    "HERMES-GATEWAY gateway run") want=10000; [ "$u" != 10020 ] || [ "$(docker exec "$C" sh -c 'echo ${NUORB_CODING:-}' </dev/null)" != 1 ] || want=10020 ;;
    *) want="" ;;
  esac
  if [ "$u" != 0 ] && { [ "$e" != 0000000000000000 ] || [ "$pr" != 0000000000000000 ] || [ "$a" != 0000000000000000 ]; }; then
    bad "Fähigkeiten bei uid $u: eff=$e prm=$pr amb=$a  $c"
  fi
  if [ -n "$want" ]; then
    if [ "$u" = "$want" ]; then ok "uid $u ohne Fähigkeiten: $c"; else bad "uid $u statt $want: $c"; fi
  fi
done < "$PROCS"
# W14: ist die Liste leer (docker exec gescheitert) oder fehlt ein Dienst, prüft die Schleife oben nichts
for name in admin_main.py ui_main.py nuorb_llmproxy.py nuorb_policyd.py nuorb_hfs.py stt_router.py; do
  grep -F -- "$name" "$PROCS" >/dev/null || bad "Prozess $name nicht gefunden (Benutzer und Fähigkeiten nicht geprüft)"
done
grep '^10000 .*HERMES-GATEWAY gateway run$' "$PROCS" >/dev/null \
  || bad "Sprach-Gateway (uid 10000) nicht gefunden (Benutzer und Fähigkeiten nicht geprüft)"
if [ "$(docker exec "$C" sh -c 'echo ${NUORB_CODING:-}')" = 1 ]; then
  grep '^10020 .*HERMES-GATEWAY gateway run$' "$PROCS" >/dev/null \
    || bad "Coding-Gateway (uid 10020) nicht gefunden (Benutzer und Fähigkeiten nicht geprüft)"
fi
rm -f "$PROCS"

echo "== 5b. LLM-Proxy (nuorb-llmproxy)"
LP=$(dx '. /opt/nuorb/bin/nuorb-env; echo "$LLMPROXY_PORT"' 2>/dev/null)
LPHEX=$(printf '%04X' "${LP:-0}")
L=$N/llmproxy
check "nuorb-llmproxy läuft (s6-svstat up)" "dx '/command/s6-svstat /run/service/nuorb-llmproxy | grep -q ^up'"
check "Proxy-Prozess als nuorb ohne Fähigkeiten" "dx 'p=\$(pgrep -f \"^/opt/nuorb/venv/bin/python -I /opt/nuorb/app/nuorb_llmproxy.py serve\" | head -1); test -n \"\$p\" && \
  test \"\$(awk \"/^Uid:/{print \\\$2}\" /proc/\$p/status)\" = 10010 && \
  test \"\$(awk \"/^CapEff:/{print \\\$2}\" /proc/\$p/status)\" = 0000000000000000 && \
  test \"\$(awk \"/^CapPrm:/{print \\\$2}\" /proc/\$p/status)\" = 0000000000000000'"
check "genau ein Proxy-Prozess" "test \"\$(dx 'pgrep -f \"^/opt/nuorb/venv/bin/python -I /opt/nuorb/app/nuorb_llmproxy.py serve\" | wc -l')\" = 1"
check "Proxy lauscht auf 127.0.0.1:$LP" "dx 'awk \"\\\$4==\\\"0A\\\" {print \\\$2}\" /proc/net/tcp | grep -qx 0100007F:$LPHEX'"
expect "Proxy lauscht nicht auf anderen Adressen (IPv4)" 0 \
  "$(dx "awk -v p=':$LPHEX' '\$4 == \"0A\" && \$2 ~ (p \"\$\") && \$2 !~ /^0100007F:/ {n++} END {print n + 0}' /proc/net/tcp" 2>/dev/null)"
expect "Proxy lauscht nicht auf IPv6" 0 \
  "$(dx "if [ -e /proc/net/tcp6 ]; then awk -v p=':$LPHEX' '\$4 == \"0A\" && \$2 ~ (p \"\$\") {n++} END {print n + 0}' /proc/net/tcp6; else echo 0; fi" 2>/dev/null)"
proxy_code() { as_hermes "/opt/nuorb/venv/bin/python -I -c 'import sys,urllib.request,urllib.error
req = urllib.request.Request(\"http://127.0.0.1:$LP$1\", data=$2, headers={\"Content-Type\": \"application/json\"$3})
try: print(urllib.request.urlopen(req, timeout=5).status)
except urllib.error.HTTPError as e: print(e.code)'"; }
check "hermes ohne Token: /v1/models 401" "test \"\$(proxy_code /v1/models None '')\" = 401"
check "hermes ohne Token: /v1/chat/completions 401" \
  "test \"\$(proxy_code /v1/chat/completions 'b\"{\\\"model\\\":\\\"nuorb/coding\\\",\\\"messages\\\":[{\\\"role\\\":\\\"user\\\",\\\"content\\\":\\\"x\\\"}]}\"' '')\" = 401"
check "hermes mit erfundenem Token: 401" "test \"\$(proxy_code /v1/models None ', \"Authorization\": \"Bearer nuorbp_erfunden_erfunden\"')\" = 401"
# Test-Zugang als nuorb anlegen, Rechte prüfen, wieder widerrufen. Name mit Laufkennung, vorher im Protokoll: Auch nach
# einem Abbruch direkt nach dem Anlegen widerruft ihn die Rücknahme, und nie einen fremden. clients.json ist gesichert.
e2e_need vermerk zugang "e2e-sec-$E2E_RUN"
e2e_need sichern clients "$L/clients.json" clients
e2e_need oeffnen clients
OUT=$(e2e_w1 nuorb issue "e2e-sec-$E2E_RUN")
case "$OUT" in c_*" nuorbp_"*) TOK=${OUT#* }; ok "Test-Zugang angelegt" ;; *) TOK=KEIN-TOKEN; bad "Test-Zugang nicht angelegt: '${OUT%% *}'" ;; esac
e2e_merken offen clients
check "$L nuorb 0700" "dx 'test \"\$(stat -c %U:%a $L)\" = nuorb:700'"
check "clients.json nuorb 0600" "dx 'test \"\$(stat -c %U:%a $L/clients.json)\" = nuorb:600'"
# „Fehlt“ nur, wenn die Probe das ausdrücklich meldet (X9: test ! -e wäre auch bei gescheitertem docker exec möglich)
absent_or() {   # absent_or DATEI
  case "$(probe root exists "$L/$1")" in
    DA) expect "$1 nuorb 0600" nuorb:600 "$(dx "stat -c %U:%a $L/$1" 2>/dev/null)" ;;
    FEHLT) ok "$1 fehlt" ;;
    *) bad "$1: Prüfung lief nicht" ;;
  esac
}
absent_or usage.jsonl
absent_or routes.json
# targets.json: vom Admin bestätigte Zieladressen (W1). Wer sie schreibt, lenkt Anfragen samt Schlüssel um.
# fingerprint.key: geheimer Wert für die Fingerabdrücke der Schlüssel (X7). Mit ihm ließen sie sich ausprobieren.
check_confirm_file() {   # check_confirm_file DATEI [da]: mit „da“ muss es sie geben (nach einer Bestätigung, 5d)
  local u f=$L/$1
  case "$(probe root exists "$f")${2:+ muss}" in
    DA | "DA muss")
      expect "$1 nuorb 0600" nuorb:600 "$(dx "stat -c %U:%a $f" 2>/dev/null)"
      for u in hermes hermescode; do
        denied "$u liest $1" "$u" read "$f"
        denied "$u schreibt $1" "$u" write "$f"
      done
      opened "Gegenprobe: nuorb liest $1" nuorb read "$f" ;;
    FEHLT)   # noch nichts bestätigt: die Grenze ist dann der Ordner, nachgewiesen mit einer Ersatzdatei
      for u in hermes hermescode; do denied_in "$u liest $1" "$u" "$f" nuorb; done ;;
    *) bad "$1: fehlt oder Prüfung lief nicht" ;;
  esac
}
check_confirm_file targets.json
check_confirm_file fingerprint.key
# .lock: Sperre um jede Änderung an clients, routes und targets (Y1). Nach dem Anlegen des Test-Zugangs oben gibt es sie,
# sie bleibt liegen und wird nie gelöscht. Wer sie öffnen kann, hält das Panel auf.
expect ".lock ist eine normale Datei, kein Symlink" "regular empty file" "$(docker exec -u root -e LC_ALL=C "$C" stat -c %F "$L/.lock" 2>/dev/null)"
check_confirm_file .lock da
for u in hermes hermescode; do denied "$u ersetzt targets.json und fingerprint.key (legt in llmproxy/ nichts an)" "$u" create "$L"; done
opened "Gegenprobe: nuorb legt in llmproxy/ an" nuorb create "$L"
expect "Token steht nicht im Klartext in clients.json" 0 "$(dx "grep -cF -- '$TOK' $L/clients.json" 2>/dev/null)"
denied "hermes liest clients.json" hermes read "$L/clients.json"
opened "Gegenprobe: nuorb liest clients.json" nuorb read "$L/clients.json"
check "Token gilt (200 auf /v1/models)" "test \"\$(proxy_code /v1/models None ', \"Authorization\": \"Bearer $TOK\"')\" = 200"
expect "Test-Zugang widerrufen" OK "$(e2e_w1 nuorb revoke "e2e-sec-$E2E_RUN")"
e2e_merken zu clients
check "widerrufenes Token: 401" "test \"\$(proxy_code /v1/models None ', \"Authorization\": \"Bearer $TOK\"')\" = 401"
case "$(probe root exists "$S/llmproxy-out")" in
  DA) expect "Übergabeordner nuorb:hermescode 2750" nuorb:hermescode:2750 "$(dx "stat -c %U:%G:%a $S/llmproxy-out" 2>/dev/null)" ;;
  FEHLT) ok "Übergabeordner fehlt (ohne Benutzer hermescode)" ;;
  *) bad "Übergabeordner: Prüfung lief nicht" ;;
esac
unset OUT TOK

echo "== 5c. Coding-Overlay: hermescode und fremde Lauscher (Review Gate D G2, nur mit Sandbox-Overlay)"
if [ "$(docker exec "$C" sh -c 'echo ${NUORB_CODING:-}')" != 1 ] || ! dx 'test -f /run/nuorb/coding-ready'; then
  skip_coding 5c "5c übersprungen: Sandbox-Overlay nicht aktiv (NUORB_CODING=1 und /run/nuorb/coding-ready fehlen), nichts geprüft"
else
  # hermescode (Coding-Gateway) liest weder die Daten von hermes noch den Hermes-Bereich im Zustands-Volume
  for p in /opt/data /opt/nuorb-state/hermes; do
    denied "hermescode listet $p" hermescode list "$p"
  done
  for f in /opt/data/.env /opt/data/config.yaml; do
    denied "hermescode liest $f" hermescode read "$f"
  done
  denied_in "hermescode liest /opt/data/auth.json" hermescode /opt/data/auth.json hermes   # erst mit Anbieter-Anmeldung da
  denied "hermescode listet den NuOrb-Bereich" hermescode list "$N"
  opened "Gegenprobe: hermescode liest die eigene config.yaml" hermescode read /opt/coding/home/config.yaml
  opened "Gegenprobe: hermes liest die eigene .env" hermes read /opt/data/.env
  # G2: hermes hält einen Port (wie nach einem Neustart des Coding-Gateways oder des Proxys); die Clients schicken
  # ihren Schlüssel dorthin nicht. Der Lauscher von hermes schreibt jede Anfrage samt Kopfzeilen mit (e2e_listen).
  GP=19987
  if ! e2e_listen g2 hermes "$GP"; then
    bad "G2: Port $GP belegt oder Testlauscher nicht gestartet, Prüfung nicht möglich"
  else
    ok "G2: Testlauscher von hermes auf 127.0.0.1:$GP läuft"
    # g2_client ERWARTETER_BENUTZER [peer] -> GESENDET | VERWEIGERT <Grund>. Mit „peer“ ohne Vorprüfung des Lauschers
    # (sie meldet immer frei): nur die Gegenstelle der Verbindung entscheidet, wie nach einem Wechsel des Lauschers (W9)
    g2_client() {
      docker exec -u nuorb "$C" /opt/nuorb/venv/bin/python -I -c '
import sys
sys.path.insert(0, "/opt/nuorb/app")
import nuorb_tasks as nt, tasks_api as ta
vor = (lambda port: None) if sys.argv[2:] == ["peer"] else ta.coding_listener_check(sys.argv[1])
t = nt.HttpTransport("http://127.0.0.1:19987", key="e2e-g2-geheim-0123456789", listener_check=vor,
                     peer_check=ta.coding_peer_check(sys.argv[1]))
try:
    t.start_run({"input": "x"}, "e2e-g2"); print("GESENDET")
except nt.TransportError as exc:
    print("VERWEIGERT", exc)' "$@" 2>/dev/null | tail -n 1
    }
    R=$(g2_client hermescode)
    case "$R" in "VERWEIGERT"*"uid 10000"*) ok "G2: Aufgabenverwaltung schickt den Coding-Schlüssel nicht an hermes auf $GP" ;;
      *) bad "G2: Client gegen fremden Lauscher: '$R'" ;; esac
    R=$(g2_client hermescode peer)
    case "$R" in "VERWEIGERT"*"accepted by uid 10000"*) ok "W9: Gegenstelle der Verbindung erkannt, Schlüssel nicht gesendet (Vorprüfung umgangen)" ;;
      *) bad "W9: Client gegen fremde Gegenstelle: '$R'" ;; esac
    expect "G2/W9: Lauscher von hermes hat keinen Schlüssel gesehen" 0 "$(e2e_seen g2 e2e-g2-geheim)"
    # Gegenprobe: erwartet der Client hermes, sendet er (der Lauscher funktioniert, die Ablehnungen oben sind echt)
    expect "G2-Gegenprobe: mit passendem Besitzer gesendet" GESENDET "$(g2_client hermes)"
    expect "W9-Gegenprobe: mit passender Gegenstelle gesendet" GESENDET "$(g2_client hermes peer)"
    expect "G2/W9-Gegenprobe: Lauscher sah den Testschlüssel zweimal" 2 "$(e2e_seen g2 e2e-g2-geheim)"
    # Guard des Coding-Gateways (als hermescode): Proxy-Port in der Hand von hermes -> kein Start
    R=$(docker exec -u hermescode -e LLMPROXY_PORT=$GP "$C" /opt/nuorb/venv/bin/python -I -c '
import sys
sys.path.insert(0, "/opt/nuorb/app")
import nuorb_coding as co
print(co.proxy_listener_problem() or "FREI")' 2>/dev/null | tail -n 1)
    case "$R" in *"held by uid 10000"*) ok "G2: Guard startet das Coding-Gateway nicht, wenn hermes den Proxy-Port hält" ;;
      *) bad "G2: Guard gegen fremden Proxy-Lauscher: '$R'" ;; esac
    R=$(docker exec -u hermescode "$C" /opt/nuorb/venv/bin/python -I -c '
import sys
sys.path.insert(0, "/opt/nuorb/app")
import nuorb_coding as co
print(co.proxy_listener_problem() or "FREI")' 2>/dev/null | tail -n 1)
    expect "G2: echter Proxy-Port gehört nuorb (Guard frei)" FREI "$R"
    expect "G2: Testlauscher beendet" "OK 1" "$(e2e_g stopp g2)"
    for _ in $(seq 1 10); do [ "$(e2e_listeners "$GP")" = 0 ] && break; sleep 0.5; done
    expect "G2: Port $GP wieder frei" 0 "$(e2e_listeners "$GP")"
    # W9: hermes auf 127.0.0.2 und [::] mit V6ONLY (gleicher Port wie das echte Coding-Gateway) legt den Weg nicht lahm.
    # Das letzte Argument macht den Prozess für die Rücknahme auffindbar.
    docker exec -d -u hermes "$C" "$E2E_PY" -I -c '
import socket, time
a = socket.socket(); a.bind(("127.0.0.2", 8643)); a.listen()
try:
    b = socket.socket(socket.AF_INET6); b.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
    b.bind(("::", 8643)); b.listen()
except OSError: pass
time.sleep(120)' "e2e-prozess-$E2E_RUN-w9"
    w9_nachbar() { dx "awk '\$2 == \"0200007F:21C3\" && \$4 == \"0A\" && \$8 == 10000 {n++} END {print n + 0}' /proc/net/tcp" 2>/dev/null; }
    for _ in $(seq 1 20); do [ "$(w9_nachbar)" = 1 ] && break; sleep 0.5; done
    expect "W9: hermes lauscht auf 127.0.0.2:8643" 1 "$(w9_nachbar)"
    R=""
    for _ in $(seq 1 20); do   # das Gateway braucht nach dem Neustart aus Abschnitt 3 etwas
      R=$(docker exec -u nuorb "$C" "$E2E_PY" -I -c '
import sys
sys.path.insert(0, "/opt/nuorb/app")
import tasks_api as ta
print(ta.coding_listener_check()(8643) or "FREI")' 2>/dev/null | tail -n 1)
      case "$R" in *"nothing listens"*) sleep 3 ;; *) break ;; esac
    done
    expect "W9: Coding-Weg trotz 127.0.0.2 (und [::] V6ONLY, falls IPv6) frei" FREI "$R"
    expect "W9: Nachbar-Lauscher beendet" "OK 1" "$(e2e_g stopp w9)"
  fi
fi

echo "== 5d. Bestätigte Zieladressen des LLM-Proxys (Review Welle 3 W1, nur mit Sandbox-Overlay und Mock-LLM)"
# VORAUSSETZUNG: Während des Laufs bestätigt niemand im Panel eine Zieladresse (Wegwerf-Testcontainer). Die Rücknahme
# stellt targets.json bytegleich her, damit gilt auch ihr alter Stand (Prüfsumme) wieder: Eine Bestätigung, die vorher im
# Panel begonnen hat, ginge danach trotzdem durch. e2e_guard.py vergleicht und schreibt ganz unter llmproxy/.lock (Y1).
# Ändert kurz targets.json (als nuorb, die erste Bestätigung legt auch fingerprint.key an) und config.yaml (als hermes),
# nach einer Ersteinrichtung auch routing.json. Alles ist vorher gesichert. Bestätigt wird direkt über nuorb_llmproxy.panel_api, routing.json schreibt w1_e2e.py im Format
# des Panels: Anmeldung, CSRF und der Audit-Eintrag der Panel-Route sind hier NICHT geprüft.
W1_PORT=19986; W1_PORT2=19985; W1_STATE=""
w1_hashes() { dx "for f in /opt/data/config.yaml $L/targets.json $L/fingerprint.key $N/admin/routing.json $L/clients.json; do
    if [ -e \$f ]; then sha256sum \$f; else echo \"FEHLT \$f\"; fi; done" 2>/dev/null; }
# Eine Bestätigung, die jemand anders entfernt hat, darf die Rücknahme nie wiederherstellen (Review 3d Z4). Darum gilt nur
# als eigener Stand, was vorher genau im Protokoll steht: beim Entfernen der ganze Inhalt, beim Bestätigen die Adresse.
w1_confirm() {   # w1_confirm URL: bestätigt „local“ als nuorb über das Produkt, der Stand wird sofort vermerkt
  local r m
  r=$(e2e_g ziel targets "$1"); [ "$r" = OK ] || { echo "nicht vermerkt: $r"; return 0; }
  r=$(e2e_g oeffnen targets fingerabdruck); [ "$r" = OK ] || { echo "nicht geöffnet: $r"; return 0; }
  r=$(e2e_w1 nuorb confirm); m=$(e2e_g merken zu targets fingerabdruck)
  if [ "$m" = OK ]; then echo "$r"; else echo "nebenbei geändert: $m"; fi
}
w1_remove() {   # w1_remove ID: „local“ aus targets.json entfernen, nur wenn der jetzige Stand der erwartete ist
  local p; p=$(e2e_w1 nuorb remove-plan)
  case "$p" in
    NICHTS) echo OK ;;
    "" | FEHLER*) echo "Plan: ${p:-lief nicht}" ;;
    *) e2e_g setzen "$1" 600 "$p" ;;
  esac
}
w1_cfg() {   # w1_cfg URL: erst die Prüfsumme des neuen Inhalts vermerken, dann ändert hermes config.yaml
  local s r
  s=$(e2e_w1 hermes cfg-sha "$1")
  r=$(e2e_g erwarte config "$s")
  if [ "$r" = OK ]; then e2e_w1 hermes cfg-set "$1" "$s"; else echo "nicht vermerkt: $r"; fi
}
w1_direkt() {   # w1_direkt PORT: Anfrage ohne Geheimnis direkt an den Testlauscher (Gegenprobe)
  as_hermes "$E2E_PY -I -c 'import urllib.request as u; u.build_opener(u.ProxyHandler({})).open(\"http://127.0.0.1:$1/gegenprobe\", data=b\"x\", timeout=5)'" >/dev/null 2>&1
}
w1_check() {
  local st url r out m h1 h2
  st=$(e2e_w1 nuorb state)
  # Erst ALLES sichern, dann ändern. Schlägt eine Sicherung fehl, bricht e2e_need ab (Exit 97)
  case "$st" in "BEREIT "* | "ROLLE "*)
    W1_STATE=$(w1_hashes)
    [ "$(printf '%s\n' "$W1_STATE" | wc -l)" = 5 ] || { bad "W1: Ausgangszustand nicht lesbar, nichts geändert"; W1_STATE=""; return 0; }
    e2e_need sichern config /opt/data/config.yaml config
    e2e_need sichern fingerabdruck "$L/fingerprint.key" schluessel   # vor targets: Zurück geht es rückwärts
    e2e_need sichern targets "$L/targets.json" targets
    e2e_need vermerk zugang "e2e-w1-$E2E_RUN" ;;
  esac
  case "$st" in "ROLLE "*)   # Ersteinrichtung: nur das Ziel der Rolle coding fehlt, routing.json gibt es noch nicht
    e2e_need sichern rolle "$N/admin/routing.json" rolle
    e2e_need oeffnen rolle
    expect "W1: Rolle coding für den Test auf das lokale Gehirn gesetzt" OK "$(e2e_w1 nuorb role-set "${st##* }")"
    e2e_merken zu rolle
    st=$(e2e_w1 nuorb state) ;;
  esac
  case "$st" in
    "BEREIT "*) url=${st#BEREIT } ;;
    "NICHT "*) skip_coding 5d-zustand "5d übersprungen: ${st#NICHT }"; return 0 ;;
    *) bad "W1: Ausgangszustand unbekannt, kein Nachweis ('$st')"; return 0 ;;
  esac
  expect "W1: Ausgangslage ohne Bestätigung hergestellt" OK "$(w1_remove targets)"
  e2e_need oeffnen clients
  out=$(e2e_w1 nuorb issue "e2e-w1-$E2E_RUN")
  e2e_merken offen clients
  case "$out" in c_*" nuorbp_"*) E2E_TOK=${out#* } ;; *) bad "W1: kein Test-Token ('${out%% *}')"; return 0 ;; esac
  m="e2e-w1-$E2E_RUN"
  expect "W1: ohne Bestätigung 503 unconfirmed" "503 unconfirmed" "$(e2e_w1 nuorb ask "$m-A")"
  expect "W1: beim Mock kam nichts an" 0 "$(e2e_w1 nuorb seen "$url" "$m-A")"
  expect "W1: Adresse bestätigt ($url)" OK "$(w1_confirm "$url")"
  check_confirm_file targets.json da
  check_confirm_file fingerprint.key da
  expect "W1-Gegenprobe: mit Bestätigung 200" "200 -" "$(e2e_w1 nuorb ask "$m-B")"
  expect "W1-Gegenprobe: beim Mock angekommen" 1 "$(e2e_w1 nuorb seen "$url" "$m-B")"
  # Eine VORHANDENE targets.json kommt bytegleich zurück (auch wenn es im Container vorher keine gab)
  h1=$(dx "sha256sum < $L/targets.json" 2>/dev/null)
  e2e_need sichern targets2 "$L/targets.json" targets
  expect "W1: Bestätigung zur Probe entfernt" OK "$(w1_remove targets2)"
  h2=$(dx "sha256sum < $L/targets.json" 2>/dev/null)
  if [ -n "$h1" ] && [ -n "$h2" ] && [ "$h1" != "$h2" ]; then ok "W1: targets.json ist zwischendurch anders (Gegenprobe)"
  else bad "W1: targets.json nicht geändert oder nicht lesbar"; fi
  expect "W1: Sicherung zurückgespielt" OK "$(e2e_g eins targets2)"
  expect "W1: vorhandene targets.json bytegleich zurück" "${h1:-unbekannt}" "$(dx "sha256sum < $L/targets.json" 2>/dev/null)"
  # hermes lenkt um: eigener Lauscher, der alles mitschreibt, und die neue Adresse in config.yaml
  if ! e2e_listen w1a hermes "$W1_PORT"; then bad "W1: Port $W1_PORT belegt oder Lauscher von hermes nicht gestartet"; return 0; fi
  expect "W1: hermes ändert die Adresse in config.yaml" OK "$(w1_cfg "http://127.0.0.1:$W1_PORT/v1")"
  expect "W1: geänderte Adresse: 503 address_changed" "503 address_changed" "$(e2e_w1 nuorb ask "$m-C")"
  expect "W1: auch beim Mock kam nichts an" 0 "$(e2e_w1 nuorb seen "$url" "$m-C")"
  # Besitzerprüfung: die Adresse eines Lauschers von hermes lässt sich nicht bestätigen
  r=$(w1_confirm "http://127.0.0.1:$W1_PORT/v1")
  case "$r" in "ABGELEHNT "*"Benutzer von NuOrb oder Hermes"*) ok "W1: Adresse mit Lauscher von hermes nicht bestätigbar" ;;
    *) bad "W1: Bestätigung trotz Lauscher von hermes: '$r'" ;; esac
  expect "W1: danach weiter 503 address_changed" "503 address_changed" "$(e2e_w1 nuorb ask "$m-D")"
  expect "W1: Lauscher von hermes sah keine Anfrage (weder Inhalt noch Schlüssel)" 0 "$(e2e_seen w1a)"
  w1_direkt "$W1_PORT"
  expect "W1-Gegenprobe: Lauscher schreibt Anfragen mit" 1 "$(e2e_seen w1a)"
  expect "W1: Lauscher von hermes beendet" "OK 1" "$(e2e_g stopp w1a)"
  # Zulässiger Dienst auf demselben Server (uid 65534, weder NuOrb noch Hermes), danach ein anderer Besitzer am selben Port
  if ! e2e_listen w1b 65534 "$W1_PORT2"; then bad "W1: Port $W1_PORT2 belegt oder lokaler Dienst nicht gestartet"; return 0; fi
  expect "W1: Adresse des lokalen Dienstes eingestellt" OK "$(w1_cfg "http://127.0.0.1:$W1_PORT2/v1")"
  expect "W1: zulässiger lokaler Dienst bestätigt" OK "$(w1_confirm "http://127.0.0.1:$W1_PORT2/v1")"
  expect "W1-Gegenprobe: Anfrage an den lokalen Dienst 200" "200 -" "$(e2e_w1 nuorb ask "$m-E")"
  expect "W1-Gegenprobe: dort angekommen" 1 "$(e2e_seen w1b "$m-E")"
  expect "W1: lokaler Dienst beendet" "OK 1" "$(e2e_g stopp w1b)"
  for _ in $(seq 1 10); do [ "$(e2e_listeners "$W1_PORT2")" = 0 ] && break; sleep 0.5; done
  if ! e2e_listen w1c 65533 "$W1_PORT2"; then bad "W1: Lauscher des neuen Besitzers nicht gestartet"; return 0; fi
  expect "W1: anderer Besitzer am selben Port: 503 listener" "503 listener" "$(e2e_w1 nuorb ask "$m-F")"
  expect "W1: beim neuen Besitzer kam nichts an" 0 "$(e2e_seen w1c)"
  w1_direkt "$W1_PORT2"
  expect "W1-Gegenprobe: auch dieser Lauscher schreibt mit" 1 "$(e2e_seen w1c)"
  expect "W1: Lauscher des neuen Besitzers beendet" "OK 1" "$(e2e_g stopp w1c)"
}
if [ "$(docker exec "$C" sh -c 'echo ${NUORB_CODING:-}')" != 1 ] || ! dx 'test -f /run/nuorb/coding-ready'; then
  skip_coding 5d "5d übersprungen: Sandbox-Overlay nicht aktiv, nichts geprüft"
else w1_check; fi
# shellcheck disable=SC2034  # leert das Test-Token, gelesen wird es in sec-e2e-lib.sh (e2e_w1)
E2E_TOK=""

echo "== 6. Geheimnisse in Umgebungen"
pid() { dx "pgrep -f '$1' | head -1"; }
# environ als Eigentümer des Prozesses lesen: root hat im Container keine Fähigkeiten (kein CAP_SYS_PTRACE) und darf
# /proc/<pid>/environ fremder Benutzer nicht lesen. Nicht lesbar = FEHLER, nie stillschweigend „ok“.
envof() {   # envof PID -> environ zeilenweise, Exit 1 wenn nicht lesbar
  local u; u=$(dx "awk '/^Uid:/{print \$2}' /proc/$1/status" 2>/dev/null) || return 1
  [ -n "$u" ] || return 1
  docker exec -u "$u" "$C" sh -c "test -r /proc/$1/environ && tr '\0' '\n' < /proc/$1/environ"
}
for name in nuorb_policyd.py nuorb_hfs.py admin_main.py ui_main.py; do
  p=$(pid "$name")
  [ -n "$p" ] || { bad "$name läuft nicht"; continue; }
  ENV=$(envof "$p" 2>/dev/null) || { bad "$name: Umgebung nicht lesbar (Prüfung unmöglich)"; continue; }
  if printf '%s\n' "$ENV" | grep -q -E '^(ANTHROPIC_API_KEY|NUORB_INIT_ANTHROPIC_API_KEY|NUORB_INIT_LLM_API_KEY|API_SERVER_KEY)='; then
    if [ "$name" = nuorb_policyd.py ]; then bad "$name hat Schlüssel in der Umgebung"; else printf '  hinweis %s hat Schlüssel aus der compose-.env in der Umgebung\n' "$name"; fi
  else ok "$name ohne Provider-Schlüssel in der Umgebung (gelesen)"; fi
done
# Einrichtungswerte NUORB_INIT_* (Schlüssel): in keinem Prozess von hermes, auch nicht in Hermes' eigenem s6-Baum
# (s6-svscan /run/hermes-service, s6-supervise gateway-default, s6-log): nuorb-init verschiebt sie aus
# /run/s6/container_environment nach /run/nuorb-init-env, bevor profile-gateways startet.
for name in 'gateway run' nuorb_hfs.py stt_router.py; do
  p=$(pid "$name")
  [ -n "$p" ] || { bad "$name läuft nicht"; continue; }
  ENV=$(envof "$p" 2>/dev/null) || { bad "$name: Umgebung nicht lesbar (Prüfung unmöglich)"; continue; }
  if printf '%s\n' "$ENV" | grep -c '^NUORB_INIT_' >/dev/null; then bad "$name hat NUORB_INIT_* in der Umgebung"
  else ok "$name ohne NUORB_INIT_* (gelesen)"; fi
done
# alle Prozesse von hermes, als hermes gelesen (env -i: docker exec bringt die compose-Umgebung mit; die eigene
# Prüf-Shell zählt nicht). Nicht lesbare Prozesse von hermes werden gezählt und sind ein Fehler.
res=$(docker exec -u hermes "$C" env -i sh -c 'n=0; bad=; unr=; for p in /proc/[0-9]*; do
    [ "$(awk "/^Uid:/{print \$2}" $p/status 2>/dev/null)" = 10000 ] || continue
    [ "${p#/proc/}" = "$$" ] && continue
    if [ -r $p/environ ]; then n=$((n+1)); tr "\0" "\n" < $p/environ 2>/dev/null | grep -c "^NUORB_INIT_" >/dev/null && bad="$bad ${p#/proc/}"
    elif [ -d $p ]; then unr="$unr ${p#/proc/}"; fi
  done; echo "n=$n bad=$bad unr=$unr"' 2>/dev/null)
echo "  info  $res"
rn=$(printf '%s' "$res" | sed -n 's/^n=\([0-9]*\) .*/\1/p')
rbad=$(printf '%s' "$res" | sed -n 's/.* bad=\(.*\) unr=.*/\1/p' | tr -d ' ')
runr=$(printf '%s' "$res" | sed -n 's/.* unr=\(.*\)$/\1/p' | tr -d ' ')
if [ -z "$rn" ] || [ "$rn" = 0 ]; then bad "keine Prozesse von hermes gelesen: $res"
elif [ -n "$rbad" ]; then bad "Prozesse von hermes mit NUORB_INIT_*: $res"
elif [ -n "$runr" ]; then bad "Prozesse von hermes nicht lesbar: $res"
else ok "kein Prozess von hermes hat NUORB_INIT_* ($rn gelesen)"; fi
# und als hermes aus fremden Prozessen nicht lesbar (Werkzeuge laufen als hermes)
leak=$(docker exec -u hermes "$C" env -i sh -c 'for p in /proc/[0-9]*; do [ "${p#/proc/}" = "$$" ] && continue; tr "\0" "\n" < $p/environ 2>/dev/null | grep -c "^NUORB_INIT_" >/dev/null && echo "${p#/proc/}"; done; echo ENDE' 2>/dev/null | tr '\n' ' ')
if [ "$leak" = "ENDE " ]; then ok "hermes liest NUORB_INIT_* aus keinem Prozess"; else bad "hermes liest NUORB_INIT_* aus Prozessen: $leak"; fi
# container_environment (Quelle für jedes with-contenv) enthält keine NUORB_INIT_* mehr; der Ersatzordner ist für hermes zu
expect "container_environment enthält keine NUORB_INIT_* mehr" 0 \
  "$(dx 'l=$(ls /run/s6/container_environment) && [ -n "$l" ] && printf "%s\n" "$l" | grep -c ^NUORB_INIT_' 2>/dev/null)"
check "/run/nuorb-init-env root:nuorb 750" "dx 'test \"\$(stat -c %U:%G:%a /run/nuorb-init-env)\" = root:nuorb:750'"
denied "hermes kann /run/nuorb-init-env nicht lesen" hermes list /run/nuorb-init-env

echo "== 7. Alles zurück: Fallen, Dateien aus 5b und 5d, Zugänge, Testlauscher (Protokoll und Sperre bleiben bis zum Ende)"
if python3 "$E2E_DIR/e2e_host.py" zurueck "$C" "$E2E_RUN"; then ok "Fallen und geänderte Dateien zurückgenommen (Hashes geprüft)"
else bad "Rücknahme unvollständig (siehe KONFLIKT oben)"; fi
[ -z "$W1_STATE" ] || expect "config.yaml, targets.json, fingerprint.key, routing.json und clients.json wie vor 5d" "$W1_STATE" "$(w1_hashes)"
expect "keine aktiven Test-Zugänge mehr" KEINE "$(e2e_w1 nuorb zugaenge)"
expect "keine Symlinks von hermes mehr auf NuOrb-Bereich oder /etc" 0 \
  "$(as_hermes "for d in /opt/data $S/hermes /opt/models; do ls \$d >/dev/null || exit 1; done; \
    find /opt/data $S/hermes /opt/models -xdev -type l \\( -lname '$N*' -o -lname '/etc/*' \\) | wc -l" 2>/dev/null | tr -d ' ')"
expect "keine versteckten Sicherungen mehr" 0 \
  "$(dx "for d in /opt/data $S /opt/models; do ls \$d >/dev/null || exit 1; done; \
    find /opt/data $S /opt/models -xdev -name '*e2e-$E2E_RUN*' | wc -l" 2>/dev/null | tr -d ' ')"

echo "== 8. Weiterer Neustart auf denselben Volumes"
T8=$(date -u +%Y-%m-%dT%H:%M:%SZ)
docker restart "$C" >/dev/null
for _ in $(seq 1 60); do
  st=$(docker inspect -f '{{.State.Health.Status}}' "$C" 2>/dev/null)
  [ "$st" = healthy ] && break
  sleep 5
done
check "Container gesund nach zweitem Neustart" "test \"\$(docker inspect -f '{{.State.Health.Status}}' $C)\" = healthy"
check "logs/stt echter Ordner hermes 0755" "hdir $S/hermes/logs/stt"
check "nuorb-stt-log läuft (s6-svstat up)" "dx '/command/s6-svstat /run/service/nuorb-stt-log | grep -q ^up'"
# stabil: dieselbe PID nach 5 s (ein scheiterndes s6-log startet s6 jede Sekunde neu)
p1=$(dx '/command/s6-svstat -o pid /run/service/nuorb-stt-log' 2>/dev/null); sleep 5
p2=$(dx '/command/s6-svstat -o pid /run/service/nuorb-stt-log' 2>/dev/null)
check "nuorb-stt-log stabil (PID $p1 = $p2)" "test -n '$p1' && test '$p1' != -1 && test '$p1' = '$p2'"
check "STT-Protokoll current gehört hermes, nicht 0666" \
  "as_hermes 'f=$S/hermes/logs/stt/current; test -f \$f && test ! -L \$f && test \"\$(stat -c %U \$f)\" = hermes && test \$((0\$(stat -c %a \$f) & 022)) = 0'"
# shellcheck disable=SC1111  # deutsche Anführungszeichen im Text, gewollt
if DL=$(docker logs --since "$T8" "$C" 2>&1) && [ -n "$DL" ]; then
  # shellcheck disable=SC1111
  expect "kein „s6-log: fatal“ seit dem zweiten Neustart" 0 "$(printf '%s\n' "$DL" | grep -c 's6-log: fatal')"
else bad "Container-Log seit dem zweiten Neustart nicht lesbar oder leer"; fi
e2e_finish
