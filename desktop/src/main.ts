/**
 * Electron 主进程入口（等价 cmd/desktop/main.go 的启动顺序 + app.go 的资产入口）。
 *
 * 顺序冻结：updater helper 分流（**先于开库**，替换进程绝不能碰数据目录）→ argv 守卫
 * → 存储解析 → keyed 单实例锁 → boot 状态机 → 拉起 sidecar → 协议处理器 → 窗口。
 * 壳内不写业务逻辑：17 个业务桥方法转发给 Python sidecar，17 个 OS/存储能力就地实现。
 */
import path from "node:path";
import fs from "node:fs";
import { fileURLToPath } from "node:url";

import { app, BrowserWindow, dialog, ipcMain, nativeTheme, protocol, screen, shell } from "electron";

import {
  buildUpstreamRequest, classifyAssetPath, filterResponseHeaders, isTrustedAssetRequest,
  rewriteAlias, runtimeConfigPayload,
} from "./asset-proxy.js";
import { BootState, notReadyEnvelope, UNTRUSTED_ORIGIN_BODY } from "./boot-state.js";
import { validateDesktopArgs } from "./command-guard.js";
import { MAX_OWNED_ARTIFACT_BYTES, type DesktopStartupState } from "./contracts.js";
import { isAllowedSkillMarketURL, parseSkillLink, skillLinkRoute } from "./skill-link.js";
import { isAllowedModelScopeURL } from "./modelscope-link.js";
import { Sidecar } from "./sidecar.js";
import { ShutdownCoordinator } from "./shutdown.js";
import { acquireInstanceLock, claimInstanceLock, type InstanceLock } from "./single-instance.js";
import { cleanupPreviousStorage, migrateWorkspace, type MigrationPorts } from "./storage-flow.js";
import { StorageTasks } from "./storage-tasks.js";
import { redirectTempDir, resolveDesktop } from "./storage.js";
import { fitToWorkArea, PRIVILEGED_SCHEMES, SHELL_URL, windowOptions } from "./window.js";
import { parseHelperRequestArg, runUpdateHelperRequestFile, waitForPreparedUpdate } from "./update-helper.js";

// helper 必须先于 app ready、argv 守卫、数据目录、实例锁和 sidecar；绝不开库。
const helperArg = parseHelperRequestArg(process.argv);
if (helperArg.found) {
  try {
    process.noAsar = true;
    const recovery = await runUpdateHelperRequestFile(helperArg.requestPath, process.argv.slice(app.isPackaged ? 1 : 2));
    app.exit(recovery?.status === "launched" ? 0 : 1);
  } catch (error) {
    process.stderr.write(String(error) + "\n");
    app.exit(1);
  }
}

const HERE = path.dirname(fileURLToPath(import.meta.url));
const ALLOWED_ORIGINS = process.env.OPENDESIGN_ALLOWED_ORIGINS || "";
const PACKAGED_RESOURCES = app.isPackaged
  ? process.resourcesPath
  : process.env.OPENDESIGN_RESOURCES_DIR || "";
// sidecar 与存储短进程必须用同一个解释器：指针格式的实现只能有一份。
// 开发期允许环境变量覆盖；打包后固定从 Electron extraResources 中的 runtime 启动，
// 不依赖目标机器预装 Python。发布构建负责把 backend-py 及锁定环境放入该目录。
const SIDECAR_COMMAND = () => {
  const override = process.env.OPENDESIGN_SIDECAR_PYTHON?.trim();
  if (override) return override;
  if (PACKAGED_RESOURCES) {
    return path.join(PACKAGED_RESOURCES, "python-runtime", process.platform === "win32" ? "sidecar-python.cmd" : "sidecar-python");
  }
  return "python3";
};
// 值待用户提供真实 openDesign 地址；空值时 handler 弹占位提示。桥方法名属前端合同，保留。
const SOCIAL_LINKS: Record<string, string> = {
  OpenOpenDesignX: "",
  OpenOpenDesignWebsite: "",
  OpenOpenDesignGitHub: "",
};

// privileged scheme 必须在 app ready 之前注册。
protocol.registerSchemesAsPrivileged(PRIVILEGED_SCHEMES as never);

