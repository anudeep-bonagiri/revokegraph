#!/usr/bin/env bash
# One-time Diagrid Catalyst setup for durable mode. Safe to re-run.
#   npm run durable:setup            (project name defaults to graph-hack)
#   PROJECT=my-team npm run durable:setup
set -euo pipefail
PROJECT="${PROJECT:-graph-hack}"
AGENT="${AGENT_NAME:-graph-sre-agent}"

command -v diagrid >/dev/null || {
  echo "Diagrid CLI not found. Install it: https://docs.diagrid.io/catalyst/references/cli-reference/intro"; exit 1; }

diagrid whoami >/dev/null 2>&1 || diagrid login

if diagrid project get "$PROJECT" >/dev/null 2>&1; then
  echo "✓ project $PROJECT exists"; diagrid project use "$PROJECT"
else
  diagrid project create "$PROJECT" --deploy-managed-kv --wait --use
fi

if diagrid agent get "$AGENT" >/dev/null 2>&1; then
  echo "✓ agent $AGENT exists"
else
  diagrid agent create "$AGENT" --wait
fi

echo
echo "Ready. Now run:  npm run durable:ask"
