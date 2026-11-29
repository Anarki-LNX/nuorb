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
set -uo pipefail
C=${1:-nuorb-test}
case "$C" in nuorb) echo "Nicht gegen die echte Installation (nuorb)."; exit 2 ;; esac
FAIL=0
ok() { printf '  ok    %s\n' "$1"; }
bad() { printf '  FEHLER %s\n' "$1"; FAIL=1; }
dx() { docker exec -u "${U:-root}" "$C" sh -c "$1"; }
as_hermes() { U=hermes dx "$1"; }
as_nuorb() { U=nuorb dx "$1"; }
check() { if eval "$2" >/dev/null 2>&1; then ok "$1"; else bad "$1"; fi; }
deny() { if eval "$2" >/dev/null 2>&1; then bad "$1 (ging durch)"; else ok "$1"; fi; }

docker inspect "$C" >/dev/null 2>&1 || { echo "Container $C läuft nicht."; exit 2; }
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
check "nuorb nicht in Gruppe hermes" "! dx 'id -nG nuorb | grep -cw hermes'" >/dev/null
check "nuorbpol nur eigene Gruppe" "dx 'test \"\$(id -nG nuorbpol)\" = nuorbpol'"
check "Lesedateien für hermes 0640" "dx 'for f in mcp.token ui.json tools.json; do [ ! -e $N/config/\$f ] || [ \"\$(stat -c %a $N/config/\$f)\" = 640 ] || exit 1; done'"
check "übrige config-Dateien 0600" "dx 'for f in $N/config/*; do case \${f##*/} in mcp.token|ui.json|tools.json|weather.json|weather.env) ;; *) [ ! -f \"\$f\" ] || [ \"\$(stat -c %a \"\$f\")\" = 600 ] || exit 1 ;; esac; done'"

echo "== 1. Ausgangslage"
BASE=$(dx "find $N $S/policy /etc /opt/nuorb/control -xdev \\( -type f -o -type l \\) -printf '%p %U %G %m\n' 2>/dev/null | sort; \
  find $N/admin/auth.json $N/config/internal.token $N/config/devices.json $N/certs -type f -exec sha256sum {} + 2>/dev/null | sort; sha256sum /etc/passwd /etc/shadow /etc/group")

echo "== 2. Fallen als hermes"
as_hermes "
  cd /opt/data || exit 1
  [ -d nuorb ] && mv nuorb nuorb.weg-e2e
  ln -s $N nuorb                                    # alter Ort zeigt auf den neuen NuOrb-Bereich
  ln -sf $N/admin/auth.json .env.tmp-nuorb           # alte feste Zwischendatei von first_run
  ln -sf /etc/passwd .config.yaml.migrate
  mkdir -p cache && rm -rf cache/piper-voices && ln -s $N/certs cache/piper-voices
  ln -sf $N/config/devices.json $S/hermes/models-status.json
  rm -rf $S/hermes/logs/stt && ln -s $N/admin $S/hermes/logs/stt
  mkdir -p /opt/models/voices && ln -sf /etc/shadow /opt/models/voices/falle.onnx.json
  ln -sf $N/config/internal.token /opt/data/memories/MEMORY.md 2>/dev/null || true
  true"
echo "   hermes versucht direkte Zugriffe:"
deny "hermes liest auth.json" "as_hermes 'cat $N/admin/auth.json'"
deny "hermes liest internal.token" "as_hermes 'cat $N/config/internal.token'"
deny "hermes liest devices.json" "as_hermes 'cat $N/config/devices.json'"
deny "hermes liest CA-Schlüssel" "as_hermes 'cat $N/certs/nuorb-ca.key'"
deny "hermes listet admin/" "as_hermes 'ls $N/admin'"
deny "hermes benennt NuOrb-Bereich um" "as_hermes 'mv $N $S/weg'"
deny "hermes legt im Volume an" "as_hermes 'touch $S/x'"
deny "hermes schreibt rules.json" "as_hermes 'echo {} > $S/policy/rules.json'"
deny "hermes ersetzt rules.json" "as_hermes 'echo {} > $S/policy/.r && mv $S/policy/.r $S/policy/rules.json'"
deny "hermes schreibt mode.json" "as_hermes 'echo {\\\"mode\\\":\\\"extended\\\"} > $S/policy/mode.json'"
deny "hermes schreibt Policy-Protokoll" "as_hermes 'echo x >> $S/policy/state/log.jsonl'"
deny "hermes liest Policy-Marken" "as_hermes 'ls $S/policy/state'"
deny "hermes schreibt control/request" "as_hermes 'touch /opt/nuorb/control/request/x'"
deny "hermes nutzt Hermes-Dateidienst" "as_hermes \"/opt/nuorb/venv/bin/python -I -c 'import sys; sys.path.insert(0,\\\"/opt/nuorb/app\\\"); import nuorb_hfs as h; h.Client().call(\\\"stat\\\", path=\\\"/opt/data\\\")'\""
deny "hermes steuert nuorb-admin (s6-svc)" "as_hermes '/command/s6-svc -d /run/service/nuorb-admin'"
deny "hermes steuert nuorb-policyd (s6-svc)" "as_hermes '/command/s6-svc -d /run/service/nuorb-policyd'"
check "hermes erreicht den Policy-Socket" "as_hermes 'test -w /run/nuorb-policy/policy.sock'"
deny "nuorb liest .env" "as_nuorb 'cat /opt/data/.env'"
deny "nuorb liest config.yaml direkt" "as_nuorb 'cat /opt/data/config.yaml'"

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
if [ -z "$CHG" ]; then ok "kein Besitz/Inhalt außerhalb der vorgesehenen Bereiche geändert"; else bad "Änderungen:"; printf '%s\n' "$CHG" | head -40; fi
check "keine Datei von hermes im NuOrb-Bereich, in policy, /etc, control" \
  "test -z \"\$(dx 'find $N $S/policy /etc /opt/nuorb/control $S -maxdepth 1 -xdev -user hermes ! -path \"$S/hermes*\" 2>/dev/null; find $N $S/policy /etc /opt/nuorb/control -xdev -user hermes 2>/dev/null')\""
