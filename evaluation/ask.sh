#!/usr/bin/env bash
# Runs ask_score.py against a throwaway PostgreSQL, from the repository root with the agent image built:
#   bash evaluation/ask.sh score      no network, no key: replays Gemini's saved replies
#   bash evaluation/ask.sh record     needs GEMINI_API_KEY in the environment
set -euo pipefail
export MSYS_NO_PATHCONV=1  # Git Bash on Windows would rewrite the container paths
network=none
[ "${1:-}" = record ] && network=bridge
database=$(docker run -d --rm --network "$network" -e POSTGRES_HOST_AUTH_METHOD=trust postgres:17-alpine)
trap 'docker rm -f "$database" > /dev/null' EXIT
for _ in $(seq 30); do docker exec "$database" pg_isready -q -h 127.0.0.1 && break; sleep 1; done

docker run --rm --network "container:$database" -e GEMINI_API_KEY -e PYTHONPATH=/app -v "$PWD/evaluation:/evaluation" \
  -v "$PWD/backend/Agent/tests:/app/tests:ro" -v "$PWD/backend/configs:/app/configs:ro" \
  -v "$PWD/backend/Database/supabase/setup.sql:/setup.sql:ro" -v "$PWD/frontend/src/demo/recording.json:/recording.json:ro" \
  aiinvoiceauditor/agent:1.0 python -W ignore /evaluation/ask_score.py "$@"
