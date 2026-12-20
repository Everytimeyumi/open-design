#!/usr/bin/env bun
/**
 * 一键启动 Web 开发环境（macOS / Linux / Windows 通用，由 bun 运行）。
 *
 * 同时拉起 backend-py（FastAPI，默认 127.0.0.1:8080）与 web（Vite，默认 3000），
 * 并自动注入浏览器直连本机后端所需的环境变量：
 *   - OPENDESIGN_UI_BOOTSTRAP=1：允许本机同源页面签发内置助手 UI 会话（否则对话会报 403）；
 *   - OPENDESIGN_ALLOWED_ORIGINS：允许 Vite 开发页面的 Origin 访问后端（代理会改写 Host）；
 *   - VITE_OWNER_TOKEN：读取后端数据目录的 agent_owner_token，由 Vite 代理注入
 *     X-Opendesign-Owner，否则 /api/ops 会以 403 拒绝画布保存与生成结果回写。
 * 任一子进程退出时一并停掉另一个；Ctrl+C 会停止全部服务。
 */
import { spawn, spawnSync } from "node:child_process";
import { existsSync, readFileSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const WEB_DIR = path.join(ROOT, "web");
const BACKEND_DIR = path.join(ROOT, "backend-py");
const IS_WIN = process.platform === "win32";
const BUN = process.execPath;

const DEFAULT_ALLOWED_ORIGINS = ["http://localhost:3000", "http://127.0.0.1:3000"];

function fail(message) {
    process.stderr.write(`\n[启动失败] ${message}\n`);
    process.exit(1);
}

function requireCommand(command, hint) {
    const probe = spawnSync(command, ["--version"], { encoding: "utf8" });
    if (probe.error || probe.status !== 0) fail(`未找到 ${command}。${hint}`);
}

function runChecked(command, args, cwd) {
    const result = spawnSync(command, args, { cwd, stdio: "inherit", env: process.env });
    if (result.error) fail(`无法执行 ${command}: ${result.error.message}`);
    if (result.status !== 0) fail(`${command} ${args.join(" ")} 执行失败（退出码 ${result.status}）`);
}

function backendInstalled() {
    return IS_WIN
        ? existsSync(path.join(BACKEND_DIR, ".venv", "Scripts", "opendesign-backend.exe"))
        : existsSync(path.join(BACKEND_DIR, ".venv", "bin", "opendesign-backend"));
}

function normalizeBackendUrl(addr) {
    const trimmed = addr.trim();
    if (!trimmed) return "http://127.0.0.1:8080";
    if (trimmed.startsWith(":")) return `http://127.0.0.1${trimmed}`;
    if (/^https?:\/\//.test(trimmed)) return trimmed;
    return `http://${trimmed}`;
}

/** 与 backend-py storagelocation 保持一致：显式环境变量 → 默认根目录 → storage-location.json 指针。 */
function resolveDataDir() {
    const explicit = (process.env.CANVAS_BACKEND_DATA_DIR || process.env.OPENDESIGN_DATA_DIR || process.env.CANVAS_DESKTOP_DATA_DIR || "").trim();
    if (explicit) return explicit;
    let root;
    if (process.platform === "darwin") root = path.join(os.homedir(), "Library", "Application Support", "openDesign");
    else if (process.platform === "win32") root = path.join(process.env.APPDATA || path.join(os.homedir(), "AppData", "Roaming"), "openDesign");
    else root = path.join(process.env.XDG_CONFIG_HOME || path.join(os.homedir(), ".config"), "openDesign");
    const pointer = path.join(root, "storage-location.json");
    if (existsSync(pointer)) {
        try {
            const parsed = JSON.parse(readFileSync(pointer, "utf8"));
            if (parsed && typeof parsed.dataDir === "string" && path.isAbsolute(parsed.dataDir) && existsSync(parsed.dataDir)) return parsed.dataDir;
        } catch { /* 指针损坏时退回默认根目录 */ }
    }
    return root;
}

/** 读取后端数据目录里的 owner 令牌；不存在时用后端自己的 ensure_owner_token 生成，保证与后端一致。 */
function resolveOwnerToken(dataDir) {
    const fromEnv = (process.env.VITE_OWNER_TOKEN || "").trim();
    if (fromEnv) return fromEnv;
    const tokenPath = path.join(dataDir, "agent_owner_token");
    const readToken = () => {
        try { return readFileSync(tokenPath, "utf8").trim(); } catch { return ""; }
    };
    let token = readToken();
    if (token) return token;
    const created = spawnSync("uv", [
        "run", "python", "-c",
        "import sys; from opendesign_backend.runtime import credentials; print(credentials.ensure_owner_token(sys.argv[1]))",
        dataDir,
    ], { cwd: BACKEND_DIR, encoding: "utf8" });
    if (created.status === 0) token = (created.stdout || "").trim();
    return token || readToken();
}

function killTree(child, signal = "SIGTERM") {
    if (!child || child.exitCode !== null) return;
    if (IS_WIN) {
        spawnSync("taskkill", ["/pid", String(child.pid), "/T", "/F"], { stdio: "ignore" });
        return;
    }
    try {
        // detached 的子进程自成一个进程组，负 PID 可一次性结束 uv → python 等整棵进程树。
        process.kill(-child.pid, signal);
    } catch {
        try { child.kill(signal); } catch { /* 进程已退出 */ }
    }
}

async function waitForBackend(child, healthUrl, timeoutMs) {
    const deadline = Date.now() + timeoutMs;
    while (Date.now() < deadline) {
        if (child.exitCode !== null) fail("后端进程提前退出，请查看上方日志。");
        try {
            const response = await fetch(healthUrl, { signal: AbortSignal.timeout(1500) });
            if (response.ok) return;
        } catch { /* 尚未就绪，继续轮询 */ }
        await new Promise((resolve) => setTimeout(resolve, 500));
    }
    fail(`等待后端就绪超时（${healthUrl}）。`);
}

requireCommand("uv", "请先安装 uv：https://docs.astral.sh/uv/");

if (!existsSync(path.join(WEB_DIR, "node_modules"))) {
    process.stdout.write("==> 安装 Web 依赖（bun install --frozen-lockfile）\n");
    runChecked(BUN, ["install", "--frozen-lockfile"], WEB_DIR);
}
if (!backendInstalled()) {
    process.stdout.write("==> 同步后端依赖（uv sync --frozen）\n");
    runChecked("uv", ["sync", "--frozen"], BACKEND_DIR);
}

const backendAddr = (process.env.CANVAS_BACKEND_ADDR || "127.0.0.1:8080").trim();
const backendBase = normalizeBackendUrl(backendAddr);
const dataDir = resolveDataDir();
const allowedOrigins = [...new Set([
    ...DEFAULT_ALLOWED_ORIGINS,
    ...(process.env.OPENDESIGN_ALLOWED_ORIGINS || "").split(",").map((item) => item.trim()).filter(Boolean),
])];
const uiBootstrap = process.env.OPENDESIGN_UI_BOOTSTRAP || "1";

const backendEnv = {
    ...process.env,
    OPENDESIGN_UI_BOOTSTRAP: uiBootstrap,
    OPENDESIGN_ALLOWED_ORIGINS: allowedOrigins.join(","),
    CANVAS_PROFILE: process.env.CANVAS_PROFILE || "server",
    CANVAS_BACKEND_ADDR: backendAddr,
    CANVAS_BACKEND_DATA_DIR: dataDir,
};
const webEnv = {
    ...process.env,
    VITE_API_PROXY_TARGET: process.env.VITE_API_PROXY_TARGET || backendBase,
};

process.stdout.write("==> 启动 Python 后端\n");
const backend = spawn("uv", ["run", "opendesign-backend"], {
    cwd: BACKEND_DIR,
    env: backendEnv,
    stdio: "inherit",
    detached: !IS_WIN,
});

let web = null;
let shuttingDown = false;
function shutdown(exitCode) {
    if (shuttingDown) return;
    shuttingDown = true;
    killTree(web);
    killTree(backend);
    // uvicorn 优雅关闭偶发较慢，4 秒后仍未退出就强制结束，避免 Ctrl+C 卡住。
    const force = setTimeout(() => {
        killTree(web, "SIGKILL");
        killTree(backend, "SIGKILL");
        process.exit(exitCode);
    }, 4000);
    force.unref();
    process.exitCode = exitCode;
}

process.on("SIGINT", () => shutdown(0));
process.on("SIGTERM", () => shutdown(0));
backend.on("exit", (code) => {
    if (!shuttingDown) {
        process.stderr.write(`\n[后端已退出] 退出码 ${code ?? "未知"}，正在停止前端。\n`);
        shutdown(code && code !== 0 ? code : 1);
    }
});

await waitForBackend(backend, `${backendBase}/api/health/ready`, 60_000);
if (shuttingDown) process.exit();

const ownerToken = resolveOwnerToken(dataDir);
if (!ownerToken) fail(`无法读取或生成 owner 令牌：${path.join(dataDir, "agent_owner_token")}。画布保存与生成会因 403 失败。`);
webEnv.VITE_OWNER_TOKEN = ownerToken;

process.stdout.write("==> 启动 Web 前端开发服务器\n");
web = spawn(BUN, ["run", "dev"], {
    cwd: WEB_DIR,
    env: webEnv,
    stdio: "inherit",
    detached: !IS_WIN,
});
web.on("exit", (code) => {
    if (!shuttingDown) {
        process.stderr.write(`\n[前端已退出] 退出码 ${code ?? "未知"}，正在停止后端。\n`);
        shutdown(code && code !== 0 ? code : 1);
    }
});

process.stdout.write([
    "",
    "============================================================",
    `  前端页面: http://localhost:3000`,
    `  后端接口: ${backendBase}`,
    `  OPENDESIGN_UI_BOOTSTRAP=${uiBootstrap}`,
    `  OPENDESIGN_ALLOWED_ORIGINS=${allowedOrigins.join(",")}`,
    `  VITE_OWNER_TOKEN=已从 ${path.join(dataDir, "agent_owner_token")} 读取并注入 /api/ops 代理`,
    "  按 Ctrl+C 停止全部服务。",
    "============================================================",
    "",
].join("\n"));