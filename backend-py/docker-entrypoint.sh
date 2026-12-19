#!/bin/sh
set -eu
if [ -z "${CANVAS_BUILD_VERSION:-}" ] && [ -f /app/VERSION ]; then
  CANVAS_BUILD_VERSION=$(tr -d '[:space:]' < /app/VERSION)
  export CANVAS_BUILD_VERSION
fi
exec opendesign-backend "$@"
