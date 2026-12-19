/**
 * Electron 更新 helper：与 backend/internal/desktopupdate/helper.go 的 schema=1 对齐。
 * 核心只依赖 Node，不 import Electron，也不读取 dataDir / WebView profile。
 */
import { spawn } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { randomUUID } from "node:crypto";

export const UPDATE_HELPER_FLAG = "--opendesign-update-helper";
export const APP_BUNDLE_NAME = "openDesign.app";
const DEFAULT_WAIT_MS = 120_000;

export interface HelperRequest {
  dataDir?: string;
  webViewProfileDir?: string;
  schema: number;
  parentPid: number;
  platform: string;
  targetPath: string;
  stagedPath: string;
  backupPath: string;
  preparedPath?: string;
  resultPath?: string;
  waitTimeoutSec?: number;
}

export interface RecoveryState {
  status: "failed" | "prepared" | "rolled_back" | "launched";
  phase: "validate" | "wait_parent" | "replace" | "launch" | "done";
  error?: string;
  backupPath?: string;
  restored: boolean;
  launched: boolean;
  parentExited: boolean;
}

export interface UpdateHelperPorts {
  processAlive?: (pid: number) => boolean;
  now?: () => number;
  sleep?: (ms: number) => Promise<void>;
  copyBundle?: (request: HelperRequest, destination: string) => void;
  rename?: (from: string, to: string) => void;
  remove?: (target: string) => void;
  launch?: (request: HelperRequest, args: string[]) => Promise<void>;
  writeResult?: (request: HelperRequest, state: RecoveryState) => void;
}

function messageOf(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

export function parseHelperRequestArg(argv: string[]): { found: boolean; requestPath: string } {
  for (let i = 0; i < argv.length; i += 1) {
    const arg = argv[i];
    if (arg === UPDATE_HELPER_FLAG) return { found: true, requestPath: argv[i + 1] ?? "" };
    if (arg.startsWith(`${UPDATE_HELPER_FLAG}=`)) {
      return { found: true, requestPath: arg.slice(UPDATE_HELPER_FLAG.length + 1) };
    }
  }
  return { found: false, requestPath: "" };
}

function requireAbsolute(value: unknown, field: string): string {
  if (typeof value !== "string" || value.trim() === "" || !path.posix.isAbsolute(value) || value.includes("\0")) {
    throw new Error(`更新请求路径无效: ${field}`);
  }
  return value;
}

/** 纯结构校验；不触碰磁盘。stagedPath 是解压目录，内含 openDesign.app（同 Go payloadPath）。 */
export function parseHelperRequest(value: unknown): HelperRequest {
  if (!value || typeof value !== "object" || Array.isArray(value)) throw new Error("更新请求无效");
  const raw = value as Record<string, unknown>;
  if (raw.schema !== 1) throw new Error("更新请求版本不支持");
  if (!Number.isSafeInteger(raw.parentPid) || (raw.parentPid as number) <= 0) {
    throw new Error("更新请求缺少进程信息");
  }
  const request: HelperRequest = {
    schema: 1,
    parentPid: raw.parentPid as number,
    platform: raw.platform as string,
    targetPath: requireAbsolute(raw.targetPath, "targetPath"),
    stagedPath: requireAbsolute(raw.stagedPath, "stagedPath"),
    backupPath: requireAbsolute(raw.backupPath, "backupPath"),
  };
  if (!["darwin-arm64", "darwin-amd64"].includes(request.platform)) {
    throw new Error("更新请求平台不支持");
  }
  if (path.basename(request.targetPath) !== APP_BUNDLE_NAME) {
    throw new Error("当前应用包名称不支持自动更新");
  }
  // 防止备份/暂存/结果路径互相覆盖或落入被替换的程序包。
  const target = path.resolve(request.targetPath);
  for (const candidate of [request.stagedPath, request.backupPath]) {
    const resolved = path.resolve(candidate);
    if (resolved === target || resolved.startsWith(target + path.sep) || target.startsWith(resolved + path.sep)) {
      throw new Error("更新路径不能重叠");
    }
  }
  for (const [field, key] of [["preparedPath", "preparedPath"], ["resultPath", "resultPath"]] as const) {
    if (raw[key] !== undefined && raw[key] !== "") request[field] = requireAbsolute(raw[key], key);
  }
  for (const field of ["preparedPath", "resultPath"] as const) {
    const candidate = request[field];
    if (!candidate) continue;
    const resolved = path.resolve(candidate);
    if (resolved === target || resolved.startsWith(target + path.sep) || target.startsWith(resolved + path.sep)) {
      throw new Error("更新记录路径不能与应用包重叠");
    }
  }
  if (raw.waitTimeoutSec !== undefined) {
    if (!Number.isSafeInteger(raw.waitTimeoutSec) || (raw.waitTimeoutSec as number) < 0) {
      throw new Error("更新请求等待超时无效");
    }
    request.waitTimeoutSec = raw.waitTimeoutSec as number;
  }
  return request;
}

export function stagedBundlePath(request: HelperRequest): string {
  return path.join(request.stagedPath, APP_BUNDLE_NAME);
}

export function validateStagedLayout(request: HelperRequest): void {
  const bundle = stagedBundlePath(request);
  const required = [
    [bundle, "directory"],
    [path.join(bundle, "Contents/MacOS/openDesign"), "file"],
    [path.join(bundle, "Contents/Resources/python-runtime"), "directory"],
    [path.join(bundle, "Contents/Resources/web"), "directory"],
  ] as const;
  for (const [entry, kind] of required) {
    const stat = fs.lstatSync(entry);
    if (stat.isSymbolicLink() || (kind === "directory" ? !stat.isDirectory() : !stat.isFile())) {
      throw new Error(`更新包布局无效: ${entry}`);
    }
  }
}

function exists(target: string): boolean {
  try { fs.lstatSync(target); return true; } catch { return false; }
}

export function defaultWaitForParent(request: HelperRequest, ports: UpdateHelperPorts = {}): Promise<void> {
  const timeout = (request.waitTimeoutSec ?? 0) > 0 ? request.waitTimeoutSec! * 1000 : DEFAULT_WAIT_MS;
  const now = ports.now ?? Date.now;
  const deadline = now() + timeout;
  const sleep = ports.sleep ?? ((ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms)));
  return new Promise((resolve, reject) => {
    const poll = async () => {
      let alive = true;
      if (ports.processAlive) {
        alive = ports.processAlive(request.parentPid);
      } else {
        try {
          process.kill(request.parentPid, 0);
        } catch (error) {
          const code = (error as NodeJS.ErrnoException).code;
          if (code === "ESRCH") alive = false;
          else if (code !== "EPERM") { reject(error); return; }
        }
      }
      if (!alive) { resolve(); return; }
      if (now() >= deadline) { reject(new Error("等待应用退出超时")); return; }
      await sleep(50);
      void poll();
    };
    void poll();
  });
}

