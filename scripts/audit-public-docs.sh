#!/bin/sh
# 公共文档审计：阻止内部会话标识、个人绝对路径、凭据形态与私有基础设施标识进入公开文档。
set -eu

ROOT="${1:-$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)}"
cd "$ROOT"

LIST="$(mktemp "${TMPDIR:-/tmp}/opendesign-public-docs.XXXXXX")"
trap 'rm -f "$LIST"' EXIT HUP INT TERM

find . -maxdepth 1 -type f \( -name '*.md' -o -name '*.mdx' -o -name '*.txt' \) -print >> "$LIST"
if [ -d docs ]; then
  find docs -type f \( -name '*.md' -o -name '*.mdx' -o -name '*.txt' -o -name '*.html' \) \
    ! -path 'docs/refactor/*' -print >> "$LIST"
fi

if [ ! -s "$LIST" ]; then
  echo "audit-public-docs: no public documentation files to scan."
  exit 0
fi

pattern='sess_[A-Za-z0-9]{8,}|/Use[r]s/[A-Za-z0-9._-]+/|[A-Za-z]:\\Use[r]s\\|-----BEGIN [A-Z ]*PRIVATE KEY-----|AKIA[0-9A-Z]{16}|sk-[A-Za-z0-9_-]{16,}|Bearer [A-Za-z0-9+/_.=-]{32,}'
# 拼接私有标识，避免审计脚本自身被扫描命中。
private_pattern="OPENDESIGN_CNB_TRIGGER_""TOKEN|opendesign-components-1481187""348|r2\\.cloudflarestorage\\.com|myqcloud\\.com"

matches=""
while IFS= read -r file; do
  [ -n "$file" ] || continue
  found="$(grep -EnIH -E "$pattern|$private_pattern" "$file" || true)"
  if [ -n "$found" ]; then
    matches="${matches}${found}
"
  fi
done < "$LIST"

count="$(wc -l < "$LIST" | tr -d ' ')"
if [ -n "$matches" ]; then
  echo "audit-public-docs: forbidden internal patterns in public documentation" >&2
  printf '%s' "$matches" | sed -E 's/^([^:]+:[0-9]+):.*$/\1/' >&2
  exit 1
fi

echo "audit-public-docs: passed (${count} files)."