const boot = new BootState();
let sidecar: Sidecar | null = null;
let storage: StorageTasks | null = null;
let lock: InstanceLock | null = null;
let mainWindow: BrowserWindow | null = null;
let pendingSkillLink = "";
let dataDir = "";
let fallbackTemp = "";

const shutdown = new ShutdownCoordinator(app, {
  stopSidecar: async () => { await sidecar?.stop(); },
  cancelStorage: () => { storage?.cancel(); },
  releaseLock: () => { lock?.release(); },
  log: (message) => {
    if (process.env.OPENDESIGN_SIDECAR_DEBUG === "1") process.stderr.write(`[shell] ${message}\n`);
  },
});
shutdown.install();
for (const signal of ["SIGTERM", "SIGINT", "SIGHUP"] as const) {
  // 用 on 而非 once：清理期间重复信号不能触发 Electron 默认的立即终止。
  process.on(signal, () => shutdown.handleSignal(signal));
}
// 最后一道同步兜底：任何未走清理流程的退出也不能把 sidecar 留成孤儿。
process.on("exit", () => sidecar?.killNow());

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json; charset=utf-8", "cache-control": "no-store" },
  });
}

async function handleAssetRequest(request: Request): Promise<Response> {
  const url = new URL(request.url);
  const headers: Record<string, string> = {};
  request.headers.forEach((value, key) => { headers[key.toLowerCase()] = value; });
  const kind = classifyAssetPath(url.pathname);

  if (kind === "runtime-config") {
    if (request.method !== "GET" && request.method !== "POST") return new Response(null, { status: 404 });
    if (!isTrustedAssetRequest(headers, ALLOWED_ORIGINS)) return json(UNTRUSTED_ORIGIN_BODY, 403);
    if (request.method === "POST") await retryStartup();
    else if (boot.snapshot().state === "idle") void ensureBootStarted();
    return json(runtimeConfigPayload(boot.snapshot() as unknown as Record<string, unknown>, headers, ALLOWED_ORIGINS));
  }

  if (kind === "static") return serveStatic(url.pathname);
  // 前端够不到业务桥：这些方法能以用户身份写任意磁盘路径，Go 里由 OS 对话框中介，
  // 纯 sidecar 拓扑下只能靠「不转发」来保住同一条权限边界。
  if (kind === "desktop-bridge") return new Response(null, { status: 404 });

  if (!isTrustedAssetRequest(headers, ALLOWED_ORIGINS)) return json(UNTRUSTED_ORIGIN_BODY, 403);
  const state = boot.snapshot();
  if (state.state === "idle") void ensureBootStarted();
  if (state.state !== "ready" || !sidecar) {
    const envelope = notReadyEnvelope(state);
    return json(envelope.body, envelope.status);
  }
  const body = request.method === "GET" || request.method === "HEAD"
    ? null : new Uint8Array(await request.arrayBuffer());
  const upstream = buildUpstreamRequest({
    endpoint: sidecar.state().endpoint,
    pathname: url.pathname,
    search: url.search,
    method: request.method,
    headers,
    body,
  }, sidecar.proxyHeaders(), ALLOWED_ORIGINS);
  const response = await fetch(upstream.url, {
    method: upstream.method,
    headers: upstream.headers,
    body: upstream.body as BodyInit | undefined,
    redirect: "manual",
    duplex: "half",
  } as RequestInit);
  // 流式透传：SSE 与 Range/206 都靠 body 管道与原始响应头，不得缓冲整份。
  return new Response(response.body, {
    status: response.status,
    statusText: response.statusText,
    headers: filterResponseHeaders(response.headers),
  });
}

