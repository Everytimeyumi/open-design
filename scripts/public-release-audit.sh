#!/bin/sh
# 公开导出树审计：检查缺失根文件、禁止入库路径、文档规则、凭据与私有基础设施引用。
set -eu

ROOT="${1:-$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)}"
SCRIPT_DIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
cd "$ROOT"

FAIL=0

emit_failure() {
  printf '%s\n' "$*" >&2
  FAIL=1
}

for required in README.md LICENSE NOTICE; do
  if [ ! -f "$required" ]; then
    emit_failure "public-release-audit: missing required root file: $required"
  fi
done

forbidden="$(find . \( -path './.git' -o -path './.git/*' \) -prune -o -type f \( \
  -name '.env' -o \( -name '.env.*' ! -name '.env.example' \) \
  -o -name '.settings-key' \
  -o -name '*.pyc' -o -name '*.db' -o -name '*.db-shm' -o -name '*.db-wal' \
  -o -name '*.sqlite' -o -name '*.sqlite3' -o -name '*.sqlite-*' \
  -o -name '*.dmg' -o -name '*.opendesign-plugin' -o -name '.DS_Store' \
  -o -path './.local/*' -o -path './data/*' -o -path './artifacts/*' -o -path './test-evidence/*' \
  -o -path './node_modules/*' -o -path '*/node_modules/*' -o -path '*/__pycache__/*' \
  -o -path '*/.venv/*' -o -path '*/.pytest_cache/*' -o -path './.worktrees/*' \
  -o -path '*/.playwright/*' -o -path '*/.playwright-mcp/*' \
  -o -path './desktop/dist/*' -o -path './web/dist/*' \
  \) -print | sed 's#^\./##' | sort || true)"
if [ -n "$forbidden" ]; then
  printf '%s\n' "$forbidden" >&2
  emit_failure "public-release-audit: forbidden files found in public tree"
fi

# 凭据扫描（G1 严格模式，支持非 git 导出树）。
if [ -f "$SCRIPT_DIR/audit-secrets.mjs" ] && command -v node >/dev/null 2>&1; then
  if ! OPENDESIGN_GATE_MODE=strict node "$SCRIPT_DIR/audit-secrets.mjs" "$ROOT"; then
    emit_failure "public-release-audit: secret scan failed"
  fi
else
  emit_failure "public-release-audit: audit-secrets.mjs or node is unavailable"
fi

# 个人绝对路径与私有基础设施标识扫描。
path_pattern='/Use[r]s/[A-Za-z0-9._-]+/|[A-Za-z]:\\Use[r]s\\'
private_pattern="OPENDESIGN_CNB_TRIGGER_""TOKEN|opendesign-components-1481187""348|r2\\.cloudflarestorage\\.com"
leaks="$(find . -type f \
  ! -path './.git/*' \
  ! -path './scripts/public-release-audit.sh' \
  ! -path './scripts/audit-public-docs.sh' \
  -print0 | xargs -0 grep -EnIH -E "$path_pattern|$private_pattern" 2>/dev/null || true)"
if [ -n "$leaks" ]; then
  printf '%s\n' "$leaks" | sed -E 's/^([^:]+:[0-9]+):.*$/\1/' >&2
  emit_failure "public-release-audit: personal paths or private infrastructure references found"
fi

if [ -f "$SCRIPT_DIR/audit-public-docs.sh" ]; then
  if ! sh "$SCRIPT_DIR/audit-public-docs.sh" "$ROOT"; then
    emit_failure "public-release-audit: public documentation audit failed"
  fi
fi

if [ "$FAIL" -ne 0 ]; then
  echo "public-release-audit: FAILED" >&2
  exit 1
fi

echo "public-release-audit: passed"