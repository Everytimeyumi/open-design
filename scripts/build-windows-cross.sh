#!/usr/bin/env bash
# 在 macOS / Linux 上交叉构建 Windows x64 安装包（未签名 NSIS）。
# 依赖：bun、uv、python3、curl、tar；不需要本机预装 Windows 或 Wine。
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

if [[ "$(uname -s)" == "MINGW"* || "$(uname -s)" == "MSYS"* || "$(uname -s)" == "CYGWIN"* ]]; then
  echo "This script is for macOS/Linux cross builds; on Windows use: bun run build && bunx electron-builder --win --x64 --publish never" >&2
  exit 2
fi

echo "[1/4] Building web frontend"
(
  cd web
  bun run build
)

echo "[2/4] Cross-building Windows Python sidecar runtime"
OPENDESIGN_DIST_PLATFORM=windows-amd64 bash scripts/package-python-sidecar.sh "$ROOT_DIR/build/python-runtime"

echo "[3/4] Building desktop shell"
(
  cd desktop
  bunx tsc --noEmit
  bunx esbuild src/main.ts --bundle --platform=node --format=esm --outfile=dist/main.js --external:electron --packages=external
  bunx esbuild preload/index.ts --bundle --platform=node --format=cjs --outfile=dist/preload.cjs --external:electron
)

echo "[4/4] Packaging Windows NSIS installer"
(
  cd desktop
  CSC_IDENTITY_AUTO_DISCOVERY=false \
  ELECTRON_MIRROR="${ELECTRON_MIRROR:-https://npmmirror.com/mirrors/electron/}" \
  ELECTRON_BUILDER_BINARIES_MIRROR="${ELECTRON_BUILDER_BINARIES_MIRROR:-https://npmmirror.com/mirrors/electron-builder-binaries/}" \
  bunx electron-builder --win --x64 --publish never
)

VERSION="$(tr -d '[:space:]' < "$ROOT_DIR/VERSION")"
VERSION="${VERSION#v}"
echo "Built: $ROOT_DIR/desktop/release/openDesign-${VERSION}-x64.exe"
ls -lh "$ROOT_DIR/desktop/release/"openDesign-*-x64.exe