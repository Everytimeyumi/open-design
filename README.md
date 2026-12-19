# openDesign

openDesign 是一个**本地优先**的 AI 影视与短剧创作工作台，面向剧本、分镜、画布、素材、生成任务与后期处理的完整创作流程。项目由 Web 前端、Python 后端、Electron 桌面壳、插件 SDK 与大量模型供应商插件组成，尽量把工程数据与密钥保存在用户本机。

<!-- 截图占位：待维护者补充首页与画布截图，勿编造。 -->

## 架构概览

| 目录 | 说明 |
| --- | --- |
| `web/` | React 19 + Vite + TypeScript 前端，使用 Bun 管理依赖；开发服务器默认监听 `3000`，将 `/api` 代理到后端 |
| `backend-py/` | Python 3.12+ 后端，FastAPI + AgentScope，由 `uv` 管理依赖；提供 REST/SSE API、Agent Runtime、插件加载与本地数据存储 |
| `desktop/` | Electron 桌面壳，启动 Python sidecar，使用 `electron-builder` 打包 macOS/Windows/Linux 产物 |
| `plugin-packages/` | 模型供应商插件源码（73 个 `manifest.json` 声明式协议插件 + 4 个 `package.json` 代码插件）及插件目录生成脚本 |
| `packages/plugin-sdk/` | 插件开发 TypeScript 类型与辅助函数 |
| `plugins/` | 宿主接入包（`opendesign-skills`、`deepseek-harness`） |
| `tools/depth-capture/` | 深度采集工具 |
| `fixtures/` | 测试与契约夹具数据 |
| `scripts/` | 审计、构建、打包与发布辅助脚本 |
| `docs/` | 文档站点内容；提供插件开发文档 `docs/content/docs/plugins/plugin-development.mdx` 与桌面端/Windows 构建说明 `docs/desktop-and-windows.md` |
| `assets/` | 品牌与原型素材（是否公开待维护者确认） |

数据流概览：`web` 通过 HTTP/SSE 调用 `backend-py`；`backend-py` 读写 `CANVAS_BACKEND_DATA_DIR` 指向的本地数据目录，并通过插件协议调用上游模型服务；`desktop` 负责窗口、原生能力、自动更新与 sidecar 生命周期。

## 环境要求

- **Bun**：安装与运行 Web/桌面依赖（`web/package.json` 指定 `bun@1.3.9`，Docker 镜像使用 `oven/bun:1.3.13`）
- **Node.js 20+**：运行 `scripts/*.mjs` 审计/构建辅助脚本、TypeScript CLI 与部分测试
- **Python 3.12+**：后端与 `tools/depth-capture`（`backend-py/.python-version` 为 `3.12`）
- **uv**：Python 依赖同步与运行（Docker 镜像使用 `uv 0.13.9`）
- **Docker**（可选）：通过 Compose 启动前后端
- 其他：桌面端打包需要平台原生构建工具；完整媒体资源构建需要相应平台的 FFmpeg 工具链

## 启动方式

### 1. Web 开发模式

先启动后端（默认监听 `127.0.0.1:8080`）：

```bash
cd backend-py
uv sync --frozen
OPENDESIGN_UI_BOOTSTRAP=1 OPENDESIGN_ALLOWED_ORIGINS=http://localhost:3000,http://127.0.0.1:3000 uv run opendesign-backend
```

`OPENDESIGN_UI_BOOTSTRAP=1` 用于本机 Web 开发时显式放行内置创作助手的 UI 会话签发，`OPENDESIGN_ALLOWED_ORIGINS` 放行 Vite 开发服务器的同源校验；不设置时助手接口会返回 403。

再启动前端开发服务器（默认 `http://localhost:3000`）：

```bash
cd web
bun install --frozen-lockfile
VITE_OWNER_TOKEN="$(cat "$HOME/Library/Application Support/openDesign/agent_owner_token")" bun run dev
```

如果后端不在默认地址，可通过 `VITE_API_PROXY_TARGET` 指定开发代理目标。`VITE_OWNER_TOKEN` 必须与后端数据目录里的 `agent_owner_token` 一致，否则画布保存和生成结果回写会被 `/api/ops` 以 403 拒绝（Linux/Windows 的数据目录路径以实际后端数据目录为准）。

### 2. 本地全栈 / Docker Compose

仓库当前未包含 `dev-local.sh`；可直接使用仓库内的 Compose 配置。

开发热更新模式（后端挂载源码，Web 运行 Vite dev）：

```bash
mkdir -p .local/project-workbench-debug .local/cache/uv .local/cache/backend-venv
docker compose -f docker-compose.dev.yml up
```

本地镜像模式：

```bash
docker compose -f docker-compose.local.yml up --build
```

默认访问 `http://localhost:3000`。Compose 只把后端端口绑定到 `127.0.0.1`，不要把无启动令牌的服务端 profile 暴露到公网。

