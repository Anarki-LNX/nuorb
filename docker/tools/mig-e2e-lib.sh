# shellcheck shell=bash
# Gemeinsame Teile der Migrationstests 0.7.7 -> 0.7.8 (mig-e2e.sh, mig-fake-e2e.sh). Nur zum Einbinden (source).
# Fasst ausschließlich eigene Testobjekte an (Review 3d Z2, ci-volumes.sh): Projekt und Volumes heißen
# nuorb-mig…-<lauf>. Gibt es einen Namen oder einen Container nuorb-test schon, bricht der Test vorher ab.
# NUORB_MIG_MODELS=<Volume>: vorhandenes Modell-Volume benutzen (spart den Download, wird nur ergänzt, nie gelöscht),
# z. B. NUORB_MIG_MODELS=nuorb-test_models. Ohne Angabe bekommt jeder Lauf ein eigenes.
# Am Ende werden die Container gestoppt (down OHNE -v) und die selbst angelegten Volumes gelöscht. Nach einem Fehler
# oder mit NUORB_MIG_KEEP_VOLUMES=1 bleiben sie zur Ansicht liegen.
# Voraussetzungen wie tools/ci-e2e.sh: docker/.env.test, Docker mit Compose v2, Python 3, curl. Neues Image (NEW,
# Standard nuorb:test, z. B. aus ci-e2e.sh) und altes Image (OLD, Standard ghcr.io/anarki-lnx/nuorb:0.7.7) lokal.
# Die compose-Dateien von 0.7.7 kommen aus Git (NUORB_MIG_OLD_REF, sonst Tag v0.7.7) oder aus NUORB_MIG_OLD_DIR.
set -Eeuo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."      # docker/
: "${MIG_VOL:?MIG_VOL fehlt}"
case "$MIG_VOL" in nuorb-mig*) ;; *) echo "MIG_VOL muss mit nuorb-mig beginnen" >&2; exit 2;; esac
# shellcheck source=ci-volumes.sh
. tools/ci-volumes.sh
MIG_LAUF=$(cv_lauf)
MIG_PROJECT=nuorb-mig-$MIG_LAUF
MIG_VOL=$MIG_VOL-$MIG_LAUF
MIG_NEW=("${MIG_VOL}_data" "${MIG_VOL}_state" "${MIG_VOL}_ollama")   # legt dieser Lauf an
MIG_MODELS=${NUORB_MIG_MODELS:-${MIG_VOL}_models}
OLD=${OLD:-ghcr.io/anarki-lnx/nuorb:0.7.7}; NEW=${NEW:-nuorb:test}
[ -f .env.test ] || { echo "docker/.env.test fehlt (wie bei tools/ci-e2e.sh)" >&2; exit 2; }
# shellcheck source=ci-ergebnis.sh
. tools/ci-ergebnis.sh
FAILS=0; SKIPS=0; MIG_DONE=0
ok()  { echo "OK   $*"; }
fail() { echo "FAIL $*"; FAILS=$((FAILS + 1)); }
info() { echo "INFO $*"; }

# Arbeitsordner (0700): compose-Dateien von 0.7.7, Passwort, Token, Protokolle. Passwort und Token werden am Ende
# gelöscht; den Ordner control/ legt der Container als root an, er bleibt liegen.
mkdir -p .work
MIG_WORK=$(mktemp -d "$PWD/.work/mig-e2e.XXXXXX")
chmod 0700 "$MIG_WORK"
export MIG_TOKEN="$MIG_WORK/token"
O=$MIG_WORK/old
mkdir "$O"
if [ -n "${NUORB_MIG_OLD_DIR:-}" ]; then
  cp "$NUORB_MIG_OLD_DIR/compose.yaml" "$NUORB_MIG_OLD_DIR/compose.test.yaml" "$O/"
