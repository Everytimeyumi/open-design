#!/bin/sh
# 导出可公开的源码快照，排除本地私有状态与生成物。
set -eu

if [ "$#" -lt 1 ] || [ "$#" -gt 2 ]; then
  echo "usage: $0 <source-dir> [destination-dir]" >&2
  exit 2
fi

SCRIPT_DIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
SOURCE="$(CDPATH= cd -- "$1" && pwd)"
DESTINATION="${2:-/tmp/opendesign-public-export}"

if [ -e "$DESTINATION" ]; then
  echo "public-release-export: destination already exists: $DESTINATION" >&2
  exit 1
fi
if [ ! -f "$SOURCE/README.md" ] || [ ! -f "$SOURCE/LICENSE" ] || [ ! -f "$SOURCE/NOTICE" ]; then
  echo "public-release-export: source must contain README.md, LICENSE and NOTICE" >&2
  exit 1
fi

mkdir -p "$(dirname -- "$DESTINATION")"

rsync -a \
  --include='web/scripts/opendesign-local-network-audit.mjs' \
  --exclude='.git/' \
  --exclude='.local/' \
  --exclude='.worktrees/' \
  --exclude='.playwright-mcp/' \
  --exclude='.playwright/' \
  --exclude='**/.playwright/' \
  --exclude='.superpowers/' \
  --exclude='.spec-workflow/' \
  --exclude='.serena/' \
  --exclude='.idea/' \
  --exclude='.vscode/' \
  --exclude='.cursor/' \
  --exclude='.env' \
  --exclude='.env.*' \
  --exclude='.settings-key' \
  --exclude='.DS_Store' \
  --exclude='._*' \
  --exclude='Thumbs.db' \
  --exclude='node_modules/' \
  --exclude='.venv/' \
  --exclude='__pycache__/' \
  --exclude='*.pyc' \
  --exclude='.pytest_cache/' \
  --exclude='.coverage' \
  --exclude='htmlcov/' \
  --exclude='dist/' \
  --exclude='build/' \
  --exclude='release/' \
  --exclude='artifacts/' \
  --exclude='test-evidence/' \
  --exclude='data/' \
  --exclude='reviews/' \
  --exclude='docs/refactor/' \
  --exclude='docs2/' \
  --exclude='*.log' \
  --exclude='*.db' \
  --exclude='*.db-shm' \
  --exclude='*.db-wal' \
  --exclude='*.sqlite' \
  --exclude='*.sqlite3' \
  --exclude='*.sqlite-*' \
  --exclude='*.dmg' \
  --exclude='*.opendesign-plugin' \
  --exclude='official-payment-*' \
  --exclude='*.tsbuildinfo' \
  --exclude='web/scripts/private-*' \
  "$SOURCE/" "$DESTINATION/"

if [ -f "$DESTINATION/scripts/audit-public-docs.sh" ]; then
  AUDIT_DOCS="$DESTINATION/scripts/audit-public-docs.sh"
else
  AUDIT_DOCS="$SCRIPT_DIR/audit-public-docs.sh"
fi
sh "$AUDIT_DOCS" "$DESTINATION"

echo "public-release-export: wrote $DESTINATION"