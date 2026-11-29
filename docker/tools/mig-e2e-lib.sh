# shellcheck shell=bash
# Gemeinsame Teile der Migrationstests 0.7.7 -> 0.7.8 (mig-e2e.sh, mig-fake-e2e.sh). Nur zum Einbinden (source).
# Fasst ausschließlich Testobjekte an: Compose-Projekt nuorb-mig, Volumes ${MIG_VOL}_data/_state/_ollama (MIG_VOL
# beginnt mit nuorb-mig), dazu das Modell-Volume der Tests nuorb-test_models (nur lesen/ergänzen, spart den Download).
# Container werden nur gestoppt (down OHNE -v), die Testvolumes bleiben zur Ansicht liegen.
# Voraussetzungen wie tools/ci-e2e.sh: docker/.env.test, Docker mit Compose v2, Python 3, curl. Neues Image (NEW,
# Standard nuorb:test, z. B. aus ci-e2e.sh) und altes Image (OLD, Standard ghcr.io/anarki-lnx/nuorb:0.7.7) lokal.
# Die compose-Dateien von 0.7.7 kommen aus Git (NUORB_MIG_OLD_REF, sonst Tag v0.7.7) oder aus NUORB_MIG_OLD_DIR.
set -Eeuo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."      # docker/
: "${MIG_VOL:?MIG_VOL fehlt}"
case "$MIG_VOL" in nuorb-mig*) ;; *) echo "MIG_VOL muss mit nuorb-mig beginnen" >&2; exit 2;; esac
MIG_PROJECT=nuorb-mig
MIG_MODELS=nuorb-test_models
OLD=${OLD:-ghcr.io/anarki-lnx/nuorb:0.7.7}; NEW=${NEW:-nuorb:test}
[ -f .env.test ] || { echo "docker/.env.test fehlt (wie bei tools/ci-e2e.sh)" >&2; exit 2; }
FAILS=0
ok()   { echo "OK   $*"; }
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
  data:
    name: ${MIG_VOL}_data
  models:
    name: $MIG_MODELS
  ollama:
    name: ${MIG_VOL}_ollama
EOF
cat > "$MIG_WORK/new-vol.yaml" <<EOF
services:
  nuorb:
    container_name: nuorb-test
    image: $NEW
    pull_policy: never
    build: !reset null
volumes:
  data:
    name: ${MIG_VOL}_data
  models:
    name: $MIG_MODELS
  state:
    name: ${MIG_VOL}_state
  ollama:
    name: ${MIG_VOL}_ollama
EOF
OLDC=(docker compose -p "$MIG_PROJECT" -f "$O/compose.yaml" -f "$O/compose.test.yaml" -f "$O/vol.yaml" --env-file "$O/.env.test")
NEWC=(docker compose -p "$MIG_PROJECT" -f compose.yaml -f compose.test.yaml -f "$MIG_WORK/new-vol.yaml" --env-file .env.test)
mig_cleanup() {
  "${NEWC[@]}" down >/dev/null 2>&1 || true
  "${OLDC[@]}" down >/dev/null 2>&1 || true
  rm -f "$MIG_WORK/pw" "$MIG_TOKEN" "$MIG_WORK/token-old"
  echo "Arbeitsordner: $MIG_WORK (Testvolumes ${MIG_VOL}_* bleiben, löschen: docker volume rm ${MIG_VOL}_data ${MIG_VOL}_state ${MIG_VOL}_ollama)"
}
trap mig_cleanup EXIT
mig_reset_volumes() {   # nur die Testvolumes dieses Laufs
  docker volume rm "${MIG_VOL}_data" "${MIG_VOL}_state" "${MIG_VOL}_ollama" >/dev/null 2>&1 || true
}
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
mig_finish() {
  echo; [ "$FAILS" = 0 ] && echo "Alle Prüfungen bestanden ($1)." || echo "$FAILS Prüfung(en) fehlgeschlagen ($1)."
  exit "$FAILS"
}
