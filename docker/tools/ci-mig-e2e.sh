#!/usr/bin/env bash
# Migrationstests 0.7.7 -> 0.7.8 in der CI (GitHub Actions, Job "migration" in tests.yml) und lokal:
# neues Image bauen (nuorb:test), altes Image 0.7.7 holen, Mock-LLM und Wetter-Mock starten, dann
# tools/mig-e2e.sh (echter Altbestand, Rollback) und tools/mig-fake-e2e.sh (gefälschter Altordner).
#   docker/tools/ci-mig-e2e.sh        (aus der Repo-Wurzel oder aus docker/)
# Braucht Docker mit Compose v2, Python 3, Git mit dem Tag v0.7.7 (compose-Dateien von 0.7.7) und docker/.env.test.
# Nur Testobjekte (Projekt nuorb-mig, Volumes nuorb-mig*, nuorb-test_models). NUORB_CI_MIG_BUILD=0: Image nicht bauen.
set -Eeuo pipefail
cd "$(dirname "$0")/.."
OLD=${OLD:-ghcr.io/anarki-lnx/nuorb:0.7.7}
export OLD NEW=${NEW:-nuorb:test}
mkdir -p .work
cleanup() {
  local rc=$?
  [ -n "${MOCK:-}" ] && kill "$MOCK" 2>/dev/null
  [ -n "${WMOCK:-}" ] && kill "$WMOCK" 2>/dev/null
  exit "$rc"
}
trap cleanup EXIT
python3 tools/mock-llm.py 18434 > .work/ci-mig-mock.log 2>&1 & MOCK=$!
python3 tools/mock-weather.py 18440 > .work/ci-mig-weather.log 2>&1 & WMOCK=$!
if [ "${NUORB_CI_MIG_BUILD:-1}" = 1 ]; then
  docker build -t "$NEW" --build-arg NUORB_BUILD="${NUORB_BUILD:-ci}" .
fi
docker image inspect "$OLD" >/dev/null 2>&1 || docker pull "$OLD"
git rev-parse -q --verify "v0.7.7^{commit}" >/dev/null || git fetch --depth=1 origin tag v0.7.7
F=0
echo "== Migration echter Altbestand (mig-e2e.sh)"
bash tools/mig-e2e.sh || F=$((F + 1))
echo "== Migration gefälschter Altordner (mig-fake-e2e.sh)"
bash tools/mig-fake-e2e.sh || F=$((F + 1))
[ "$F" = 0 ] || { echo "Migrationstests: $F Skript(e) mit Fehlern"; exit 1; }
echo "Migrationstests bestanden."
