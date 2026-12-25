#!/usr/bin/env bash
set -euo pipefail

source "$(dirname "${BASH_SOURCE[0]}")/e2e-common.sh"
e2e_init
e2e_prepare_data
e2e_configure_stack e2e scripts/compose.e2e.yaml \
  schematicai-e2e-stub.sqlite schematicai-e2e-stub

trap 'status=$?; e2e_cleanup "$status" worker vision_stub; exit "$status"' EXIT

"${E2E_COMPOSE[@]}" up -d db redis api worker web vision_stub
e2e_wait_ready

cd "$E2E_REPO_ROOT/frontend"
npx playwright test --workers=1 e2e/real-data.spec.ts
npx playwright test --workers=1 e2e/provider-stub.spec.ts
npx playwright test --workers=1 e2e/pressure-batch.spec.ts
