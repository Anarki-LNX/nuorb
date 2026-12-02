#!/usr/bin/env bash
# Decides whether a CI run has to check the product (product=true) or only documentation changed (product=false).
# Only a push to a branch or a pull request can be "documentation only". Every other event (tags, docker.yml, runs
# started by hand, workflow_call from a release) always checks the product. Any doubt also means product=true:
# a missing or unknown base commit, an empty file list, or a single changed file outside the documentation paths.
set -uo pipefail
DOC_RE='^([^/]+\.md|docs/.+|website/.+|\.github/ISSUE_TEMPLATE/.+|(nixos|voice)/.+\.md)$'
ZERO=0000000000000000000000000000000000000000
product=true range=""
# Called by another workflow (docker.yml before a publication): always everything, whatever the event is.
case "${WORKFLOW_REF:-}" in
  */.github/workflows/tests.yml@*) ;;
  *) echo "Called by ${WORKFLOW_REF:-an unknown workflow}: always checking the product"; EVENT=called ;;
esac
case "${EVENT:-}" in
  push)
    case "${REF:-}" in
      refs/heads/*) [ -n "${BEFORE:-}" ] && [ "$BEFORE" != "$ZERO" ] && range="$BEFORE $HEAD" ;;
    esac ;;
  pull_request)
    [ -n "${BASE:-}" ] && [ -n "${PR_HEAD:-}" ] && range="$BASE $PR_HEAD" ;;
esac
if [ -n "$range" ]; then
  # shellcheck disable=SC2086  # two commit IDs on purpose
  if files=$(git diff --name-only $range 2>/dev/null) && [ -n "$files" ]; then
    echo "Changed files:"; printf '  %s\n' $files
    if ! printf '%s\n' "$files" | grep -qvE "$DOC_RE"; then product=false; fi
  else
    echo "No usable file list, checking the product"
  fi
else
  echo "Event ${EVENT:-?} on ${REF:-?}: always checking the product"
fi
echo "product=$product"
echo "product=$product" >> "${GITHUB_OUTPUT:-/dev/null}"
