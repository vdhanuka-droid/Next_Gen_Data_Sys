#!/usr/bin/env bash
# Reproduce the pinned environment: tau2-bench v2.0.0 in vendor/, uv-managed venv.
set -euo pipefail
cd "$(dirname "$0")/.."
COMMIT=$(python3 -c 'import json;print(json.load(open("config/pinned.json"))["upstream"]["commit"])')
if [ ! -d vendor/tau2-bench/.git ]; then
  git clone https://github.com/sierra-research/tau2-bench.git vendor/tau2-bench
fi
git -C vendor/tau2-bench fetch --tags --quiet
git -C vendor/tau2-bench checkout --quiet "$COMMIT"
test "$(git -C vendor/tau2-bench rev-parse HEAD)" = "$COMMIT"
(cd vendor/tau2-bench && UV_FROZEN=1 uv sync --extra dev)
vendor/tau2-bench/.venv/bin/python -m pytest -q -p no:cacheprovider tests
echo "OK: tau2-bench at $COMMIT; pilot tests pass."