### 3. 桌面端构建

```bash
cd web && bun install --frozen-lockfile && bun run build
cd ../desktop && bun install --frozen-lockfile
bun run build
bun run pack   # 生成未打包目录
# 或 bun run dist 生成当前平台安装包
```

`desktop` 的 `prepare:resources` 会构建 Web 产物并调用 `scripts/package-python-sidecar.sh` 打包 Python sidecar（需要 `uv` 与 Python 3.12）。桌面端产物与 `desktop/dist/`、`build/`、`desktop/release/` 均不进入源码仓库。

**Windows 安装包**：

- 原生 Windows（推荐正式发布）在 Windows x64 + Git Bash 环境执行：`cd desktop && bun run build && bunx electron-builder --win --x64 --publish never`，产物为 `desktop/release/openDesign-<version>-x64.exe`。
- 在 macOS / Linux 上可直接运行交叉构建脚本：`bash scripts/build-windows-cross.sh`。脚本会构建 Web、用 `uv` 交叉准备 Windows Python sidecar 运行时并调用 `electron-builder` 生成未签名 NSIS 安装包。
- 也可使用 `.github/workflows/desktop-installers.yml` 的 `windows-x64` 任务在 Windows CI 上构建。
- 安装包未内置 ffmpeg/ffprobe；需要视频截帧/转码时请在目标机器安装 ffmpeg 并加入 `PATH`，或设置 `OPENDESIGN_FFMPEG_PATH` / `CANVAS_FFMPEG_PATH`。

更完整的步骤、镜像与验证边界见 [docs/desktop-and-windows.md](docs/desktop-and-windows.md)。

### 4. 桌面端与 Web 端的关系

- **配置共享**：桌面端与 Web 开发后端默认使用同一个本地数据目录（macOS 为 `~/Library/Application Support/openDesign`，Windows 为 `%APPDATA%\openDesign`），共用 `open_ai_canvas.db` 与加密的 `local-model-config.json`。因此一端保存的模型配置，另一端会直接读到；桌面端不内置免配置模型。
- **端口不冲突**：Web 开发后端默认 `127.0.0.1:8080`、Vite 默认 `3000`；桌面端 sidecar 每次启动申请随机回环端口，窗口使用 `opendesign://app/`，不会被 Web 占用端口。
- **同时运行**：同一个数据目录有实例锁，Web 后端与桌面端不能同时打开同一目录；需要同时运行时，给其中一方指定独立数据目录（`CANVAS_BACKEND_DATA_DIR=<目录>` 或 `openDesign --data-dir <目录>`），两端配置与数据将彼此独立。
- **桌面回环通道提示**：若出现“本机回环端口直连受阻，已切换至窗口内同源通道”，说明桌面端直连探测失败并降级为同源轮询。当前版本已修复启动探测缺少 `X-Desktop-Token` / `X-Opendesign-Instance-Nonce` 导致误报 403、以及 `opendesign://app` 回环直连缺少 CORS 预检响应的问题；仍出现时请检查防火墙/安全软件或导出诊断包。详见 [docs/desktop-and-windows.md](docs/desktop-and-windows.md)。

<!-- 截图占位：待维护者补充桌面端界面截图，勿编造。 -->

## 环境变量

下表只列变量名与用途，不包含任何值。请把本地配置放在被忽略的 `.env` 或 shell 环境中，不要提交。

| 变量名 | 用途 |
| --- | --- |
| `CANVAS_PROFILE` | 后端运行 profile（例如本地或 `server` 模式） |
| `CANVAS_BACKEND_ADDR` | 后端监听地址（容器内通常由 Compose 注入） |
| `CANVAS_BACKEND_DATA_DIR` | 后端本地数据目录 |
| `CANVAS_WORKER_CONCURRENCY` | 后台任务 worker 并发数 |
| `CANVAS_ALLOW_PRIVATE_UPSTREAMS` | 是否允许访问私有网段上游（本地调试谨慎开启） |
| `CANVAS_ALLOWED_PRIVATE_UPSTREAM_HOSTS` | 私有上游允许列表 |
| `CANVAS_BUILD_VERSION` | 覆盖构建/运行时版本；未设置时读取根目录 `VERSION` |
| `VITE_API_PROXY_TARGET` | Vite 开发服务器 `/api` 代理目标 |
| `VITE_CANVAS_BACKEND_URL` | 前端显式指定的后端地址 |
| `OPENDESIGN_FULL_MEDIA_RESOURCES` | 是否构建/打包完整媒体资源（设为 `0` 构建精简版） |
| `OPENDESIGN_DIST_PLATFORM` | 生成第三方声明与 sidecar 时的目标平台；交叉构建 Windows sidecar 时设为 `windows-amd64` |
| `OPENDESIGN_GATE_MODE` | 机密扫描门禁模式；发布审计使用 `strict` |
| `MODELSCOPE_ACCESS_TOKEN` | 仅本地探测脚本可能使用的 ModelScope 令牌；不要提交，若曾分发请轮换 |
| `OPENDESIGN_OWNER_TOKEN` / `VITE_OWNER_TOKEN` | 本地运维接口鉴权令牌；不要提交。Web 开发时 `VITE_OWNER_TOKEN` 需取后端数据目录 `agent_owner_token` 的值 |
| `OPENDESIGN_UI_BOOTSTRAP` | 设为 `1` 时允许本机同源页面签发内置助手 UI 会话（仅本地 Web 开发使用） |
| `OPENDESIGN_ALLOWED_ORIGINS` | 逗号分隔的附加同源来源，本地 Web 开发时放行 Vite 开发地址 |
| `VITE_DESKTOP_LAUNCH_TOKEN` | 桌面壳启动 Web 时的本地启动令牌；不要提交 |