function writeRecovery(request: Pick<HelperRequest, "resultPath">, state: RecoveryState): void {
  if (!request.resultPath) return;
  fs.mkdirSync(path.dirname(request.resultPath), { recursive: true, mode: 0o700 });
  const temporary = `${request.resultPath}.${process.pid}.tmp`;
  fs.writeFileSync(temporary, JSON.stringify(state) + "\n", { mode: 0o600 });
  fs.renameSync(temporary, request.resultPath);
}

async function launchInstall(request: HelperRequest, args: string[]): Promise<void> {
  await new Promise<void>((resolve, reject) => {
    const child = spawn(path.join(request.targetPath, "Contents/MacOS/openDesign"), args, {
      cwd: path.dirname(request.targetPath),
      detached: true,
      stdio: "ignore",
    });
    child.once("error", reject);
    child.once("spawn", () => { child.unref(); resolve(); });
  });
}

function restoreBackup(request: HelperRequest, ports: UpdateHelperPorts): void {
  const rename = ports.rename ?? fs.renameSync;
  const remove = ports.remove ?? ((target: string) => fs.rmSync(target, { recursive: true, force: true }));
  if (!exists(request.backupPath)) {
    if (exists(request.targetPath)) return;
    throw new Error("没有可还原的程序备份");
  }
  const failed = `${request.targetPath}.opendesign-failed`;
  remove(failed);
  if (exists(request.targetPath)) rename(request.targetPath, failed);
  try {
    rename(request.backupPath, request.targetPath);
    remove(failed);
  } catch (error) {
    // 还原失败时尽量把失败版本放回，避免用户只剩空目录。
    if (!exists(request.targetPath) && exists(failed)) rename(failed, request.targetPath);
    throw error;
  }
}