else
  got=""
  for ref in ${NUORB_MIG_OLD_REF:-} v0.7.7 829d923; do   # 829d923: Stand v0.7.7 im Arbeits-Repo des Maintainers
    if git show "$ref:./compose.yaml" > "$O/compose.yaml" 2>/dev/null \
       && git show "$ref:./compose.test.yaml" > "$O/compose.test.yaml" 2>/dev/null; then got=$ref; break; fi
  done
  [ -n "$got" ] || { echo "compose-Dateien von 0.7.7 nicht gefunden (NUORB_MIG_OLD_REF oder NUORB_MIG_OLD_DIR)" >&2; exit 2; }
  echo "compose von 0.7.7 aus $got"
fi
cp .env.test "$O/.env.test"     # compose.test.yaml von 0.7.7 liest env_file .env.test neben sich
cat > "$O/vol.yaml" <<EOF
services:
  nuorb:
    image: $OLD
    pull_policy: never
    build: !reset null
volumes:
  data: {name: "${MIG_VOL}_data", external: true}
  models: {name: "$MIG_MODELS", external: true}
  ollama: {name: "${MIG_VOL}_ollama", external: true}
EOF
cat > "$MIG_WORK/new-vol.yaml" <<EOF
services:
  nuorb:
    container_name: nuorb-test
    image: $NEW
    pull_policy: never
    build: !reset null
volumes:
  data: {name: "${MIG_VOL}_data", external: true}
  models: {name: "$MIG_MODELS", external: true}
  state: {name: "${MIG_VOL}_state", external: true}
  ollama: {name: "${MIG_VOL}_ollama", external: true}
EOF
OLDC=(docker compose -p "$MIG_PROJECT" -f "$O/compose.yaml" -f "$O/compose.test.yaml" -f "$O/vol.yaml" --env-file "$O/.env.test")
NEWC=(docker compose -p "$MIG_PROJECT" -f compose.yaml -f compose.test.yaml -f "$MIG_WORK/new-vol.yaml" --env-file .env.test)
# Alles prüfen, bevor etwas entsteht und bevor der trap gesetzt ist
for mig_c in OLDC NEWC; do
  declare -n mig_dc=$mig_c
  MIG_CONFIG=$("${mig_dc[@]}" config --format json) || { echo "ABBRUCH: Compose-Konfiguration nicht lesbar" >&2; exit 97; }
  cv_nur "${MIG_NEW[@]}" "$MIG_MODELS" <<< "$MIG_CONFIG" || exit 97
done
unset -n mig_dc
if [ -n "${NUORB_MIG_MODELS:-}" ]; then   # nur Test-Volumes, nie das Modell-Volume einer Installation
  case "$MIG_MODELS" in nuorb-test_models|nuorb-mig*_models) ;;
    *) echo "ABBRUCH: NUORB_MIG_MODELS muss nuorb-test_models oder nuorb-mig…_models sein" >&2; exit 97 ;; esac
  docker volume inspect "$MIG_MODELS" >/dev/null 2>&1 || { echo "ABBRUCH: Volume $MIG_MODELS gibt es nicht" >&2; exit 97; }