async function serveStatic(pathname: string): Promise<Response> {
  const packagedWeb = path.join(PACKAGED_RESOURCES || process.resourcesPath, "web");
  const distRoot = process.env.OPENDESIGN_WEB_DIST
    || (PACKAGED_RESOURCES ? packagedWeb : path.resolve(HERE, "../../web/dist"));
  const relative = pathname === "/" ? "index.html" : pathname.replace(/^\/+/, "");
  const target = path.resolve(distRoot, relative);
  if (!target.startsWith(distRoot)) return new Response(null, { status: 403 });
  try {
    const data = await fs.promises.readFile(target);
    return new Response(new Uint8Array(data), { status: 200, headers: { "content-type": mimeOf(target) } });
  } catch {
    // hash 路由深路径刷新回落 index.html（app-routing.ts 的 nativeDocumentUrl）。
    const index = await fs.promises.readFile(path.join(distRoot, "index.html")).catch(() => null);
    if (!index) return new Response(null, { status: 404 });
    return new Response(new Uint8Array(index), { status: 200, headers: { "content-type": "text/html; charset=utf-8" } });
  }
}

function mimeOf(file: string): string {
  const ext = path.extname(file).toLowerCase();
  const table: Record<string, string> = {
    ".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8", ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml", ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
    ".webp": "image/webp", ".wasm": "application/wasm", ".mp4": "video/mp4", ".woff2": "font/woff2",
  };
  return table[ext] || "application/octet-stream";
}

async function ensureBootStarted(): Promise<void> {
  if (shutdown.isClosing) return;
  if (boot.snapshot().state === "starting" || boot.snapshot().state === "ready") return;
  boot.begin(dataDir);
  try {
    boot.advance("listen");
    await sidecar!.ensure();
    if (shutdown.isClosing) return;
    const runtime = sidecar!.state();
    // endpoint 为空说明就绪证明没拿到（子进程已按 Go 语义停掉）：绝不能以空 baseURL 进入 ready。
    if (!runtime.running || !runtime.endpoint) {
      if (process.env.OPENDESIGN_SIDECAR_DEBUG === "1") process.stderr.write(`[shell] boot fail: running=${runtime.running} endpoint=${runtime.endpoint} err=${runtime.lastError}\n`);
      boot.fail("listen", runtime.lastError || "sidecar 未就绪");
      writeStartupError(boot.snapshot());
      return;
    }
    try { await sidecar!.bridge("ConfirmUpdateStartup", []); }
    catch (error) { process.stderr.write(`更新启动确认失败：${String(error)}\n`); }
    if (shutdown.isClosing) return;
    const config = sidecar!.runtimeConfig();
    boot.ready(config.baseURL, config.launchToken, config.uiBootstrapToken, config.instanceNonce);
    clearStartupError();
    mainWindow?.loadURL(SHELL_URL);
  } catch (error) {
    if (shutdown.isClosing) return;
    boot.fail("listen", error instanceof Error ? error.message : String(error));
    writeStartupError(boot.snapshot());
  }
}

async function retryStartup(): Promise<DesktopStartupState> {
  const state = boot.snapshot();
  if (state.state === "ready" || state.state === "starting") return state;
  boot.reset();
  void ensureBootStarted();
  return boot.snapshot();
}

function writeStartupError(state: DesktopStartupState): void {
  const target = lock
    ? path.join(dataDir, "startup-error.log")
    : path.join(fallbackTemp, "opendesign-diagnostics", "startup-error.log");
  try {
    fs.mkdirSync(path.dirname(target), { recursive: true, mode: lock ? 0o755 : 0o700 });
    fs.writeFileSync(target, (state.error || "") + "\n", { mode: 0o600 });
  } catch {
    /* 落盘失败不掩盖原始错误 */
  }
}

function clearStartupError(): void {
  for (const target of [path.join(dataDir, "startup-error.log"),
    path.join(fallbackTemp, "opendesign-diagnostics", "startup-error.log")]) {
    try { fs.unlinkSync(target); } catch { /* 不存在即已清 */ }
  }
}

function queueSkillLink(raw: string): void {
  const link = parseSkillLink(raw);
  if (link) pendingSkillLink = skillLinkRoute(link);
}

function markReady(): void {
  const config = sidecar!.runtimeConfig();
  boot.ready(config.baseURL, config.launchToken, config.uiBootstrapToken, config.instanceNonce);
  clearStartupError();
}

