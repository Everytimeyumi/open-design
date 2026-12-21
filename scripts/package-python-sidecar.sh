#!/usr/bin/env bash

set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PY_DIR="$ROOT_DIR/backend-py"
OUT_DIR="${1:-$ROOT_DIR/build/python-runtime}"
TARGET_PYTHON="${PYTHON_VERSION:-3.12}"
HOST_OS="$(uname -s | tr '[:upper:]' '[:lower:]')"
HOST_ARCH="$(uname -m)"
case "$HOST_ARCH" in
  x86_64|amd64) HOST_ARCH="amd64" ;;
  arm64|aarch64) HOST_ARCH="arm64" ;;
esac
case "$HOST_OS" in
  mingw*|msys*|cygwin*) HOST_OS="windows" ;;
esac
HOST_TARGET="$HOST_OS-$HOST_ARCH"
TARGET="${OPENDESIGN_DIST_PLATFORM:-$HOST_TARGET}"
case "$TARGET" in
  darwin-arm64|darwin-amd64|linux-amd64|windows-amd64) ;;
  *) echo "Unsupported Python sidecar target: $TARGET" >&2; exit 2 ;;
esac

command -v uv >/dev/null || { echo "uv is required to package the Python sidecar" >&2; exit 1; }
case "$TARGET" in
  darwin-arm64) TARGET_TRIPLE="aarch64-apple-darwin" ;;
  darwin-amd64) TARGET_TRIPLE="x86_64-apple-darwin" ;;
  linux-amd64) TARGET_TRIPLE="x86_64-unknown-linux-gnu" ;;
  windows-amd64) TARGET_TRIPLE="x86_64-pc-windows-msvc" ;;
esac
mkdir -p "$(dirname "$OUT_DIR")"
STAGE="$(mktemp -d "${TMPDIR:-/tmp}/opendesign-python-runtime.XXXXXX")"
trap 'rm -rf "$STAGE"' EXIT

if [[ "$TARGET" == "$HOST_TARGET" ]]; then
  uv python install --install-dir "$STAGE/python" "$TARGET_PYTHON"
  if [[ "$TARGET" == windows-* ]]; then
    PYTHON_BIN="$(find "$STAGE/python" -type f -name python.exe | head -1)"
    [[ -n "$PYTHON_BIN" ]] || { echo "uv Python install did not provide python.exe" >&2; exit 1; }
    PYTHON_ROOT="$(dirname "$PYTHON_BIN")"
  else
    PYTHON_BIN="$(find "$STAGE/python" -type f \( -path '*/bin/python3' -o -path '*/bin/python3.*' -o -path '*/bin/python' \) | head -1)"
    [[ -n "$PYTHON_BIN" ]] || { echo "uv Python install did not provide a Python interpreter" >&2; exit 1; }
    PYTHON_ROOT="$(dirname "$(dirname "$PYTHON_BIN")")"
  fi
else
  # uv python install only resolves the host platform. Cross-building Windows uses the
  # same python-build-standalone archive uv would select on a native Windows runner.
  if [[ "$TARGET" != windows-amd64 ]]; then
    echo "Cross-platform Python runtime builds are supported for windows-amd64 (from macOS/Linux); build $TARGET natively" >&2
    exit 2
  fi
  command -v curl >/dev/null || { echo "curl is required to download the Windows Python runtime" >&2; exit 1; }
  command -v python3 >/dev/null || { echo "python3 is required to read uv Python metadata" >&2; exit 1; }
  PYTHON_URL="$(uv python list "$TARGET_PYTHON" --all-platforms --all-arches --only-downloads --output-format json | python3 -c '
import json, sys
items = json.load(sys.stdin)
match = next((item for item in items
              if item.get("implementation") == "cpython"
              and item.get("os") == "windows"
              and item.get("arch") == "x86_64"
              and item.get("variant") == "default"
              and str(item.get("version", "")).startswith("3.12.")), None)
if match and match.get("url"):
    print(match["url"])
')"
  [[ -n "$PYTHON_URL" ]] || { echo "Could not resolve a Windows CPython $TARGET_PYTHON download from uv" >&2; exit 1; }
  echo "Downloading Windows Python runtime: $PYTHON_URL"
  curl -fL --retry 3 --retry-delay 2 --max-time 600 -o "$STAGE/python-windows.tar.gz" "$PYTHON_URL"
  mkdir -p "$STAGE/python-extract"
  tar -xzf "$STAGE/python-windows.tar.gz" -C "$STAGE/python-extract"
  PYTHON_ROOT="$(find "$STAGE/python-extract" -mindepth 1 -maxdepth 1 -type d -name python | head -1)"
fi
[[ -n "$PYTHON_ROOT" ]] || { echo "Python runtime directory is empty" >&2; exit 1; }
uv export --project "$PY_DIR" --locked --no-dev --no-emit-project --format requirements-txt --output-file "$STAGE/requirements.txt"
uv pip install --python-platform "$TARGET_TRIPLE" --python-version "$TARGET_PYTHON" --target "$STAGE/site-packages" --requirement "$STAGE/requirements.txt"
uv build --wheel --out-dir "$STAGE/wheels" "$PY_DIR"

if [[ "$TARGET" == windows-* ]]; then
  PYTHON_BIN="$(find "$PYTHON_ROOT" -type f -name python.exe | head -1)"
