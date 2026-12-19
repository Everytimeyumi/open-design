# 桌面端、Web 端与 Windows 打包说明

本文说明桌面端与 Web 端的配置关系、同时运行方式、桌面端“回环通道”提示的排查方法，以及 Windows 安装包的原生/交叉构建流程。

## 1. 桌面端与 Web 端是否共用配置

**默认共用同一份本地数据目录。** 两端不是两套配置，配置也不只存在浏览器里：

| 平台 | 默认数据目录 |
| --- | --- |
| macOS | `~/Library/Application Support/openDesign` |
| Windows | `%APPDATA%\openDesign` |
| Linux | `${XDG_CONFIG_HOME:-~/.config}/openDesign` |

目录中的关键文件：

- `open_ai_canvas.db`：画布、任务、对话历史等 SQLite 数据。
- `local-model-config.json`：模型渠道配置（磁盘上为加密信封，不是明文），由后端统一读写。
- `agent_owner_token`：本机运维/开发接口令牌（桌面端自动注入，不需要手工配置）。
- `resources/`、`agent-memory/`、`support-traces/`：素材、助手记忆与诊断记录。

Web 端与桌面端都会调用各自启动的 Python 后端，读取同一个默认数据目录，因此：

- 在 Web 端配置的模型渠道，桌面端启动后会自动读到；在桌面端修改的配置，下次启动 Web 后端也会读到。
- 打开桌面端 App 时“没有重新配置模型也能用”，通常是因为这份共享数据目录里**已经保存过模型配置**（例如之前通过 Web 端或旧版本配置过），并不代表桌面端内置了无需配置的模型。
- 浏览器 `localStorage` / `IndexedDB` 只保存按页面来源隔离的界面缓存和偏好；Web（`http://localhost:3000`）与桌面端（`opendesign://app`）的页面来源不同，这部分缓存不共享，但权威数据在后端数据目录。
- 两台不同机器（或不同平台）之间不会自动同步，需要复制数据目录或重新配置。

如果桌面端用 `--data-dir <目录>` 或 Web 后端用 `CANVAS_BACKEND_DATA_DIR=<目录>` 指定了不同目录，则两端使用各自目录里的配置，互不共享。

## 2. Web 端和桌面端能否同时运行

### 端口不会冲突

- Python 后端（Web 开发模式）默认监听 `127.0.0.1:8080`，可用 `CANVAS_BACKEND_ADDR` 修改。
- Vite 开发服务器默认监听 `3000`。
- 桌面端的 Python sidecar **不使用固定端口**：Electron 通过 `net.createServer().listen(0, "127.0.0.1")` 申请空闲回环端口，再通过环境变量把端口和随机启动令牌交给子进程。桌面窗口加载 `opendesign://app/`，也不是 `3000`。
- 因此 Web 占着 `3000/8080` 时，桌面端仍能启动，二者不存在端口抢占问题。

### 数据目录有单实例锁

同一数据目录在数据目录父级有一个实例锁文件（如 macOS/Linux 下的 `.openDesign.opendesign-lock`，Windows 下同名锁文件），由后端进程通过 `flock` / `msvcrt` 持有。同一个数据目录同一时刻只允许一个后端实例打开；Web 后端和桌面端 sidecar 同时指向默认目录时，后启动的一方会失败并提示“当前数据目录正被另一个 openDesign 窗口占用”。

想要**同时运行两个后端**，需要给其中一方指定独立数据目录：

```bash
# 方式 A：Web 后端使用单独目录（桌面端继续用默认目录和原配置）
cd backend-py
CANVAS_BACKEND_DATA_DIR="$HOME/Desktop/openDesign-web-data" \
  OPENDESIGN_UI_BOOTSTRAP=1 \
  OPENDESIGN_ALLOWED_ORIGINS=http://localhost:3000,http://127.0.0.1:3000 \
  uv run opendesign-backend

# 后端首次启动后，用该目录里的令牌启动前端
cd web
VITE_OWNER_TOKEN="$(cat "$HOME/Desktop/openDesign-web-data/agent_owner_token")" bun run dev
```

```bash
# 方式 B：桌面端使用单独目录（例如另开一个隔离工作区）
openDesign --data-dir "$HOME/Desktop/openDesign-desktop-data"
# Windows: openDesign.exe --data-dir "D:\openDesign-data"
```

注意：独立数据目录意味着独立配置、画布和任务，不会与原目录实时共享。若希望两端共用同一份数据，请**关闭一端后再启动另一端**，不要同时打开同一目录。

## 3. 桌面端“回环通道受阻”与“对话还没读回来”

桌面端正常启动时使用本机回环直连（`transportMode=loopback`），支持流式更新。若日志/诊断显示以下提示：

> 本机回环端口直连受阻，已切换至窗口内同源通道（部分实时流改为自动轮询）。

说明前端探测 `http://127.0.0.1:<随机端口>/api/health/live` 失败，降级到了 `opendesign://app/api` 同源代理并关闭流式能力。

当前版本已修复两个会导致**误判**的问题：

1. 启动探测最初没有携带桌面启动令牌 `X-Desktop-Token` 和实例 nonce `X-Opendesign-Instance-Nonce`，后端安全中间件会返回 `403 desktop_token_required`，前端因此每次都被误判为回环受阻。修复后，启动探测、恢复探测和业务请求都会携带令牌与 nonce（nonce 由桌面主进程通过受信任的启动状态传给渲染层，不写入普通网页）。
2. 桌面窗口源是 `opendesign://app`，直连 `http://127.0.0.1:<随机端口>` 属于跨源请求，Chromium 会先发 `OPTIONS` 预检。后端原本没有为自定义协议源返回 CORS 头，即使带了令牌也会被浏览器拦截。现在后端只在本机回环且 `Origin` 精确等于 `opendesign://app` 时响应预检并附加 `Access-Control-Allow-Origin`，实际请求仍必须携带桌面令牌与实例 nonce。

