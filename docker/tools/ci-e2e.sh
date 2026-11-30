#!/usr/bin/env bash
# End-to-End-Test in der CI (GitHub Actions) und lokal: Image bauen, Testcontainer mit compose.test.yaml und dem
# Mock-LLM starten, e2e-test.py laufen lassen, danach alles stoppen und die Volumes dieses Laufs löschen.
#   docker/tools/ci-e2e.sh            (aus der Repo-Wurzel oder aus docker/)
# Braucht Docker mit Compose v2 und Python 3. Lädt bei jedem Lauf die Sprachmodelle (~530 MB).
# Projekt, Container und Volumes heißen nuorb-ci-<lauf>, nuorb-test_* wird nie benutzt (Review 3d Z2, ci-volumes.sh).
# NUORB_CI_KEEP_VOLUMES=1: die Volumes dieses Laufs behalten (die Namen stehen am Ende in der Ausgabe).
set -Eeuo pipefail
cd "$(dirname "$0")/.."
# shellcheck source=ci-volumes.sh
. tools/ci-volumes.sh
# shellcheck source=ci-ergebnis.sh
. tools/ci-ergebnis.sh
LAUF=$(cv_lauf)
P=nuorb-ci-$LAUF      # Projekt, Container und Anfang der Volume-Namen
VOLS=("${P}_data" "${P}_models" "${P}_state" "${P}_ollama")
mkdir -p .work
W=$(mktemp -d "$PWD/.work/ci-e2e.XXXXXX")
cat > "$W/lauf.yaml" <<EOF
services:
  nuorb:
    container_name: $P
volumes:
  data: {name: ${P}_data, external: true}
  models: {name: ${P}_models, external: true}
  state: {name: ${P}_state, external: true}
  ollama: {name: ${P}_ollama, external: true}
EOF
C=(docker compose -p "$P" -f compose.yaml -f compose.test.yaml -f "$W/lauf.yaml")
CONFIG=$("${C[@]}" config --format json) || { echo "ABBRUCH: Compose-Konfiguration nicht lesbar" >&2; exit 97; }
cv_nur "${VOLS[@]}" <<< "$CONFIG" || exit 97
cv_frei "$P" "$P" "${VOLS[@]}" || exit 97
cv_ports 18434 18440 19443 19444 19642 19178 19650 || exit 97
# Erst ab hier gibt es etwas aufzuräumen
cleanup() {
  local rc=$?
  trap '' INT TERM HUP
  [ "$rc" = 0 ] || "${C[@]}" logs --tail 80 nuorb 2>/dev/null | tail -80 || true
  if [ -n "${MOCK:-}" ]; then kill "$MOCK" 2>/dev/null || true; fi
  if [ -n "${WMOCK:-}" ]; then kill "$WMOCK" 2>/dev/null || true; fi
  "${C[@]}" down >/dev/null 2>&1 || true     # ohne -v, die Volumes sind external und werden einzeln gelöscht
  if [ "${NUORB_CI_KEEP_VOLUMES:-0}" = 1 ]; then echo "Volumes dieses Laufs bleiben: ${CV_OWN[*]:-keine}"
  else cv_loeschen "$LAUF" || echo "Nicht alle Volumes dieses Laufs gelöscht" >&2; fi
  rm -rf -- "$W"
  exit "$rc"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
trap 'exit 129' HUP
cv_anlegen "$LAUF" "${VOLS[@]}" || exit 97

python3 tools/mock-llm.py 18434 > .work/ci-mock.log 2>&1 & MOCK=$!
python3 tools/mock-weather.py 18440 > .work/ci-weather.log 2>&1 & WMOCK=$!
# Image direkt mit docker build bauen: Neuere Compose-Versionen bauen sonst über buildx bake, und das verlangt
# für "network: host" aus compose.test.yaml eine eigene Freigabe. Das Ergebnis ist dasselbe Image.
docker build -t nuorb:test --build-arg NUORB_BUILD="${NUORB_BUILD:-ci}" .
"${C[@]}" up -d --no-build
echo "Warte auf den Container"
for _ in $(seq 1 180); do
  curl -sk -o /dev/null -w '%{http_code}' https://127.0.0.1:19444/api/auth/state 2>/dev/null | grep -c 200 >/dev/null && break
  sleep 2
done
# Modelle laden beim ersten Start; e2e-test.py prüft Sprache, also warten bis sie da sind
for _ in $(seq 1 300); do
  docker exec "$P" cat /opt/nuorb-state/hermes/models-status.json 2>/dev/null | grep -c '"state": *"ready"' >/dev/null && break
  sleep 2
done
CODE=$(docker exec "$P" cat /opt/nuorb-state/nuorb/admin/setup-code.txt | tr -d '[:space:]')
PW=$(python3 -c 'import secrets; print("Ci-" + secrets.token_urlsafe(18))')
E2E_PASSWORD="$PW" python3 tools/e2e-test.py --ui https://127.0.0.1:19443 --admin https://127.0.0.1:19444 --setup-code "$CODE"
# Wetter nur gegen den lokalen Wetter-Mock (keine echten Abfragen)
E2E_PASSWORD="$PW" python3 tools/weather-e2e.py --container "$P" --ui https://127.0.0.1:19443 --admin https://127.0.0.1:19444
# Laufzeitprüfungen v0.7.8 gegen denselben Testcontainer (nach dem e2e, beide starten ihn neu: Dateirechte zweimal,
# Policy Abschnitt 9 zweimal; zusammen etwa 5 bis 10 Minuten). Abschalten: NUORB_CI_SEC=0
if [ "${NUORB_CI_SEC:-1}" = 1 ]; then
  # Exit 96 heißt UNVOLLSTÄNDIG (siehe sec-e2e-lib.sh). Ohne Sandbox-Overlay ist das hier der Normalfall, aber nur mit den
  # Auslassungen aus ci-ergebnis.sh. Alles andere außer einem vollständigen Ergebnis ist ein Fehler.
  SECF=0; SECU=0
  for t in sec-e2e-files.sh sec-e2e-policy.sh; do   # Dateirechte, dann Werkzeuggrenzen und Policy
    echo "== Laufzeitprüfung $t"
    set +e
    bash "tools/$t" "$P" 2>&1 | tee "$W/$t.log"
    rc=${PIPESTATUS[0]}
    set -e
    erg=0; er_pruefe "$t" "$rc" "$W/$t.log" || erg=$?
    case "$erg" in
      0) ;;
      96) SECU=$((SECU + 1)) ;;
      *) SECF=$((SECF + 1)) ;;
    esac
  done
  [ "$SECF" = 0 ] || { echo "Laufzeitprüfungen: $SECF Skript(e) mit Fehlern"; exit 1; }
  if [ "$SECU" = 0 ]; then echo "Laufzeitprüfungen: ALLES OK"
  else echo "Laufzeitprüfungen: TEILWEISE (UNVOLLSTÄNDIG, $SECU Skript(e) mit erlaubten Auslassungen), keine Fehler"; fi
elif [ "${NUORB_E2E_RELEASE:-0}" = 1 ]; then
  echo "FEHLER: NUORB_CI_SEC=0 lässt die Laufzeitprüfungen aus, das geht beim Release-Nachweis nicht"; exit 1
else echo "${GITHUB_ACTIONS:+::warning::}Laufzeitprüfungen ausgelassen (NUORB_CI_SEC=0), kein Nachweis"; fi