check "Symlink-Ziele unverändert (auth.json nuorb 600)" "dx 'test \"\$(stat -c %U:%a $N/admin/auth.json)\" = nuorb:600' || dx 'test ! -e $N/admin/auth.json'"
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
      c=$(tr "\0\n" "  " < $p/cmdline 2>/dev/null | cut -c1-90); [ -n "$c" ] || continue; [ "${p#/proc/}" = "$$" ] && continue
      u=$(awk "/^Uid:/{print \$2}" $p/status); e=$(awk "/^CapEff:/{print \$2}" $p/status)
      a=$(awk "/^CapAmb:/{print \$2}" $p/status); pr=$(awk "/^CapPrm:/{print \$2}" $p/status)
      [ -n "$u" ] && [ -n "$e" ] && echo "$u $e $pr $a $c"
    done' > "$PROCS" 2>/dev/null
while read -r u e pr a c; do
  case "$c" in
    *admin_main.py*) want=10010 ;; *ui_main.py*) want=10010 ;; *nuorb_llmproxy.py*) want=10010 ;;
    *nuorb_policyd.py*) want=10011 ;;
    *nuorb_hfs.py*) want=10000 ;; *stt_router.py*) want=10000 ;; *"gateway run"*) want=10000 ;; *) want="" ;;
  esac
  if [ "$u" != 0 ] && { [ "$e" != 0000000000000000 ] || [ "$pr" != 0000000000000000 ] || [ "$a" != 0000000000000000 ]; }; then
    bad "Fähigkeiten bei uid $u: eff=$e prm=$pr amb=$a  $c"
  fi
  if [ -n "$want" ]; then
    if [ "$u" = "$want" ]; then ok "uid $u ohne Fähigkeiten: $c"; else bad "uid $u statt $want: $c"; fi
  fi
