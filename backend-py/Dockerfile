# syntax=docker/dockerfile:1.7

# openDesign Python 后端（FastAPI）容器镜像。
FROM python:3.12-slim-bookworm

COPY --from=ghcr.io/astral-sh/uv:0.13.9 /uv /uvx /bin/

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates tzdata wget ffmpeg fontconfig fonts-noto-cjk \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --system app \
    && useradd --system --gid app --home-dir /app --shell /usr/sbin/nologin app

ENV UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    PYTHONUNBUFFERED=1 \
    PATH=/opt/venv/bin:$PATH

WORKDIR /app/backend-py
COPY backend-py/pyproject.toml backend-py/uv.lock backend-py/README.md ./
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --no-dev --no-install-project
COPY backend-py/src ./src
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --no-dev

COPY backend-py/docker-entrypoint.sh /usr/local/bin/opendesign-entrypoint
COPY VERSION /app/VERSION
RUN chmod 0755 /usr/local/bin/opendesign-entrypoint \
    && mkdir -p /data \
    && chown -R app:app /data /app

# 构建参数由 publish-images.yml 传入；本地 compose 无参数时由入口脚本读 /app/VERSION。
ARG BUILD_VERSION
ARG BUILD_COMMIT=unknown
ARG BUILD_TIME=unknown
LABEL org.opencontainers.image.revision="${BUILD_COMMIT}" \
      org.opencontainers.image.created="${BUILD_TIME}"
# 容器内默认只监听回环；Compose 设置 CANVAS_BACKEND_ADDR=:8080 供 web 反代。
ENV CANVAS_BUILD_VERSION=${BUILD_VERSION} \
    CANVAS_PROFILE=server \
    CANVAS_BACKEND_ADDR=127.0.0.1:8080 \
    CANVAS_BACKEND_DATA_DIR=/data

USER app
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=3s --start-period=20s --retries=3 \
    CMD wget -qO- http://127.0.0.1:8080/api/health/ready >/dev/null || exit 1
CMD ["/usr/local/bin/opendesign-entrypoint"]
