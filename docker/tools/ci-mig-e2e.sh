#!/usr/bin/env bash
# Migrationstests 0.7.7 -> 0.7.8 in der CI (GitHub Actions, Job "migration" in tests.yml) und lokal:
# neues Image bauen (nuorb:test), altes Image 0.7.7 holen, Mock-LLM und Wetter-Mock starten, dann
# tools/mig-e2e.sh (echter Altbestand, Rollback) und tools/mig-fake-e2e.sh (gefälschter Altordner).
#   docker/tools/ci-mig-e2e.sh        (aus der Repo-Wurzel oder aus docker/)
# Braucht Docker mit Compose v2, Python 3, Git mit dem Tag v0.7.7 (compose-Dateien von 0.7.7) und docker/.env.test.
# Nur eigene Testobjekte mit Laufkennung (Review 3d Z2, ci-volumes.sh). Beide Tests teilen sich ein Modell-Volume dieses
# Laufs, außer NUORB_MIG_MODELS nennt ein vorhandenes. NUORB_CI_MIG_BUILD=0: Image nicht bauen.
set -Eeuo pipefail
cd "$(dirname "$0")/.."
OLD=${OLD:-ghcr.io/anarki-lnx/nuorb:0.7.7}
export OLD NEW=${NEW:-nuorb:test}
mkdir -p .work
# shellcheck source=ci-volumes.sh
. tools/ci-volumes.sh
LAUF=$(cv_lauf)
NEU=()
[ -n "${NUORB_MIG_MODELS:-}" ] || NEU=("nuorb-mig-${LAUF}_models")
cv_frei "nuorb-mig-$LAUF" nuorb-test ${NEU[@]+"${NEU[@]}"} || exit 97
cv_ports 18434 18440 19443 19444 19642 19178 || exit 97
cleanup() {
  local rc=$?
  trap '' INT TERM HUP
  if [ -n "${MOCK:-}" ]; then kill "$MOCK" 2>/dev/null || true; fi
  if [ -n "${WMOCK:-}" ]; then kill "$WMOCK" 2>/dev/null || true; fi
  cv_loeschen "$LAUF" || echo "Modell-Volume dieses Laufs nicht gelöscht" >&2
  exit "$rc"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
trap 'exit 129' HUP
if [ "${#NEU[@]}" != 0 ]; then
  cv_anlegen "$LAUF" "${NEU[@]}" || exit 97
  export NUORB_MIG_MODELS=${NEU[0]}
fi
python3 tools/mock-llm.py 18434 > .work/ci-mig-mock.log 2>&1 & MOCK=$!
python3 tools/mock-weather.py 18440 > .work/ci-mig-weather.log 2>&1 & WMOCK=$!
if [ "${NUORB_CI_MIG_BUILD:-1}" = 1 ]; then
  docker build -t "$NEW" --build-arg NUORB_BUILD="${NUORB_BUILD:-ci}" .
fi
docker image inspect "$OLD" >/dev/null 2>&1 || docker pull "$OLD"
git rev-parse -q --verify "v0.7.7^{commit}" >/dev/null || git fetch --depth=1 origin tag v0.7.7
F=0; U=0
for t in mig-e2e.sh mig-fake-e2e.sh; do   # echter Altbestand, danach gefälschter Altordner
  echo "== Migration: $t"
  rc=0; bash "tools/$t" || rc=$?
  case "$rc" in
    0) ;;
    # Welche Auslassungen erlaubt sind, hat sec_check schon geprüft (ci-ergebnis.sh)
    96) if [ "${NUORB_E2E_RELEASE:-0}" = 1 ]; then
          F=$((F + 1)); echo "FEHLER: $t ist UNVOLLSTÄNDIG, für den Release-Nachweis reicht das nicht"
        else
          U=$((U + 1))
          echo "${GITHUB_ACTIONS:+::warning::}TEILWEISE (UNVOLLSTÄNDIG): $t ohne Fehler, aber mit SKIP. Kein vollständiger Nachweis."
        fi ;;
    *) F=$((F + 1)); echo "FEHLER: $t endete mit $rc" ;;
  esac
done
[ "$F" = 0 ] || { echo "Migrationstests: $F Skript(e) mit Fehlern"; exit 1; }
if [ "$U" = 0 ]; then echo "Migrationstests bestanden."
else echo "Migrationstests: UNVOLLSTÄNDIG ($U Skript(e) mit SKIP), keine Fehler."; fi