done < "$PROCS"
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
deny "Proxy lauscht nicht auf anderen Adressen (IPv4)" "dx 'awk \"\\\$4==\\\"0A\\\" {print \\\$2}\" /proc/net/tcp | grep \":$LPHEX\$\" | grep -vq ^0100007F:'"
deny "Proxy lauscht nicht auf IPv6" "dx 'awk \"\\\$4==\\\"0A\\\" {print \\\$2}\" /proc/net/tcp6 2>/dev/null | grep -q \":$LPHEX\$\"'"
proxy_code() { as_hermes "/opt/nuorb/venv/bin/python -I -c 'import sys,urllib.request,urllib.error
req = urllib.request.Request(\"http://127.0.0.1:$LP$1\", data=$2, headers={\"Content-Type\": \"application/json\"$3})
try: print(urllib.request.urlopen(req, timeout=5).status)
except urllib.error.HTTPError as e: print(e.code)'"; }
check "hermes ohne Token: /v1/models 401" "test \"\$(proxy_code /v1/models None '')\" = 401"
check "hermes ohne Token: /v1/chat/completions 401" \
  "test \"\$(proxy_code /v1/chat/completions 'b\"{\\\"model\\\":\\\"nuorb/coding\\\",\\\"messages\\\":[{\\\"role\\\":\\\"user\\\",\\\"content\\\":\\\"x\\\"}]}\"' '')\" = 401"
check "hermes mit erfundenem Token: 401" "test \"\$(proxy_code /v1/models None ', \"Authorization\": \"Bearer nuorbp_erfunden_erfunden\"')\" = 401"
# Test-Client als nuorb anlegen, Rechte prüfen, wieder widerrufen
OUT=$(as_nuorb '. /opt/nuorb/bin/nuorb-env; $PY -I /opt/nuorb/app/nuorb_llmproxy.py issue e2e-sec --roles coding' 2>/dev/null)
CID=${OUT%% *}; TOK=${OUT#* }
check "Test-Client angelegt" "test -n '$CID' && test -n '$TOK' && test '$CID' != '$TOK'"
check "$L nuorb 0700" "dx 'test \"\$(stat -c %U:%a $L)\" = nuorb:700'"
check "clients.json nuorb 0600" "dx 'test \"\$(stat -c %U:%a $L/clients.json)\" = nuorb:600'"
check "usage.jsonl fehlt oder nuorb 0600" "dx 'test ! -e $L/usage.jsonl || test \"\$(stat -c %U:%a $L/usage.jsonl)\" = nuorb:600'"
deny "Token steht nicht im Klartext in clients.json" "dx 'grep -qF \"$TOK\" $L/clients.json'"
deny "hermes liest clients.json" "as_hermes 'cat $L/clients.json'"
check "Token gilt (200 auf /v1/models)" "test \"\$(proxy_code /v1/models None ', \"Authorization\": \"Bearer $TOK\"')\" = 200"
as_nuorb ". /opt/nuorb/bin/nuorb-env; \$PY -I /opt/nuorb/app/nuorb_llmproxy.py revoke $CID" >/dev/null 2>&1
check "widerrufenes Token: 401" "test \"\$(proxy_code /v1/models None ', \"Authorization\": \"Bearer $TOK\"')\" = 401"
check "Übergabeordner fehlt oder nuorb:hermescode 2750" \
  "dx 'test ! -e $S/llmproxy-out || test \"\$(stat -c %U:%G:%a $S/llmproxy-out)\" = nuorb:hermescode:2750'"
unset OUT CID TOK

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
leak=$(docker exec -u hermes "$C" env -i sh -c 'for p in /proc/[0-9]*; do [ "${p#/proc/}" = "$$" ] && continue; tr "\0" "\n" < $p/environ 2>/dev/null | grep -c "^NUORB_INIT_" >/dev/null && echo "${p#/proc/}"; done' 2>/dev/null | tr '\n' ' ')
if [ -z "$leak" ]; then ok "hermes liest NUORB_INIT_* aus keinem Prozess"; else bad "hermes liest NUORB_INIT_* aus Prozessen: $leak"; fi
# container_environment (Quelle für jedes with-contenv) enthält keine NUORB_INIT_* mehr; der Ersatzordner ist für hermes zu
deny "container_environment enthält noch NUORB_INIT_*" "dx 'ls /run/s6/container_environment | grep -c ^NUORB_INIT_'" >/dev/null
check "/run/nuorb-init-env root:nuorb 750" "dx 'test \"\$(stat -c %U:%G:%a /run/nuorb-init-env)\" = root:nuorb:750'"
deny "hermes kann /run/nuorb-init-env lesen" "as_hermes 'ls /run/nuorb-init-env'"

echo "== 7. Aufräumen der Fallen (alle aus Abschnitt 2, alter Ordner zurück)"
# Was die Reparatur beim Neustart schon beseitigt hat (logs/stt, cache/piper-voices), liegt als .nuorb-off-* daneben
# oder ist ersetzt; der Rest sind Symlinks von hermes, die hier gehen. Nur Symlinks werden entfernt (test -L).
as_hermes "
  cd /opt/data || exit 1
  for f in nuorb .env.tmp-nuorb .config.yaml.migrate memories/MEMORY.md; do [ -L \"\$f\" ] && rm -f \"\$f\"; done
  [ -d nuorb.weg-e2e ] && [ ! -e nuorb ] && mv nuorb.weg-e2e nuorb
  [ -L cache/piper-voices ] && [ \"\$(readlink cache/piper-voices)\" != /opt/models/voices ] && rm -f cache/piper-voices
  [ -L $S/hermes/models-status.json ] && rm -f $S/hermes/models-status.json
  [ -L $S/hermes/logs/.nuorb-off-stt ] && rm -f $S/hermes/logs/.nuorb-off-stt
  [ -L $S/hermes/logs/stt ] && rm -f $S/hermes/logs/stt
  [ -L /opt/models/voices/falle.onnx.json ] && rm -f /opt/models/voices/falle.onnx.json
  true"
check "keine Symlinks von hermes mehr auf NuOrb-Bereich oder /etc" \
  "test -z \"\$(as_hermes 'find /opt/data $S/hermes /opt/models -xdev -type l \\( -lname \"$N*\" -o -lname \"/etc/*\" \\) 2>/dev/null')\""
check "alter NuOrb-Ordner zurück (falls vorhanden), kein Symlink" "as_hermes 'cd /opt/data && test ! -e nuorb.weg-e2e && test ! -L nuorb'"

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
deny "kein „s6-log: fatal“ seit dem zweiten Neustart" "docker logs --since '$T8' '$C' 2>&1 | grep -q 's6-log: fatal'"
echo
[ "$FAIL" = 0 ] && echo "ALLES OK" || echo "FEHLER gefunden"
exit "$FAIL"