else
  PYTHON_BIN="$PYTHON_ROOT/bin/python3"
  [[ -x "$PYTHON_BIN" ]] || PYTHON_BIN="$PYTHON_ROOT/bin/python"
fi
[[ -n "$PYTHON_BIN" ]] || { echo "uv did not provide a runnable target interpreter" >&2; exit 1; }
uv pip install --python-platform "$TARGET_TRIPLE" --python-version "$TARGET_PYTHON" --target "$STAGE/site-packages" --no-deps "$STAGE"/wheels/*.whl
# sidecar 通过 PYTHONPATH 加载 site-packages，Python 不会处理其中的 .pth；
# 用 sitecustomize 补一次 site.addsitedir，让 pywin32 等依赖注册额外路径与 DLL 目录。
cat > "$STAGE/site-packages/sitecustomize.py" <<'SITECUSTOMIZE'
"""Portable sidecar runtime: apply .pth files in this site-packages directory."""
import os
import site

site.addsitedir(os.path.dirname(os.path.abspath(__file__)))
SITECUSTOMIZE
if [[ "$TARGET" == "$HOST_TARGET" ]]; then
  PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$STAGE/site-packages${PYTHONPATH:+:$PYTHONPATH}" "$PYTHON_BIN" -c 'import agentscope, fastapi, opendesign_backend; print("sidecar imports ok")'
else
  # Target binaries cannot execute on this host; verify the wheel layout instead.
  for module in opendesign_backend agentscope fastapi pydantic pydantic_core httpx uvicorn cryptography structlog; do
    [[ -e "$STAGE/site-packages/$module" || -e "$STAGE/site-packages/$module.py" ]] \
      || { echo "Cross-built site-packages is missing $module" >&2; exit 1; }
  done
  find "$STAGE/site-packages" -maxdepth 3 -name '*.pyd' -print -quit | grep -q . \
    || { echo "Cross-built site-packages has no Windows extension modules (.pyd)" >&2; exit 1; }
  if find "$STAGE/site-packages" -name '*.so' -print -quit | grep -q .; then
    echo "Cross-built site-packages unexpectedly contains Unix shared libraries (.so)" >&2
    exit 1
  fi
  echo "Cross-built Windows site-packages layout verified (runtime imports require Windows)"
fi
find "$STAGE/site-packages" -type d -name __pycache__ -prune -exec rm -rf {} +
find "$STAGE/site-packages" -type f -name '*.pyc' -delete
find "$STAGE/site-packages/opendesign_backend/runtime" -maxdepth 1 -name 'schema_v*.sql' -print -quit | grep -q . \
  || { echo "Python wheel is missing runtime schema SQL assets" >&2; exit 1; }
find "$STAGE/site-packages/opendesign_backend/runtime/presets" -maxdepth 1 -name '*.json' -print -quit | grep -q . \
  || { echo "Python wheel is missing runtime preset assets" >&2; exit 1; }
find "$STAGE/site-packages/opendesign_backend/domains/assets" -maxdepth 1 -name 'builtin_skills.json' -print -quit | grep -q . \
  || { echo "Python wheel is missing builtin skill seed assets" >&2; exit 1; }
find "$STAGE/site-packages" -path '*/agentscope-*.dist-info/licenses/LICENSE' -print -quit | grep -q . \
  || { echo "Python sidecar is missing the AgentScope license text" >&2; exit 1; }

rm -rf "$OUT_DIR"
mkdir -p "$OUT_DIR/lib"
cp -R "$PYTHON_ROOT" "$OUT_DIR/python"
cp -R "$STAGE/site-packages" "$OUT_DIR/lib/site-packages"
# 后端 plugins/catalog.py 按 _repo_root()/plugin-packages 查找内置与官方插件清单，
# 打包后的 _repo_root() 就是 sidecar 根目录，缺了它 /api/plugins/catalog 会返回空。
cp -R "$ROOT_DIR/plugin-packages" "$OUT_DIR/plugin-packages"
find "$OUT_DIR" -type d -name __pycache__ -prune -exec rm -rf {} +
find "$OUT_DIR" -type f -name '*.pyc' -delete
cat > "$OUT_DIR/sidecar-python" <<'LAUNCHER'
#!/usr/bin/env bash
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
export PYTHONDONTWRITEBYTECODE=1
export PYTHONPATH="$ROOT/python/lib/python3.12:$ROOT/python/lib/python3.12/lib-dynload:$ROOT/lib/site-packages${PYTHONPATH:+:$PYTHONPATH}"
PYTHON="$ROOT/python/bin/python3"
[[ -x "$PYTHON" ]] || PYTHON="$ROOT/python/bin/python"
exec "$PYTHON" "$@"
LAUNCHER
cat > "$OUT_DIR/sidecar-python.cmd" <<'LAUNCHER'
@echo off
setlocal
set "PYTHONDONTWRITEBYTECODE=1"
set "ROOT=%~dp0"
set "PYTHONPATH=%ROOT%python\Lib;%ROOT%python\DLLs;%ROOT%lib\site-packages;%PYTHONPATH%"
"%ROOT%python\python.exe" %*
LAUNCHER
chmod 0755 "$OUT_DIR/sidecar-python"
echo "Packaged Python sidecar runtime at $OUT_DIR"