/** 在新目录旁认领实例锁并换掉临时目录（等价 installStorageRuntime + configureDesktopTemp）。 */
function installWorkspace(next: string): void {
  const claimed = claimInstanceLock(next, sidecar?.pid() ?? 0);
  const previous = lock;
  dataDir = next;
  sidecar?.reconfigure(next);
  redirectTempDir(next);
  lock = claimed;
  // 回到同一个目录时不能 release：两条路径指向同一个文件，按 pid 判属主会误删刚认领的锁。
  if (previous && previous.path !== claimed.path) previous.release();
  markReady();
}

/** 迁移时序在 storage-flow.ts（可脱离 Electron 单测），壳这里只提供真实端口。 */
function migrationPorts(): MigrationPorts {
  return {
    closing: () => shutdown.isClosing,
    ready: () => boot.snapshot().state === "ready" && Boolean(sidecar?.state().running),
    dataDir: () => dataDir,
    stopRuntime: async () => { await sidecar?.stop(); },
    startRuntime: async (dir) => {
      if (shutdown.isClosing) throw new Error("应用正在退出，无法切换工作区");
      const runtime = sidecar;
      if (!runtime) throw new Error("工作区运行时不存在，无法打开新目录");
      redirectTempDir(dir);
      runtime.reconfigure(dir);
      await runtime.restart();
      if (!runtime.state().running) throw new Error(runtime.state().lastError || "sidecar 未就绪");
    },
    install: installWorkspace,
    storage: () => storage!,
  };
}