修复后，正常情况下直接进入 `loopback` 模式，不再显示上述提示。

如果仍看到该提示：

1. 确认使用的是包含该修复的新版本桌面端（旧 DMG/旧安装目录不会自动更新）。
2. 检查防火墙、安全软件是否拦截了应用访问 `127.0.0.1` 的监听端口。
3. 打开提示条里的“存储与诊断”，查看“桌面本地直连通道”检查项并导出诊断包。

“对话还没读回来，请重新读取后再发送”是读取助手历史（`/api/assistant/sessions`、`/api/assistant/history`）失败时的保护提示，常见于后端正在启动、通道降级到同源轮询或 UI 会话凭据失效。新版直连通道恢复后正常不会再触发；若仍出现，可先点击“重新读取/重试”，或确认启动诊断里没有 `desktop_loopback_fallback` 警告。

## 4. Windows 打包

### 4.1 原生 Windows 构建（推荐用于正式发布）

要求：Windows 10/11 x64、Git for Windows（提供 `bash`）、Bun、Node.js 20+、uv、Python 3.12。在仓库根目录用 Git Bash 或 PowerShell 执行：

```bash
cd web
bun install --frozen-lockfile
bun run build

cd ../desktop
bun install --frozen-lockfile
bun run build
bunx electron-builder --win --x64 --publish never
```

`bun run build` 会依次执行：

1. 构建 Web 产物到 `web/dist`；
2. 调用 `scripts/package-python-sidecar.sh`，用 `uv` 安装 Windows 版 Python 3.12 运行时、依赖与 `opendesign_backend` wheel 到 `build/python-runtime`，生成 `sidecar-python.cmd`；
3. 用 `tsc` + `esbuild` 编译 Electron 主进程与 preload 到 `desktop/dist`。

`electron-builder` 生成的产物位于 `desktop/release/`：

- `openDesign-<version>-x64.exe`：NSIS 安装包（未签名时 Windows SmartScreen 会提示未知发布者）。
- `win-unpacked/`：免安装解包目录，可用于本地快速验证。

也可以直接使用仓库的 GitHub Actions 工作流 `.github/workflows/desktop-installers.yml` 的 `windows-x64` 任务，在 `windows-latest` runner 上构建并上传 `desktop/release/*.exe`。

### 4.2 在 macOS / Linux 上交叉构建 Windows 包

仓库提供交叉构建脚本（使用官方 python-build-standalone 的 Windows CPython 归档、`uv pip install --python-platform x86_64-pc-windows-msvc` 安装 Windows 依赖，再由 `electron-builder` 在 macOS 上原生完成 PE 资源编辑和 NSIS 打包）：

```bash
cd /path/to/openDesign
bash scripts/build-windows-cross.sh
```

脚本等价于：

```bash
# 1. 构建 Web（注意：不要给 Web 构建传 OPENDESIGN_DIST_PLATFORM=windows-amd64）
cd web && bun run build
cd ..

# 2. 交叉准备 Windows Python sidecar 运行时
OPENDESIGN_DIST_PLATFORM=windows-amd64 \
  bash scripts/package-python-sidecar.sh build/python-runtime

# 3. 编译 Electron 主进程与 preload
cd desktop
bunx tsc --noEmit
bunx esbuild src/main.ts --bundle --platform=node --format=esm --outfile=dist/main.js --external:electron --packages=external
bunx esbuild preload/index.ts --bundle --platform=node --format=cjs --outfile=dist/preload.cjs --external:electron

# 4. 生成 NSIS 安装包
CSC_IDENTITY_AUTO_DISCOVERY=false \
ELECTRON_MIRROR="https://npmmirror.com/mirrors/electron/" \
ELECTRON_BUILDER_BINARIES_MIRROR="https://npmmirror.com/mirrors/electron-builder-binaries/" \
  bunx electron-builder --win --x64 --publish never
```

说明：

- 交叉构建需要 `bun`、`uv`、`python3`、`curl`、`tar`；不需要 Wine。
- 脚本默认使用 npmmirror 镜像下载 Electron 与 NSIS 工具（海外网络可覆盖 `ELECTRON_MIRROR` 与 `ELECTRON_BUILDER_BINARIES_MIRROR` 为官方地址）。
- 交叉构建会在非 Windows 主机上校验 Windows 运行时布局（`python.exe`、`.pyd` 扩展、`sidecar-python.cmd`、Web 与后端资源），但**无法在 macOS/Linux 上真正执行 Windows 二进制**；正式发布前仍建议在 Windows 机器或 Windows CI 上做一次启动、打开画布和助手对话的冒烟测试。
- 安装包默认未签名。正式签名需在构建环境配置 electron-builder 的 Windows 签名证书（`CSC_LINK` / `CSC_KEY_PASSWORD` 等），否则用户首次运行会看到 SmartScreen 提示。
- 安装包当前**不内置 ffmpeg/ffprobe**。视频截帧、部分视频压缩转码和时间线渲染需要目标机器已安装 ffmpeg 并加入 `PATH`，或通过 `OPENDESIGN_FFMPEG_PATH` / `CANVAS_FFMPEG_PATH` 指定可执行文件路径。
- 交叉构建当前会覆盖 `build/python-runtime` 为 Windows 运行时；之后若要在本机重新打 macOS 包，重新执行 `cd desktop && bun run build && bunx electron-builder --mac --arm64 --publish never` 即可恢复当前平台运行时。