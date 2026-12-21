#!/usr/bin/env bun
/**
 * 一键打包桌面端（macOS / Windows / Linux 通用，由 bun 运行）。
 *
 * 流程：安装依赖 → 构建 Web 产物 → 打包 Python sidecar（含 plugin-packages）→ 编译 Electron 壳
 * → electron-builder 生成安装包（默认）或未打包目录（--dir）。
 *
 * 用法：
 *   bun scripts/package-desktop.mjs           生成当前平台安装包（mac: dmg / win: nsis / linux: deb）
 *   bun scripts/package-desktop.mjs --dir     只生成未打包目录（与 --pack 等价）
 *   bun scripts/package-desktop.mjs --installer  生成安装包（默认行为）
 *
 * 说明：Python sidecar 运行时必须在目标平台原生构建，因此脚本只打包当前操作系统；
 * 要得到 Windows 安装包请在 Windows 上运行本脚本，macOS 安装包请在 macOS 上运行。
 */
import { spawnSync } from "node:child_process";
import { existsSync, readdirSync, statSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const WEB_DIR = path.join(ROOT, "web");
const BACKEND_DIR = path.join(ROOT, "backend-py");
const DESKTOP_DIR = path.join(ROOT, "desktop");
const IS_WIN = process.platform === "win32";
const BUN = process.execPath;

function fail(message, code = 1) {
    process.stderr.write(`\n[打包失败] ${message}\n`);
    process.exit(code);
}

function usage() {
    process.stdout.write([
        "用法: bun scripts/package-desktop.mjs [--installer | --dir]",
        "  --installer  生成当前平台安装包（默认；macOS dmg / Windows nsis / Linux deb）",
        "  --dir        只生成未打包的应用目录 desktop/release/<platform>",
        "",
        "跨平台说明：请在目标操作系统上分别运行本脚本（Windows 安装包需在 Windows 上构建）。",
        "",
    ].join("\n"));
}

function runChecked(command, args, cwd, extraEnv = {}) {
    process.stdout.write(`==> ${path.basename(command)} ${args.map((a) => (a.length > 60 ? "…" : a)).join(" ")}\n`);
    const result = spawnSync(command, args, {
        cwd,
        stdio: "inherit",
        env: { ...process.env, ...extraEnv },
    });
    if (result.error) fail(`无法执行 ${command}: ${result.error.message}`);
    if (result.status !== 0) fail(`${path.basename(command)} 执行失败（退出码 ${result.status}），工作目录：${cwd}`);
}

function requireCommand(command, hint, probeArgs = ["--version"]) {
    const probe = spawnSync(command, probeArgs, { encoding: "utf8" });
    if (probe.error || probe.status !== 0) {
        const detail = (probe.error?.message || probe.stderr || probe.stdout || "").trim().split("\n")[0];
        fail(`未找到 ${command}${detail ? `（${detail}）` : ""}。${hint}`);
    }
}

function nativeTarget() {
    if (process.platform === "darwin") return process.arch === "arm64" ? "darwin-arm64" : "darwin-amd64";
    if (process.platform === "win32") return process.arch === "x64" ? "windows-amd64" : `windows-${process.arch}`;
    if (process.platform === "linux") return process.arch === "x64" ? "linux-amd64" : `linux-${process.arch}`;
    return `${process.platform}-${process.arch}`;
}

const SUPPORTED_TARGETS = new Set(["darwin-arm64", "darwin-amd64", "windows-amd64", "linux-amd64"]);

function parseVersion(text) {
    const match = /v?(\d+)\.(\d+)\.(\d+)/.exec(text || "");
    return match ? [Number(match[1]), Number(match[2]), Number(match[3])] : [0, 0, 0];
}

function compareVersion(a, b) {
    for (let i = 0; i < 3; i += 1) if (a[i] !== b[i]) return a[i] - b[i];
    return 0;
}

/** electron-builder 是 Node CLI：优先用本机 Node ≥ 20，macOS 上会继续查找 nvm 中的高版本。 */
function resolveNode() {
    const candidates = [];
    const addCandidate = (command) => {
        const probe = spawnSync(command, ["--version"], { encoding: "utf8" });
        if (probe.error || probe.status !== 0) return;
        const versionText = probe.stdout.trim();
        candidates.push({ command, versionText, version: parseVersion(versionText) });
    };
    addCandidate("node");
    if (!IS_WIN) {
        const nvmRoot = path.join(os.homedir(), ".nvm", "versions", "node");
        if (existsSync(nvmRoot)) {
            for (const entry of readdirSync(nvmRoot)) {
                const candidate = path.join(nvmRoot, entry, "bin", "node");
                if (existsSync(candidate)) addCandidate(candidate);
            }
        }
    }
    candidates.sort((a, b) => compareVersion(b.version, a.version));
    const modern = candidates.find((item) => item.version[0] >= 20);
    if (modern) return modern;
    const usable = candidates.find((item) => item.version[0] >= 18);
    if (usable) {
        process.stdout.write(`[提示] 当前 Node 为 ${usable.versionText}，electron-builder 可运行但建议升级到 Node 20+。\n`);
        return usable;
    }
    fail("未找到 Node.js 18+（推荐 20+）。electron-builder 需要 Node 运行，请先安装 Node.js。");
}

// ---- 参数解析 ----
const PACKAGING_STARTED_AT = Date.now();
let mode = "installer";
for (const raw of process.argv.slice(2)) {
    const arg = raw.trim();
    if (arg === "--dir" || arg === "--pack") mode = "dir";
    else if (arg === "--installer" || arg === "--dist") mode = "installer";
    else if (arg === "--help" || arg === "-h") { usage(); process.exit(0); }
    else fail(`未知参数：${raw}\n\n${usage().trim()}`, 2);
}

// ---- 平台校验 ----
const target = nativeTarget();
const requested = (process.env.OPENDESIGN_DIST_PLATFORM || "").trim();
if (requested && requested !== target) {
    fail(`当前系统只能构建原生目标 ${target}，不能构建 ${requested}。\nPython sidecar 运行时需要目标平台原生解释器，请到对应系统上运行本脚本。`, 2);
}
if (!SUPPORTED_TARGETS.has(target)) {
    fail(`不支持的平台/架构：${target}（支持：${[...SUPPORTED_TARGETS].join("、")}）。`, 2);
}

// ---- 工具与依赖检查 ----
requireCommand("uv", "请先安装 uv：https://docs.astral.sh/uv/");
if (IS_WIN) requireCommand("powershell", "Windows 需要 PowerShell 来运行 scripts/package-python-sidecar.ps1。", ["-NoProfile", "-NonInteractive", "-Command", "exit 0"]);
else requireCommand("bash", "需要 bash 来运行 scripts/package-python-sidecar.sh。");

if (!existsSync(path.join(WEB_DIR, "node_modules"))) {
    process.stdout.write("==> 安装 Web 依赖\n");
    runChecked(BUN, ["install", "--frozen-lockfile"], WEB_DIR);
}
if (!existsSync(path.join(DESKTOP_DIR, "node_modules"))) {
    process.stdout.write("==> 安装桌面端依赖\n");
    runChecked(BUN, ["install", "--frozen-lockfile"], DESKTOP_DIR);
}
const backendVenv = IS_WIN
    ? path.join(BACKEND_DIR, ".venv", "Scripts", "opendesign-backend.exe")
    : path.join(BACKEND_DIR, ".venv", "bin", "opendesign-backend");
if (!existsSync(backendVenv)) {
    process.stdout.write("==> 同步后端依赖\n");
    runChecked("uv", ["sync", "--frozen"], BACKEND_DIR);
}

// ---- 1. 构建 Web 产物 ----
// 直接调用 bun 运行 tsc / vite，不依赖系统默认 Node 版本（Node 19 无法运行 TypeScript 7）。
process.stdout.write("\n==> [1/4] 类型检查并构建 Web 前端\n");
runChecked(BUN, ["node_modules/typescript/bin/tsc", "--noEmit"], WEB_DIR);
runChecked(BUN, ["node_modules/vite/bin/vite.js", "build"], WEB_DIR);

// ---- 2. 打包 Python sidecar ----
process.stdout.write("\n==> [2/4] 打包 Python sidecar 运行时\n");
if (IS_WIN) {
    runChecked("powershell", [
        "-NoProfile", "-ExecutionPolicy", "Bypass",
        "-File", path.join(ROOT, "scripts", "package-python-sidecar.ps1"),
    ], ROOT, { OPENDESIGN_DIST_PLATFORM: target });
} else {
    runChecked("bash", [path.join(ROOT, "scripts", "package-python-sidecar.sh")], ROOT, { OPENDESIGN_DIST_PLATFORM: target });
}

// ---- 3. 编译 Electron 主进程与预加载脚本 ----
process.stdout.write("\n==> [3/4] 编译桌面壳\n");
runChecked(BUN, ["node_modules/typescript/bin/tsc", "--noEmit"], DESKTOP_DIR);
runChecked(BUN, [
    "node_modules/esbuild/bin/esbuild", "src/main.ts", "--bundle", "--platform=node", "--format=esm",
    "--outfile=dist/main.js", "--external:electron", "--packages=external",
], DESKTOP_DIR);
runChecked(BUN, [
    "node_modules/esbuild/bin/esbuild", "preload/index.ts", "--bundle", "--platform=node", "--format=cjs",
    "--outfile=dist/preload.cjs", "--external:electron",
], DESKTOP_DIR);

// ---- 4. electron-builder 生成产物 ----
process.stdout.write("\n==> [4/4] electron-builder 生成产物\n");
const node = resolveNode();
const builderCli = path.join(DESKTOP_DIR, "node_modules", "electron-builder", "cli.js");
const builderArgs = [builderCli];
if (mode === "dir") builderArgs.push("--dir");
else if (process.platform === "darwin") builderArgs.push("--mac", "dmg");
else if (process.platform === "win32") builderArgs.push("--win", "nsis");
else builderArgs.push("--linux", "deb");
runChecked(node.command, builderArgs, DESKTOP_DIR, { CSC_IDENTITY_AUTO_DISCOVERY: "false" });

// ---- 汇总产物 ----
const releaseDir = path.join(DESKTOP_DIR, "release");
function listArtifacts(dir, depth = 0, out = []) {
    if (depth > 1 || !existsSync(dir)) return out;
    for (const entry of readdirSync(dir)) {
        const full = path.join(dir, entry);
        const stat = statSync(full);
        // 只汇总本次运行生成的产物，避免列出 release 目录里上次构建留下的旧文件。
        if (stat.mtimeMs < PACKAGING_STARTED_AT - 2000) continue;
        if (stat.isDirectory()) {
            if (entry.endsWith(".app") || depth >= 1) out.push(`${path.relative(ROOT, full)}/`);
            else if (entry.startsWith("win-unpacked") || entry.startsWith("linux-unpacked")) out.push(`${path.relative(ROOT, full)}/`);
            else listArtifacts(full, depth + 1, out);
        } else if (/\.(dmg|exe|deb|msi|zip|AppImage|blockmap|yml)$/.test(entry)) {
            out.push(`${path.relative(ROOT, full)} (${(stat.size / 1024 / 1024).toFixed(1)} MiB)`);
        }
    }
    return out;
}
process.stdout.write(`\n打包完成（目标 ${target}，模式 ${mode === "dir" ? "未打包目录" : "安装包"}）：\n`);
for (const item of listArtifacts(releaseDir)) process.stdout.write(`  - ${item}\n`);
if (process.platform === "darwin") {
    process.stdout.write(`  可运行应用：desktop/release/mac-arm64/openDesign.app\n`);
}