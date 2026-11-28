#!/usr/bin/env bash
set -euo pipefail

FIXTURE=$(cd "$(dirname "$0")" && pwd)
APP_ROOT=$(cd "$FIXTURE/../../.." && pwd)
LIBRARY=$(cd "$APP_ROOT/../../.." && pwd)
HELM=${HELM:?HELM must identify the checksum-verified pinned Helm binary}
HELM_ARCHIVE=${HELM_ARCHIVE:?HELM_ARCHIVE must identify the checksum-verified pinned Helm archive}
PYTHON=${PYTHON:-python3}

exec "$PYTHON" "$LIBRARY/scripts/generate-chart-lifecycle.py" \
  --root "$APP_ROOT" \
  --chart charts/hiroba-nonplugin-smoke \
  --helm "$HELM" \
  --helm-archive "$HELM_ARCHIVE" \
  --producer-fixture
