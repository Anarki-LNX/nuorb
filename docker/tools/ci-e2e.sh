#!/usr/bin/env bash
# End-to-End-Test in der CI (GitHub Actions) und lokal: Image bauen, Testcontainer mit compose.test.yaml und dem
# Mock-LLM starten, e2e-test.py laufen lassen, danach alles stoppen und die Testvolumes löschen.
#   docker/tools/ci-e2e.sh            (aus der Repo-Wurzel oder aus docker/)
# Braucht Docker mit Compose v2 und Python 3. Lädt beim ersten Start die Sprachmodelle (~530 MB).
set -Eeuo pipefail
cd "$(dirname "$0")/.."
P=nuorb-ci
C=(docker compose -p "$P" -f compose.yaml -f compose.test.yaml)
mkdir -p .work
cleanup() {
  local rc=$?
  [ "$rc" = 0 ] || "${C[@]}" logs --tail 80 nuorb 2>/dev/null | tail -80 || true
  [ -n "${MOCK:-}" ] && kill "$MOCK" 2>/dev/null
  [ -n "${WMOCK:-}" ] && kill "$WMOCK" 2>/dev/null
  if [ "${NUORB_CI_KEEP_VOLUMES:-0}" = 1 ]; then "${C[@]}" down >/dev/null 2>&1 || true   # lokal: Modelle behalten
  else "${C[@]}" down -v >/dev/null 2>&1 || true; fi
  exit "$rc"
}
trap cleanup EXIT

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
  docker exec nuorb-test cat /opt/nuorb-state/hermes/models-status.json 2>/dev/null | grep -c '"state": *"ready"' >/dev/null && break
  sleep 2
done
CODE=$(docker exec nuorb-test cat /opt/nuorb-state/nuorb/admin/setup-code.txt | tr -d '[:space:]')
PW=$(python3 -c 'import secrets; print("Ci-" + secrets.token_urlsafe(18))')
E2E_PASSWORD="$PW" python3 tools/e2e-test.py --ui https://127.0.0.1:19443 --admin https://127.0.0.1:19444 --setup-code "$CODE"
# Wetter nur gegen den lokalen Wetter-Mock (keine echten Abfragen)
E2E_PASSWORD="$PW" python3 tools/weather-e2e.py --ui https://127.0.0.1:19443 --admin https://127.0.0.1:19444
# Laufzeitprüfungen v0.7.8 gegen denselben Testcontainer (nach dem e2e, beide starten ihn neu: Dateirechte zweimal,
# Policy Abschnitt 9 zweimal; zusammen etwa 5 bis 10 Minuten). Abschalten: NUORB_CI_SEC=0
if [ "${NUORB_CI_SEC:-1}" = 1 ]; then
  SECF=0
  echo "== Laufzeitprüfung Dateirechte (sec-e2e-files.sh)"
  bash tools/sec-e2e-files.sh nuorb-test || SECF=$((SECF + 1))
  echo "== Laufzeitprüfung Werkzeuggrenzen und Policy (sec-e2e-policy.sh)"
  bash tools/sec-e2e-policy.sh nuorb-test || SECF=$((SECF + 1))
  [ "$SECF" = 0 ] || { echo "Laufzeitprüfungen: $SECF Skript(e) mit Fehlern"; exit 1; }
fi
