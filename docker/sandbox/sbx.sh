#!/usr/bin/env bash
# Kurzbefehl für den Testaufbau nuorb-sbx (compose.sbx-test.yaml): sandbox/sbx.sh <compose-Argumente>
# z. B. sandbox/sbx.sh config -q · sandbox/sbx.sh up -d · sandbox/sbx.sh down (nie -v)
set -euo pipefail
cd "$(dirname "$0")/.."
export NUORB_SANDBOX_PREFIX=nuorb-sbx
exec docker compose -p nuorb-sbx -f compose.yaml -f compose.test.yaml \
  -f sandbox/compose.sandbox.yaml -f sandbox/compose.sbx-test.yaml "$@"