else MIG_NEW+=("$MIG_MODELS"); fi
cv_frei "$MIG_PROJECT" nuorb-test "${MIG_NEW[@]}" || exit 97
cv_ports 19443 19444 19642 19178 || exit 97
mig_cleanup() {
  local rc=$?
  trap '' INT TERM HUP
  "${NEWC[@]}" down >/dev/null 2>&1 || true
  "${OLDC[@]}" down >/dev/null 2>&1 || true
  rm -f "$MIG_WORK/pw" "$MIG_TOKEN" "$MIG_WORK/token-old"
  echo "Arbeitsordner: $MIG_WORK"
  if [ "$rc" = 0 ] && [ "$MIG_DONE" != 1 ]; then   # Exit 0 nur über mig_finish
    echo "FAIL ohne Ergebnis beendet (Skript abgeschnitten?), das ist kein Nachweis" >&2; rc=1
  fi
  case "${NUORB_MIG_KEEP_VOLUMES:-0}$rc" in
    00|096) cv_loeschen "$MIG_LAUF" || echo "Nicht alle Volumes dieses Laufs gelöscht" >&2 ;;
    *) echo "Volumes dieses Laufs bleiben (löschen: docker volume rm ${CV_OWN[*]:-})" ;;
  esac
  exit "$rc"
}
trap mig_cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
trap 'exit 129' HUP
cv_anlegen "$MIG_LAUF" "${MIG_NEW[@]}" || exit 97
wait_up() {
  for _ in $(seq 1 150); do
    curl -sk -o /dev/null -w '%{http_code}' https://127.0.0.1:19444/api/auth/state 2>/dev/null | grep -c 200 >/dev/null && return 0
    sleep 2
  done; return 1
}
wait_healthy() {
  for _ in $(seq 1 90); do
    [ "$(docker inspect -f '{{.State.Health.Status}}' nuorb-test 2>/dev/null)" = healthy ] && return 0; sleep 2
  done; return 1
}
# shellcheck disable=SC2034  # gelesen von mig-e2e.sh und mig-fake-e2e.sh (source)
EMPTY_HASH=e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855
ca_hash() { { curl -skf https://127.0.0.1:19443/nuorb-ca.crt 2>/dev/null || true; } | sha256sum | cut -d' ' -f1; }
login_code() {   # HTTP-Status der Admin-Anmeldung mit Passwort $1
  curl -sk -o /dev/null -w '%{http_code}' -H 'Content-Type: application/json' -H 'X-NuOrb: 1' \
    -d "{\"password\":\"$1\"}" https://127.0.0.1:19444/api/auth/login
}
setup_admin() {   # Ersteinrichtung mit Code $1 und Passwort $2, gibt den HTTP-Status aus
  curl -sk -o /dev/null -w '%{http_code}' -H 'Content-Type: application/json' -H 'X-NuOrb: 1' \
    -d "{\"code\":\"$1\",\"password\":\"$2\"}" https://127.0.0.1:19444/api/auth/setup
}
new_password() { python3 -c 'import secrets, sys; print(sys.argv[1] + "-" + secrets.token_urlsafe(18))' "$1"; }
old_setup_code() {   # Setup-Code von 0.7.7
  local f c
  for f in /opt/data/nuorb/admin/setup-code.txt /opt/data/nuorb/setup-code.txt; do
    c=$(docker exec nuorb-test cat "$f" 2>/dev/null | tr -d '[:space:]' || true)
    [ -n "$c" ] && { echo "$c"; return 0; }
  done; return 1
}
layout_get() {   # Feld $1 aus /opt/nuorb-state/.layout (JSON) als Text
  docker exec -u root nuorb-test cat /opt/nuorb-state/.layout 2>/dev/null | python3 -c \
    'import json,sys; v=json.load(sys.stdin).get(sys.argv[1]); print(v if isinstance(v,str) else json.dumps(v))' "$1"
}
mig_py() { python3 tools/mig-e2e.py "$@"; }
# sec-e2e-files.sh prüft den Prozess stt_router.py. Den startet start-stt erst nach dem Modell-Download (~530 MB bei
# leerem Modell-Volume). /health antwortet erst, wenn er das Modell geladen hat. „ready“ in models-status.json und der
# Healthcheck des Containers sagen darüber nichts. Höchstens MIG_STT_SEC Sekunden, auch wenn eine Abfrage hängt.
MIG_STT_SEC=600   # wie beim Warten auf die Modelle in ci-e2e.sh
stt_probe() {   # gibt BEREIT aus, sonst den Grund. pgrep sucht die ganze Befehlszeile aus start-stt: Ein Teil davon
  # stünde auch in der Befehlszeile dieser Abfrage, und sie fände sich selbst
  timeout -k 2 "$1" docker exec -u hermes nuorb-test sh -c '
    pgrep -u hermes -f "^/opt/nuorb/venv/bin/python -I /opt/nuorb/stt/stt_router\.py$" >/dev/null || { echo "Prozess stt_router.py fehlt"; exit; }
    case "$(curl -fs --noproxy "*" -m 5 "http://127.0.0.1:${STT_ROUTER_PORT:-8178}/health")" in
      *"\"ok\": true"*) echo BEREIT ;; *) echo "stt_router.py läuft, /health antwortet nicht" ;; esac' 2>/dev/null
}
wait_stt() {   # 0: bereit. Sonst 1 nach Ablauf der Zeit, der letzte Grund steht in STT_INFO
  local end=$((SECONDS + MIG_STT_SEC)) left
  while left=$((end - SECONDS)); [ "$left" -gt 0 ]; do
    [ "$left" -le 15 ] || left=15
    STT_INFO=$(stt_probe "$left") || STT_INFO="keine Antwort aus dem Container"
    [ "$STT_INFO" != BEREIT ] || return 0
    sleep 2
  done
  STT_INFO="${STT_INFO:-keine Antwort aus dem Container}; Modelle: $(timeout -k 2 10 docker exec -u hermes nuorb-test \
    cat /opt/nuorb-state/hermes/models-status.json 2>/dev/null | tr '\n' ' ' | head -c 300 || true)"
  return 1
}
sec_failed() {   # sec_failed SKRIPT LOG: fehlgeschlagene Einzelprüfungen mit Abschnitt, sonst die letzten Zeilen.
  # Jede Zeile beginnt mit festem Text, damit GitHub keine davon als Befehl (::…) liest.
  awk -v s="$1" '/^== /{a = substr($0, 4)}
    /^ *(FEHLER|FAIL|KONFLIKT) /{sub(/^ *(FEHLER|FAIL) +/, ""); print "  fehlgeschlagen: " s " [" a "] " $0; n++}
    END {exit !n}' "$2" || tail -n 15 -- "$2" | while IFS= read -r l; do echo "  Ende von $1: $l"; done
}
sec_check() {   # sec_check SKRIPT LOG: Exit 96 (UNVOLLSTÄNDIG, z. B. ohne Overlay) ist weder bestanden noch ein FAIL
  local rc=0 erg=0
  if ! wait_stt; then
    fail "$1 nach Migration: NICHT AUSGEFÜHRT, Spracherkennung nach $MIG_STT_SEC s nicht bereit ($STT_INFO)"
    return 0
  fi
  bash "tools/$1" nuorb-test > "$2" 2>&1 || rc=$?
  er_pruefe "$1" "$rc" "$2" || erg=$?
  case "$erg" in
    0) ok "$1 nach Migration" ;;
    96) echo "SKIP $1 nach Migration: keine Fehler, aber unvollständig (siehe $2)"; SKIPS=$((SKIPS + 1)) ;;
    *) fail "$1 nach Migration: Exit $rc (siehe $2)"
       sec_failed "$1" "$2" ;;
  esac
}
mig_finish() {   # Exit wie sec-e2e-lib.sh: 0 bestanden, 1..95 Zahl der FAIL, 96 UNVOLLSTÄNDIG
  MIG_DONE=1
  echo
  if [ "$FAILS" != 0 ]; then
    echo "$FAILS Prüfung(en) fehlgeschlagen, $SKIPS unvollständig ($1)."
    [ "$FAILS" -le 95 ] || exit 95
    exit "$FAILS"
  elif [ "$SKIPS" != 0 ]; then
    echo "UNVOLLSTÄNDIG ($1): keine Fehler, aber $SKIPS Prüfung(en) mit SKIP. Kein vollständiger Nachweis."
    exit 96
  fi
  echo "Alle Prüfungen bestanden ($1)."
  exit 0
}
