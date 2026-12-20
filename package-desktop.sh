#!/usr/bin/env bash
# 一键打包桌面端（macOS / Linux）：Web 构建 + Python sidecar + Electron 编译 + 安装包。
# 用法: ./package-desktop.sh [--installer | --dir]
set -euo pipefail
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
command -v bun >/dev/null 2>&1 || { echo "未找到 bun，请先安装 Bun：https://bun.sh" >&2; exit 1; }
exec bun "$ROOT_DIR/scripts/package-desktop.mjs" "$@"