> 不要把 `.env`、`.local/`、`data/`、`artifacts/` 中的任何内容提交到公开仓库。仓库根目录 `.gitignore` 与公开导出脚本已排除这些路径。

## 插件开发入口

- 插件 SDK 与类型：`packages/plugin-sdk/README.md`、`packages/plugin-sdk/index.d.ts`
- 声明式协议插件：`plugin-packages/*/manifest.json`、`plugin-packages/generate-catalog.mjs`、`plugin-packages/build-packages.sh`
- 内置代码插件示例：`plugin-packages/opendesign-plugin-slot-test/`、`opendesign-plugin-market/`、`opendesign-plugin-modelscope/`、`opendesign-plugin-ll2/`
- 插件开发文档：`docs/content/docs/plugins/plugin-development.mdx`
- 宿主插件安装与校验：`backend-py/src/opendesign_backend/domains/plugins/`

提交插件前请确认包清单中的 `license`、作者与第三方来源声明；真实 API Key 不得写入源码或夹具。

## 测试与审计命令

```bash
# 机密扫描（严格模式；非 git 工作区会自动跳过私有/生成目录）
OPENDESIGN_GATE_MODE=strict node scripts/audit-secrets.mjs

# 公共文档审计
sh scripts/audit-public-docs.sh .

# 公开导出与导出树审计
sh scripts/public-release-export.sh "$PWD" /tmp/opendesign-public-export
sh scripts/public-release-audit.sh /tmp/opendesign-public-export

# 前端
cd web && bun run typecheck && bun run lint && bun run test

# 后端
cd backend-py && uv run lint-imports && uv run pytest tests/ -q

# 桌面端
cd desktop && bun run typecheck && bun test test/

# 脚本单测
node --test scripts/audit-secrets.test.mjs scripts/audit-brand.test.mjs scripts/configure-ubuntu-apt.test.mjs
```

部分浏览器端测试依赖 Playwright/Chromium 与本机环境；若缺少浏览器或系统依赖，请按实际失败原因补装对应工具，不要跳过或伪造结果。

## 版本策略

- 根目录 `VERSION` 是发布版本源（`vMAJOR.MINOR.PATCH`），当前为 `v1.0.0`。
- `desktop/package.json` 与桌面安装包版本跟随 `VERSION`（去掉前缀 `v`）。
- `web/package.json` 与 `backend-py/pyproject.toml` 在发布时与 `VERSION` 同步。
- `packages/plugin-sdk`、`plugins/*` 与 `plugin-packages/*` 是可独立演进的分发单元，保留各自版本号。

## 许可证、贡献与安全

- 许可证：Apache License 2.0，见 [LICENSE](LICENSE)
- 版权声明：Copyright 2026 EveryTime玉米，见 [NOTICE](NOTICE)
- 第三方声明：[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)
- 贡献指引：[CONTRIBUTING.md](CONTRIBUTING.md)
- 安全漏洞私下报告：[SECURITY.md](SECURITY.md)
- 项目治理：[GOVERNANCE.md](GOVERNANCE.md)
- 行为准则：[CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md)

> 第三方素材与依赖保留各自许可证和署名；来源或授权尚未确认的素材在确认前不应当作项目原创内容发布，详见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。

## English summary

openDesign is a local-first workbench for AI film and short-drama production. It combines a React + Vite + Bun web frontend (`web/`), a Python 3.12 FastAPI + AgentScope backend (`backend-py/`), an Electron desktop shell (`desktop/`), plugin SDKs (`packages/plugin-sdk/`, `plugin-packages/`, `plugins/`), and media tooling (`tools/depth-capture/`). See the Chinese sections above for setup, environment variables (names only), plugin development entry points, test/audit commands, and contribution/security links. Licensed under the Apache License 2.0; Copyright 2026 EveryTime玉米.