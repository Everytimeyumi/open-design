#!/usr/bin/env bash

set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

for tool in node bun python3 git; do
  if ! command -v "$tool" >/dev/null 2>&1; then
    echo "$tool is required for the Electron local release gate" >&2
    exit 1
  fi
done

echo "Checking local network audit syntax"
node --check "$ROOT_DIR/web/scripts/opendesign-local-network-audit.mjs"

echo "Checking Electron installer fixtures"
python3 -m py_compile \
  "$ROOT_DIR/scripts/package-desktop-installer.py" \
  "$ROOT_DIR/scripts/smoke-desktop-installer.py" \
  "$ROOT_DIR/scripts/update_release.py"
python3 -m unittest -v "$ROOT_DIR/scripts/test_update_release.py"
python3 -m unittest discover -v -s "$ROOT_DIR/scripts" -p 'test_smoke_desktop_installer.py'

echo "Checking Electron shell contracts"
(
  cd "$ROOT_DIR/desktop"
  bun test test/
  bun run typecheck
)

echo "Checking local frontend contracts"
(
  cd "$ROOT_DIR/web"
  bun test test/local-generation-pipeline.test.ts test/local-task-events.test.ts test/local-project-library.test.ts
  bun run build
)

echo "Checking default release size budget"
node "$ROOT_DIR/scripts/report-opendesign-release-size.mjs" "$ROOT_DIR/web/dist"

echo "Checking repository diff"
git -C "$ROOT_DIR" diff --check

source_kib="$(du -sk "$ROOT_DIR/desktop/src" "$ROOT_DIR/backend-py/src" "$ROOT_DIR/web/src" | awk '{total += $1} END {print total}')"
echo "Local metrics: electron_source_kib=$source_kib"

echo "openDesign Electron local release gate passed"