function registerBridge(): void {
  ipcMain.handle("desktop-bridge", async (_event, method: string, ...args: unknown[]) => {
    // 保存对话框由壳持有（Python sidecar 无 OS 对话框）：sidecar 读字节 → 壳弹框选路径 → 落盘。
    const saveBytesViaDialog = async (fileName: string, bytes: Buffer): Promise<boolean> => {
      const result = await dialog.showSaveDialog(mainWindow!, { defaultPath: fileName });
      if (result.canceled || !result.filePath) return false;
      await fs.promises.writeFile(result.filePath, bytes);
      return true;
    };
    switch (method) {
      case "StartupState": return boot.snapshot();
      case "RetryStartup": return retryStartup();
      case "RuntimeConfig": return sidecar?.runtimeConfig() ?? { baseURL: "", launchToken: "", uiBootstrapToken: "", instanceNonce: "" };
      case "StorageSettings": return storage!.settings();
      case "StorageMigrationStatus": return storage!.status();
      case "MigrateStorage": return migrateWorkspace(migrationPorts(), String(args[0] ?? ""));
      case "CleanupPreviousStorage": return cleanupPreviousStorage(migrationPorts());
      case "ConsumeSkillLink": { const route = pendingSkillLink; pendingSkillLink = ""; return route; }
      case "OpenSkillMarketURL": {
        const url = String(args[0] ?? "");
        if (!isAllowedSkillMarketURL(url)) throw new Error("只能打开 openDesign 技能页面");
        await shell.openExternal(url);
        return;
      }
      case "OpenModelScopeURL": {
        const url = String(args[0] ?? "");
        if (!isAllowedModelScopeURL(url)) throw new Error("只能打开魔搭官方页面");
        await shell.openExternal(url);
        return;
      }
      case "OpenOpenDesignX": case "OpenOpenDesignWebsite": case "OpenOpenDesignGitHub": {
        const url = SOCIAL_LINKS[method];
        if (!url) {
          await dialog.showMessageBox(mainWindow!, { type: "info", message: "社区链接即将公布", detail: "openDesign 的社交/官网/GitHub 地址待配置。" });
          return;
        }
        await shell.openExternal(url);
        return;
      }
      case "ChooseStorageDirectory": {
        const result = await dialog.showOpenDialog(mainWindow!, { properties: ["openDirectory", "createDirectory"] });
        if (result.canceled || !result.filePaths[0]) return "";
        const chosen = result.filePaths[0];
        // 选到盘根时自动追加品牌目录（storage.go:71-81）。
        return path.dirname(chosen) === chosen ? path.join(chosen, "openDesign") : chosen;
      }
      case "OpenUpdateLogDirectory":
        await shell.openPath(path.join(dataDir, "logs"));
        return;
      case "SaveOwnedArtifact": case "SaveDiagnosticBundle": {
        const fileName = String(args[0] ?? "artifact");
        const data = String(args[1] ?? "");
        const bytes = Buffer.from(data, "base64");
        if (bytes.byteLength > MAX_OWNED_ARTIFACT_BYTES) throw new Error("导出内容超过 32MB 上限");
        const result = await dialog.showSaveDialog(mainWindow!, { defaultPath: fileName });
        if (result.canceled || !result.filePath) return method === "SaveOwnedArtifact" ? false : "";
        await fs.promises.writeFile(result.filePath, bytes);
        return method === "SaveOwnedArtifact" ? true : result.filePath;
      }
      case "RevealDiagnosticBundle":
        await shell.openPath(path.join(dataDir, "diagnostics"));
        return;
      case "RevealAgentMemory": {
        const memoryRoot = await fs.promises.realpath(path.join(dataDir, "agent-memory")).catch(() => path.resolve(dataDir, "agent-memory"));
        const raw = String(args[0] ?? "");
        if (!raw) throw new Error("缺少要打开的记忆路径");
        const target = await fs.promises.realpath(raw).catch(() => path.resolve(raw));
        const rel = path.relative(memoryRoot, target);
        if (rel.startsWith("..") || path.isAbsolute(rel)) throw new Error("只允许打开助手记忆目录内的路径");
        const stat = await fs.promises.stat(target);
        if (stat.isDirectory()) {
          const failure = await shell.openPath(target);
          if (failure) throw new Error(failure);
        } else {
          shell.showItemInFolder(target);
        }
        return;
      }
      case "ChooseAssistantWorkspaceDirectory": {
        const result = await dialog.showOpenDialog(mainWindow!, { properties: ["openDirectory", "createDirectory"] });
        if (result.canceled || !result.filePaths[0]) return "";
        return result.filePaths[0];
      }
      case "SaveOwnedMedia": {
        const data = await sidecar!.bridge<string>("ReadOwnedMediaBytes", [String(args[1] ?? "")]);
        return saveBytesViaDialog(String(args[0] ?? "media"), Buffer.from(data, "base64"));
      }
      case "SaveOwnedArchive": {
        const data = await sidecar!.bridge<string>("ReadOwnedArchiveBytes", [args[1] ?? []]);
        return saveBytesViaDialog(String(args[0] ?? "archive.zip"), Buffer.from(data, "base64"));
      }
      case "SaveEagleMedia": {
        const data = await sidecar!.bridge<string>("ReadEagleMediaBytes", [String(args[1] ?? ""), String(args[2] ?? "")]);
        return saveBytesViaDialog(String(args[0] ?? "media"), Buffer.from(data, "base64"));
      }
      case "ExportStartupDiagnostics": {
        let payload: unknown = args[0] ?? "{}";
        if (typeof payload === "string") {
          try { payload = JSON.parse(payload); } catch { throw new Error("启动诊断客户端数据无效"); }
        }
        if (!payload || typeof payload !== "object" || Array.isArray(payload)) throw new Error("启动诊断客户端数据无效");
        const enriched = {
          ...(payload as Record<string, unknown>),
          runtime: {
            appVersion: app.getVersion(), browser: process.versions.electron,
            os: `${process.platform} ${process.arch}`, timezone: Intl.DateTimeFormat().resolvedOptions().timeZone,
            ...((payload as Record<string, unknown>).runtime as Record<string, unknown> | undefined),
          },
          bootEvents: [{ id: `boot-${Date.now()}`, timestamp: new Date().toISOString(),
            state: boot.snapshot().state, phase: boot.snapshot().phase,
            reason: boot.snapshot().error || "", durationMs: 0 },
            ...(((payload as Record<string, unknown>).bootEvents as unknown[] | undefined) || [])],
        };
        return sidecar!.bridge<string>("ExportStartupDiagnostics", [JSON.stringify(enriched)]);
      }
      case "InstallUpdate": {
        const requestedAt = Date.now();
        await sidecar!.bridge("InstallUpdate", []);
        await waitForPreparedUpdate(dataDir, requestedAt);
        app.quit();
        return null;
      }
      default:
        // 业务桥方法转发给 Python sidecar（参考存储/更新器状态/读字节等）；
        // 需 OS 对话框的 SaveOwned* 已在上方由壳拦截。迁移期间运行时已停，桥无人应答。
        return sidecar!.bridge(method, args);
    }
  });
}