export async function executeUpdateHelper(
  request: HelperRequest,
  argv: string[] = [],
  ports: UpdateHelperPorts = {},
): Promise<RecoveryState> {
  const state: RecoveryState = {
    status: "failed", phase: "validate", backupPath: request.backupPath,
    restored: false, launched: false, parentExited: false,
  };
  const writeResult = ports.writeResult ?? writeRecovery;
  const record = () => writeResult(request, { ...state });
  const rename = ports.rename ?? fs.renameSync;
  const remove = ports.remove ?? ((target: string) => fs.rmSync(target, { recursive: true, force: true }));
  const relaunchArgs: string[] = [];
  for (let i = 0; i < argv.length; i += 1) {
    if (argv[i] === UPDATE_HELPER_FLAG) { i += 1; continue; }
    if (argv[i].startsWith(`${UPDATE_HELPER_FLAG}=`)) continue;
    relaunchArgs.push(argv[i]);
  }
  try {
    validateStagedLayout(request);
    if (request.preparedPath) {
      fs.mkdirSync(path.dirname(request.preparedPath), { recursive: true, mode: 0o700 });
      fs.writeFileSync(request.preparedPath, "ok\n", { mode: 0o600 });
    }
    state.status = "prepared";
    state.phase = "wait_parent";
    record();
    await defaultWaitForParent(request, ports);
    state.parentExited = true;
    state.phase = "replace";
    record();

    // 同卷先完整复制，再两次 rename；target 被移走的窗口尽可能短。
    fs.mkdirSync(path.dirname(request.backupPath), { recursive: true, mode: 0o700 });
    if (exists(request.backupPath)) throw new Error("更新备份路径已存在");
    const temporary = path.join(path.dirname(request.targetPath), `.${APP_BUNDLE_NAME}.update-${randomUUID()}`);
    remove(temporary);
    try {
      if (ports.copyBundle) ports.copyBundle(request, temporary);
      else fs.cpSync(stagedBundlePath(request), temporary, { recursive: true, verbatimSymlinks: true });
      rename(request.targetPath, request.backupPath);
      rename(temporary, request.targetPath);
    } finally {
      remove(temporary);
    }

    state.phase = "launch";
    record();
    await (ports.launch ?? launchInstall)(request, relaunchArgs);
    state.launched = true;
    state.status = "launched";
    state.phase = "done";
    record();
    return state;
  } catch (error) {
    state.error = messageOf(error);
    state.status = "failed";
    if (state.phase === "replace" || state.phase === "launch") {
      try {
        restoreBackup(request, ports);
        state.restored = true;
        state.status = "rolled_back";
        // 替换或新版本启动失败：恢复旧版本后都重新拉起。
        await (ports.launch ?? launchInstall)(request, relaunchArgs);
        state.launched = true;
      } catch (rollbackError) {
        state.error += `; 回滚失败: ${messageOf(rollbackError)}`;
      }
    }
    state.phase = "done";
    record();
    return state;
  }
}

export async function waitForPreparedUpdate(dataDir: string, afterMs = Date.now(), timeoutMs = 15_000): Promise<string> {
  const root = path.join(dataDir, "cache", "updates");
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    let entries: fs.Dirent[] = [];
    try { entries = await fs.promises.readdir(root, { withFileTypes: true }); } catch { entries = []; }
    const candidates = entries.filter((entry) => entry.isDirectory() && entry.name.startsWith("install-"))
      .map((entry) => path.join(root, entry.name))
      .sort();
    for (const directory of candidates.reverse()) {
      try {
        if ((await fs.promises.stat(path.join(directory, "request.json"))).mtimeMs < afterMs - 1000) continue;
      } catch { continue; }
      const prepared = path.join(directory, "prepared");
      try {
        await fs.promises.access(prepared);
        return directory;
      } catch { /* helper 仍在校验暂存包 */ }
    }
    await new Promise<void>((resolve) => setTimeout(resolve, 50));
  }
  throw new Error("更新助手未能在超时前完成安装准备");
}

export async function runUpdateHelperRequestFile(
  requestPath: string,
  argv: string[] = [],
  ports: UpdateHelperPorts = {},
): Promise<RecoveryState | null> {
  if (!requestPath) throw new Error("缺少更新请求文件");
  let value: unknown;
  try {
    value = JSON.parse(fs.readFileSync(requestPath, "utf8"));
  } catch (error) {
    throw new Error(`读取更新请求失败: ${messageOf(error)}`);
  }
  let request: HelperRequest;
  try {
    request = parseHelperRequest(value);
  } catch (error) {
    // schema/字段校验失败也留下诊断记录，但只写请求中合法的绝对 resultPath。
    const resultPath = value && typeof value === "object" ? (value as Record<string, unknown>).resultPath : undefined;
    if (typeof resultPath === "string" && path.posix.isAbsolute(resultPath) && !resultPath.includes("\0")) {
      writeRecovery({ resultPath }, {
        status: "failed", phase: "done", error: messageOf(error),
        restored: false, launched: false, parentExited: false,
      });
    }
    throw error;
  }
  const lockPath = `${requestPath}.lock`;
  let lock: number | undefined;
  for (let attempt = 0; attempt < 2; attempt += 1) {
    try {
      lock = fs.openSync(lockPath, "wx", 0o600);
      fs.writeFileSync(lock, String(process.pid));
      break;
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code !== "EEXIST") throw error;
      let owner = 0;
      try { owner = Number(fs.readFileSync(lockPath, "utf8")); } catch { /* 竞争中的空锁文件 */ }
      let alive = Number.isSafeInteger(owner) && owner > 0;
      if (alive) {
        try { process.kill(owner, 0); } catch (probe) {
          if ((probe as NodeJS.ErrnoException).code === "ESRCH") alive = false;
        }
      }
      if (!alive) { fs.rmSync(lockPath, { force: true }); continue; }
      throw new Error("另一个更新助手正在安装，请等待其完成");
    }
  }
  if (lock === undefined) throw new Error("无法获取更新安装锁");
  try {
    return await executeUpdateHelper(request, argv, ports);
  } finally {
    fs.closeSync(lock);
    fs.rmSync(lockPath, { force: true });
  }
}
