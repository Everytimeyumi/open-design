#!/usr/bin/env bash
# 一键启动 Web 开发环境（macOS / Linux）：启动 Python 后端 + Vite 前端，并自动配置好本机联调环境变量。
# 等价于: bun scripts/dev-web-start.mjs
set -euo pipefail
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
command -v bun >/dev/null 2>&1 || { echo "未找到 bun，请先安装 Bun：https://bun.sh" >&2; exit 1; }
exec bun "$ROOT_DIR/scripts/dev-web-start.mjs" "$@"