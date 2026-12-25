#!/usr/bin/env bash
set -euo pipefail

source "$(dirname "${BASH_SOURCE[0]}")/e2e-common.sh"
e2e_init
e2e_prepare_data
e2e_configure_stack live "" \
  schematicai-live-vision.sqlite schematicai-live-vision

export SCHEMATICAI_E2E_REQUIRE_LIVE_VISION=1
export SCHEMATICAI_VISION_MODEL="${SCHEMATICAI_VISION_MODEL:-google/gemma-4-26b-a4b-it:free}"
export SCHEMATICAI_OPENROUTER_URL="https://openrouter.ai/api/v1/chat/completions"
export SCHEMATICAI_VISION_MAX_COST_PER_DOCUMENT_USD=0.015
export SCHEMATICAI_VISION_MAX_PROMPT_PRICE_PER_MILLION=0.25
export SCHEMATICAI_VISION_MAX_COMPLETION_PRICE_PER_MILLION=1.50
export SCHEMATICAI_VISION_MAX_INPUT_TOKENS_PER_PAGE=12000

trap 'status=$?; e2e_cleanup "$status" worker; exit "$status"' EXIT

"${E2E_COMPOSE[@]}" up -d db redis api worker web
e2e_wait_ready
"${E2E_COMPOSE[@]}" exec -T worker python -c 'import os; configured=bool(os.getenv("OPENROUTER_API_KEY")); print("OpenRouter key configured:", configured); raise SystemExit(0 if configured else 2)'

cd "$E2E_REPO_ROOT/frontend"
npx playwright test e2e/live-vision.spec.ts