async function createWindow(): Promise<void> {
  const preloadPath = path.join(HERE, "preload.cjs");
  mainWindow = new BrowserWindow(windowOptions(preloadPath, process.platform));
  nativeTheme.themeSource = "dark";
  const workArea = screen.getPrimaryDisplay().workArea;
  const rect = fitToWorkArea(workArea);
  mainWindow.setBounds(rect);
  mainWindow.once("ready-to-show", () => mainWindow?.show());
  mainWindow.webContents.setWindowOpenHandler(({ url }) => {
    if (url === "https://auth.openai.com/codex/device" || isAllowedSkillMarketURL(url)) void shell.openExternal(url);
    return { action: "deny" };
  });
  await mainWindow.loadURL(SHELL_URL);
}

async function bootstrap(): Promise<void> {
  const argv = process.argv.slice(1);
  const guard = validateDesktopArgs(argv);
  if (!guard.ok) {
    dialog.showErrorBox("openDesign", guard.message || "启动参数无效");
    app.exit(2);
    return;
  }
  for (const link of guard.skillLinks) queueSkillLink(link);

  const resolved = resolveDesktop(argv);
  dataDir = resolved.dataDir;
  fs.mkdirSync(dataDir, { recursive: true });
  fallbackTemp = redirectTempDir(dataDir);
  try {
    lock = acquireInstanceLock(dataDir);
  } catch (error) {
    boot.begin(dataDir);
    boot.fail("lock", error instanceof Error ? error.message : String(error));
    if (process.env.OPENDESIGN_NO_ERROR_DIALOG !== "1") {
      dialog.showErrorBox("openDesign 启动受阻", boot.snapshot().error || "启动失败");
    }
    app.exit(1);
    return;
  }

  // 存储短进程继承壳自己的环境：sidecar 那份注入了 CANVAS_DESKTOP_DATA_DIR，
  // 若照抄过去每次迁移都会被当成显式目录而永久拒绝。用户真的设置过该变量时仍应否决。
  storage = new StorageTasks({
    command: SIDECAR_COMMAND(),
    env: resolved.storageRoot ? { ...process.env, CANVAS_DESKTOP_STORAGE_ROOT: resolved.storageRoot } : { ...process.env },
    argv,
    executablePath: app.getPath("exe"),
  });

  sidecar = new Sidecar({
    command: SIDECAR_COMMAND(),
    args: ["-m", "opendesign_backend.main"],
    dataDir,
    storageRoot: resolved.storageRoot,
    version: app.getVersion(),
    hostToken: process.env.OPENDESIGN_AGENT_HOST_TOKEN || "",
    baseEnv: {
      ...process.env,
      OPENDESIGN_APP_EXECUTABLE: process.execPath,
      OPENDESIGN_APP_PID: String(process.pid),
      OPENDESIGN_BUILD_VERSION: app.getVersion(),
    },
    onBootProgress: (progress) => {
      // 迁移发生在 bind 之前：把启动状态的相位退回 storage，前端据此显示进度而不是「启动中卡住」。
      if (progress.phase === "migrating" && boot.snapshot().state === "starting") boot.advance("storage");
    },
  });

  protocol.handle("opendesign", (request) => handleAssetRequest(request as unknown as Request));
  app.on("open-url", (event, url) => { event.preventDefault(); queueSkillLink(url); mainWindow?.show(); });
  registerBridge();
  await createWindow();
  void ensureBootStarted();
}

app.on("second-instance", (_event, argv) => {
  for (const arg of argv) if (arg.startsWith("opendesign:")) queueSkillLink(arg);
  mainWindow?.show();
  mainWindow?.focus();
});

app.whenReady().then(bootstrap).catch((error) => {
  process.stderr.write(String(error) + "\n");
  // 启动失败也可能已拉起 sidecar：同样走清理再退出，绝不能让子进程残留。
  void shutdown.shutdown(1, "bootstrap failed");
});

export { rewriteAlias };
