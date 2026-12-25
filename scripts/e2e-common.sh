#!/usr/bin/env bash

e2e_init() {
  E2E_REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
  cd "$E2E_REPO_ROOT"
  E2E_PYTHON="${SCHEMATICAI_E2E_PYTHON:-$E2E_REPO_ROOT/.venv/bin/python}"
  if [[ ! -x "$E2E_PYTHON" ]]; then
    E2E_PYTHON=python3
  fi
}

e2e_prepare_data() {
  "$E2E_PYTHON" scripts/fetch_benchmark_data.py
  "$E2E_PYTHON" scripts/validate_benchmark_dataset.py
  "$E2E_PYTHON" scripts/prepare_scan_fixture.py
}

e2e_configure_stack() {
  local name="$1"
  local overlay="${2:-}"
  local budget_filename="$3"
  local budget_id="$4"

  E2E_PROJECT="schematicai-e2e-${name}-$$"
  read -r SCHEMATICAI_API_HOST_PORT SCHEMATICAI_WEB_HOST_PORT < <("$E2E_PYTHON" -c 'import socket
ports=[]
for _ in range(2):
 sock=socket.socket(); sock.bind(("127.0.0.1", 0)); ports.append(sock.getsockname()[1]); sock.close()
print(*ports)')
  export SCHEMATICAI_API_HOST_PORT SCHEMATICAI_WEB_HOST_PORT
  export E2E_BASE_URL="http://127.0.0.1:$SCHEMATICAI_WEB_HOST_PORT"
  export SCHEMATICAI_VISION_MAX_PAGES=2
  export SCHEMATICAI_RUN_BUDGET_FILENAME="$budget_filename"
  export SCHEMATICAI_RUN_BUDGET_ID="$budget_id"
  export SCHEMATICAI_RUN_BUDGET_USD=1.75

  if [[ -n "$overlay" ]]; then
    E2E_COMPOSE=(docker compose -f compose.yaml -f "$overlay" -p "$E2E_PROJECT")
  else
    E2E_COMPOSE=(docker compose -p "$E2E_PROJECT")
  fi
}

e2e_wait_ready() {
  "$E2E_PYTHON" - "$SCHEMATICAI_API_HOST_PORT" "$SCHEMATICAI_WEB_HOST_PORT" <<'PY'
import sys
import time
import urllib.error
import urllib.request

api = f"http://127.0.0.1:{sys.argv[1]}/health/ready"
web = f"http://127.0.0.1:{sys.argv[2]}/"
deadline = time.monotonic() + 240
while time.monotonic() < deadline:
    try:
        with urllib.request.urlopen(api, timeout=3), urllib.request.urlopen(web, timeout=3):
            print("API and web are ready")
            break
    except (OSError, urllib.error.URLError):
        time.sleep(3)
else:
    raise SystemExit("E2E stack did not become ready within 240 seconds")
PY
}

e2e_cleanup() {
  local status="$1"
  shift
  if [[ "$status" -ne 0 ]]; then
    (cd "$E2E_REPO_ROOT" && "${E2E_COMPOSE[@]}" logs --no-color --tail=80 "$@" >&2) || true
  fi
  (cd "$E2E_REPO_ROOT" && "${E2E_COMPOSE[@]}" down --volumes --remove-orphans >/dev/null) || true
}
