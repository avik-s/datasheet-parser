#!/usr/bin/env bash
set -euo pipefail

project_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$project_root"

docker compose up -d --build --wait
echo "Datasheet Parser is available at http://localhost:3000"
