/**
 * Python sidecar 生命周期（等价 assistantruntime/{host,process,probe}.go + cmd/desktop/harness.go）。
 *
 * 只用 Node API，不依赖 Electron，因此可以独立对拍真实 sidecar。
 * 语义要点：**无自动重启、无退避、无次数上限**——只有 ensure() 与用户显式 restart()；
 * 探测失败在 20s grace 内报 starting，超时才 unreachable，**绝不因探测失败杀进程**。
 * stop 顺序：关 stdin（触发子进程自尽）→ SIGTERM → 5s → SIGKILL → 3s。
 */
import { type ChildProcess, spawn } from "node:child_process";
import http from "node:http";
import net from "node:net";
import { setTimeout as delay } from "node:timers/promises";

import { TIMING } from "./contracts.js";
import { buildSidecarEnv, instanceProof, isReadyProof, randomNonce } from "./sidecar-handshake.js";

export interface SidecarHealth {
  ok: boolean;
  busy?: boolean;
  model?: string;
  reason?: string;
  instance?: string;
}

export interface SidecarState {
  running: boolean;
  endpoint: string;
  launchedAt: number;
  lastError: string;
}

export interface SidecarOptions {
  command: string;
  args?: string[];
  cwd?: string;
  dataDir: string;
  storageRoot?: string;
  version: string;
  hostToken: string;
  launchToken?: string;
  uiBootstrapToken?: string;
  readyTimeoutMs?: number;
  stopGraceMs?: number;
  killGraceMs?: number;
  baseEnv?: NodeJS.ProcessEnv;
  onBootProgress?: (progress: SidecarBootProgress) => void;
}

/** sidecar 在 bind 之前发生的长任务（首次品牌迁移）按行 NDJSON 报进度。 */
export interface SidecarBootProgress {
  phase: string;
  detail?: string;
  loadedBytes?: number;
  totalBytes?: number;
  completedFiles?: number;
  totalFiles?: number;
}

/** Node 没有公开的 listener fd API；_handle.fd 是 POSIX 下取预监听 fd 的既有做法。 */
function listenerFd(server: net.Server): number {
  const handle = (server as unknown as { _handle?: { fd?: number } })._handle;
  return typeof handle?.fd === "number" && handle.fd > 2 ? handle.fd : 0;
}

function debugLog(message: string): void {
  if (process.env.OPENDESIGN_SIDECAR_DEBUG === "1") process.stderr.write(`[sidecar] ${message}\n`);
}

export class Sidecar {
  private child: ChildProcess | null = null;
  private starting: Promise<void> | null = null;
  private listener: net.Server | null = null;
  private nonce = "";
  private launchToken = "";
  private uiBootstrapToken = "";
  private port = 0;
  private endpoint = "";
  private launchedAt = 0;
  private lastError = "";
  private stopping = false;
  private stopRequested = false;
  private stopPromise: Promise<void> | null = null;
  private terminating: Promise<void> | null = null;
  private lastActivity = 0;
  private stdoutCarry = "";

  constructor(private readonly options: SidecarOptions) {}

  state(): SidecarState {
    return {
      running: this.child !== null && this.child.exitCode === null && !this.stopping,
      endpoint: this.endpoint,
      launchedAt: this.launchedAt,
      lastError: this.lastError,
    };
  }

  /**
   * 未运行则拉起并等 nonce 证明；已运行直接返回（等价 Host.Ensure 的 no-op 分支）。
   * 正在拉起时等待同一次 start，不能把「子进程已 spawn、endpoint 未写」当成已就绪。
   */
  async ensure(): Promise<boolean> {
    if (this.starting) {
      await this.starting;
      return false;
    }
    if (this.stopPromise) {
      await this.stopPromise.catch(() => {});
      return false;
    }
    if (this.state().running) return false;
    await this.start();
    return true;
  }

  /**
   * 迁移后换数据目录（等价 installStorageRuntime 重建 runtime）：只改配置，
   * 由调用方决定何时 stop/start，避免在复制途中把运行时拉起来。
   */
  reconfigure(dataDir: string): void {
    this.options.dataDir = dataDir;
  }

  /** 子进程 pid：壳要据此认领 sidecar 已 flock 的实例锁文件。 */
  pid(): number {
    return this.child?.pid ?? 0;
  }

  async restart(): Promise<void> {
    await this.stop();
    await this.start();
  }

  private async start(): Promise<void> {
    this.stopRequested = false;
    this.stopping = false;
    const run = this.startOwned();
    this.starting = run;
    try {
      await run;
    } finally {
      if (this.starting === run) this.starting = null;
    }
  }

  private async startOwned(): Promise<void> {
    this.lastError = "";
    this.endpoint = "";
    this.nonce = randomNonce();
    const listener = net.createServer();
    await new Promise<void>((resolve, reject) => {
      listener.once("error", reject);
      listener.listen(0, "127.0.0.1", () => resolve());
    });
    if (this.stopRequested) {
      listener.close();
      return;
    }
    this.listener = listener;
    const address = listener.address();
    this.port = typeof address === "object" && address ? address.port : 0;
    const fd = listenerFd(listener);
    // Node 的 stdio[i] 会把父 fd dup 到**子进程的 fd i**，等价 Go ExtraFiles[0]→fd 3。
    // 所以 env 告知的必须是子进程侧的 3，不是父进程自己的 fd 号。
    const childFd = fd ? 3 : 0;
    const launchToken = this.options.launchToken || randomNonce() + randomNonce();
    const uiBootstrapToken = this.options.uiBootstrapToken || randomNonce() + randomNonce();
    this.launchToken = launchToken;
    this.uiBootstrapToken = uiBootstrapToken;
    const env = buildSidecarEnv({
      dataDir: this.options.dataDir,
      storageRoot: this.options.storageRoot || "",
      port: this.port,
      listenFd: childFd,
      launchToken,
      uiBootstrapToken,
      nonce: this.nonce,
      opsUrl: `http://127.0.0.1:${this.port}/api`,
      hostToken: this.options.hostToken,
      version: this.options.version,
    }, this.options.baseEnv ?? process.env);
    // dev 形态（cwd=backend-py）显式挂 src：macOS uv sync 会反复给 editable .pth 打 hidden
    // 标志致 CPython 跳过（ModuleNotFoundError），不依赖 .pth 的隐藏状态。
    if (this.options.cwd && this.options.cwd.endsWith("backend-py")) {
      env.PYTHONPATH = `${this.options.cwd}/src`;
    }

    const stdio: Array<"pipe" | "ignore" | number> = ["pipe", "pipe", "pipe"];
    if (fd) stdio.push(fd);
    const child = spawn(this.options.command, this.options.args ?? [], {
      env, stdio: stdio as never,
      // POSIX 下独立进程组：超时 SIGKILL 时整组带走，避免 sidecar 衍生进程继续占用挂载卷。
      detached: process.platform !== "win32", cwd: this.options.cwd,
    });
    this.child = child;
    this.launchedAt = Date.now();
    if (fd) {
      // 监听 fd 已通过 stdio[3] 复制给子进程；父进程这份必须立刻关掉。
      // 否则 Node 的 libuv 会和子进程同时 accept()：被父进程接走的 HTTP 连接没有
      // 任何代码去读，调用方只能一直等到超时（项目列表读取失败、保存卡在「本地保存中」）。
      listener.close();
      this.listener = null;
    }
    debugLog(`spawned pid=${child.pid ?? 0} port=${this.port} fd=${childFd}`);
    child.once("error", (error) => {
      debugLog(`child error ${String(error)}`);
      if (!this.stopping && !this.stopRequested) this.lastError = `sidecar 启动失败：${error.message}`;
      if (this.child === child) {
        this.endpoint = "";
        this.child = null;
        this.closeListener();
      }
    });
    child.once("exit", (code, signal) => {
      debugLog(`child exit code=${code} signal=${signal} stopping=${this.stopping} pid=${child.pid ?? 0}`);
      if (!this.stopping && !this.stopRequested && this.child === child) {
        this.lastError = `sidecar exited code=${code} signal=${signal}`;
      }
      if (this.child === child) {
        this.endpoint = "";
        this.child = null;
        this.closeListener();
      }
    });
    child.stderr?.on("data", (chunk: Buffer) => {
      this.lastError = chunk.toString("utf8").slice(-2000);
    });
    this.lastActivity = Date.now();
    child.stdout?.on("data", (chunk: Buffer) => this.consumeStdout(chunk));

    const ready = await this.waitReady();
    if (!ready) {
      if (this.stopRequested) return;
      debugLog(`readiness failed pid=${child.pid ?? 0}; stopping child`);
      this.lastError = this.lastError || "sidecar 未在就绪超时内给出实例证明";
      // 等价 process.go:280-285 就绪失败即 stop：不能留下「活着但没有 endpoint」的子进程。
      await this.terminateChild();
      return;
    }
    if (this.stopRequested) return;
    this.endpoint = `http://127.0.0.1:${this.port}`;
    debugLog(`ready pid=${child.pid ?? 0} port=${this.port}`);
  }

  /**
   * 只认 JSON 进度行，其余（uvicorn 日志）忽略。绑定前的长任务靠它续命：
   * 就绪判定按静默时长而非总时长，否则首次品牌迁移会被误判为启动失败并杀掉进程。
   */
  private consumeStdout(chunk: Buffer): void {
    const scan = extractProgressLines(this.stdoutCarry, chunk.toString("utf8"));
    this.stdoutCarry = scan.rest;
    for (const event of scan.events) {
      this.lastActivity = Date.now();
      this.options.onBootProgress?.(event);
    }
  }

  private async waitReady(): Promise<boolean> {
    const idleMs = this.options.readyTimeoutMs ?? TIMING.sidecarReadyTimeoutMs;
    const hardDeadline = Date.now() + TIMING.sidecarReadyCapMs;
    while (Date.now() < hardDeadline) {
      if (this.child === null || this.stopRequested) return false;
      const health = await this.probe();
      if (isReadyProof(health, this.nonce)) return true;
      if (Date.now() - this.lastActivity > idleMs) return false;
      await delay(20);
    }
    return false;
  }

  /**
   * 资产反代必须注入的头。前端相对路径 /api 请求不经 fetch 包装，
   * 所以注入只能发生在协议处理器里（desktop-runtime.ts:154-156）。
   */
  proxyHeaders(): Record<string, string> {
    return {
      "X-Desktop-Token": this.launchToken,
      "X-Opendesign-Instance-Nonce": this.nonce,
      ...(this.uiBootstrapToken ? { "X-Opendesign-UI-Bootstrap": this.uiBootstrapToken } : {}),
    };
  }

  /**
   * 业务桥转发（Electron IPC 方法调用）。
   *
   * 只走 `/__desktop/bridge`：它不在 `/api` 命名空间里，协议处理器对该路径直接回 404，
   * 前端 JS 无论如何都够不到——这些方法能写用户选定的磁盘路径，必须只有持有 OS 对话框的壳能调。
   * 不设超时：上传/下载组件在 Go 里就是 IPC 阻塞调用（最长 10 分钟），由 sidecar 自己按 ctx 掐。
   */
  async bridge<T>(method: string, args: unknown[]): Promise<T> {
    if (!this.endpoint) throw new Error("工作区尚未就绪");
    const response = await requestJson({
      method: "POST",
      url: this.endpoint + "/__desktop/bridge",
      headers: { "content-type": "application/json", ...this.proxyHeaders() },
      body: JSON.stringify({ method, args }),
    });
    let envelope: { ok?: boolean; result?: T; error?: string } | null = null;
    try {
      envelope = JSON.parse(response.body) as { ok?: boolean; result?: T; error?: string };
    } catch {
      envelope = null;
    }
    if (!envelope || typeof envelope.ok !== "boolean") {
      throw new Error(`desktop_bridge_bad_response:${response.status}`);
    }
    if (!envelope.ok) throw new Error(envelope.error || "桌面桥调用失败");
    return envelope.result as T;
  }

  /** preload 的 RuntimeConfig() 形状（三字段无 omitempty，等价 app.go:23-27）。 */
  runtimeConfig(): { baseURL: string; launchToken: string; uiBootstrapToken: string; instanceNonce: string } {
    return {
      baseURL: this.endpoint ? this.endpoint + "/api" : "",
      launchToken: this.launchToken,
      uiBootstrapToken: this.uiBootstrapToken,
      instanceNonce: this.nonce,
    };
  }

  /** 探测带 nonce 与 host token；失败只返回 ok:false，绝不杀进程。 */
  async probe(): Promise<SidecarHealth> {
    if (!this.port) return { ok: false, reason: "host_unreachable" };
    try {
      const response = await requestJson({
        method: "GET",
        url: `http://127.0.0.1:${this.port}/health`,
        headers: {
          "X-Opendesign-Instance-Nonce": this.nonce,
          "X-Opendesign-Agent-Token": this.options.hostToken,
        },
        timeoutMs: 3000,
      });
      if (response.status < 200 || response.status >= 300) return { ok: false, reason: "host_unreachable" };
      return JSON.parse(response.body) as SidecarHealth;
    } catch {
      return { ok: false, reason: "host_unreachable" };
    }
  }

  /** grace 内探测失败报 starting，超时才 unreachable（等价 hostStartGrace 语义）。 */
  async healthReason(): Promise<string> {
    const health = await this.probe();
    if (health.ok) return "";
    if (!this.state().running) return "host_unreachable";
    // 迁移期间 bind 还没发生：以最后一次进度行为计时点，否则大库会被误报 unreachable。
    const idle = Date.now() - Math.max(this.launchedAt, this.lastActivity);
    return idle < (this.options.readyTimeoutMs ?? TIMING.sidecarReadyTimeoutMs) ? "host_starting" : "host_unreachable";
  }

  /**
   * 停止 sidecar 并等待进程真正退出。可重复/并发调用（退出与迁移可能同时触发）；
   * 启动尚未 spawn 完成时也会等待其收尾，绝不让 stop 返回后又有新子进程冒出来。
   */
  async stop(): Promise<void> {
    this.stopRequested = true;
    this.stopping = true;
    this.endpoint = "";
    if (!this.stopPromise) {
      const pendingStart = this.starting;
      let tracked: Promise<void>;
      tracked = this.performStop(pendingStart).finally(() => {
        if (this.stopPromise === tracked) this.stopPromise = null;
      });
      this.stopPromise = tracked;
    }
    await this.stopPromise;
  }

  private async performStop(pendingStart: Promise<void> | null): Promise<void> {
    await this.terminateChild();
    if (pendingStart) await pendingStart.catch((error) => debugLog(`pending start failed during stop: ${String(error)}`));
    // 兜底：极端时序下启动可能已在第一次 terminate 之后才完成 spawn。
    if (this.child) await this.terminateChild();
    this.closeListener();
  }

  /** 同步最后一击：仅用于 Node exit 兜底，不能等异步超时。 */
  killNow(): void {
    const child = this.child;
    if (!child) return;
    this.stopRequested = true;
    this.stopping = true;
    this.signalChild(child, "SIGKILL");
    this.child = null;
    this.endpoint = "";
    this.closeListener();
  }

  private terminateChild(): Promise<void> {
    if (this.terminating) return this.terminating;
    const child = this.child;
    if (!child) {
      this.closeListener();
      return Promise.resolve();
    }
    let tracked: Promise<void>;
    tracked = this.killChild(child).finally(() => {
      if (this.terminating === tracked) this.terminating = null;
    });
    this.terminating = tracked;
    return tracked;
  }

  private async killChild(child: ChildProcess): Promise<void> {
    this.stopping = true;
    const stopGrace = this.options.stopGraceMs ?? TIMING.sidecarStopGraceMs;
    const killGrace = this.options.killGraceMs ?? TIMING.sidecarKillGraceMs;
    debugLog(`stop requested pid=${child.pid ?? 0}`);
    try { child.stdin?.end(); } catch { /* 管道已关闭 */ }
    if (await waitForExit(child, stopGrace)) {
      this.finishStoppedChild(child);
      return;
    }
    this.signalChild(child, "SIGTERM");
    if (await waitForExit(child, stopGrace)) {
      this.finishStoppedChild(child);
      return;
    }
    this.signalChild(child, "SIGKILL");
    let exited = await waitForExit(child, killGrace);
    for (let round = 0; !exited && round < 4; round += 1) {
      debugLog(`child pid=${child.pid ?? 0} still alive after SIGKILL; retrying`);
      this.signalChild(child, "SIGKILL");
      exited = await waitForExit(child, killGrace);
    }
    if (!exited) debugLog(`child pid=${child.pid ?? 0} did not confirm exit after SIGKILL`);
    this.finishStoppedChild(child);
  }

  private finishStoppedChild(child: ChildProcess): void {
    if (this.child === child) {
      this.child = null;
      this.endpoint = "";
    }
    this.closeListener();
  }

  private signalChild(child: ChildProcess, signal: NodeJS.Signals): void {
    if (child.exitCode !== null || child.signalCode !== null || child.pid === undefined) return;
    if (process.platform !== "win32") {
      try {
        // detached 子进程自成进程组；负 pid 一次带走 sidecar 及其衍生的子进程。
        process.kill(-child.pid, signal);
        return;
      } catch (error) {
        const code = (error as NodeJS.ErrnoException).code;
        if (code === "ESRCH") return;
      }
    }
    try { child.kill(signal); } catch { /* 已退出 */ }
  }

  private closeListener(): void {
    this.listener?.close();
    this.listener = null;
  }
}

function hasExited(child: ChildProcess): boolean {
  return child.exitCode !== null || child.signalCode !== null || child.pid === undefined;
}

function waitForExit(child: ChildProcess, timeoutMs: number): Promise<boolean> {
  if (hasExited(child)) return Promise.resolve(true);
  return new Promise((resolve) => {
    let settled = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const finish = (exited: boolean) => {
      if (settled) return;
      settled = true;
      if (timer !== undefined) clearTimeout(timer);
      child.removeListener("exit", onExit);
      child.removeListener("close", onClose);
      child.removeListener("error", onError);
      resolve(exited);
    };
    const onExit = () => finish(true);
    const onClose = () => finish(true);
    const onError = () => finish(true);
    timer = setTimeout(() => finish(false), timeoutMs);
    child.once("exit", onExit);
    child.once("close", onClose);
    child.once("error", onError);
  });
}

/**
 * 控制面直连 127.0.0.1 用 Node http，与 Go 侧 probe/bridge 的 net/http 同语义。
 * 不走全局 fetch：Electron 主进程的 fetch 属于 Chromium 网络栈，长下载/网络服务
 * 切换时会整体断链，曾经把健康的 sidecar 探成不可达并触发重试杀进程。
 * 不跟随重定向（Go 探针也不跟随），非 2xx 由调用方判定。
 */
function requestJson(options: {
  method: string;
  url: string;
  headers: Record<string, string>;
  body?: string;
  timeoutMs?: number;
}): Promise<{ status: number; body: string }> {
  return new Promise((resolve, reject) => {
    const req = http.request(options.url, { method: options.method, headers: options.headers }, (res) => {
      const chunks: Buffer[] = [];
      res.on("data", (chunk: Buffer) => chunks.push(chunk));
      res.on("end", () => resolve({ status: res.statusCode ?? 0, body: Buffer.concat(chunks).toString("utf8") }));
      res.on("error", reject);
    });
    req.on("error", reject);
    if (options.timeoutMs !== undefined) {
      req.setTimeout(options.timeoutMs, () => req.destroy(new Error("request timeout")));
    }
    if (options.body !== undefined) req.write(options.body);
    req.end();
  });
}

/** 进度行与 uvicorn 日志共用 stdout：只认带 phase 字段的 JSON 行，半行留在 carry 里等下一片。 */
function extractProgressLines(carry: string, text: string): { rest: string; events: SidecarBootProgress[] } {
  const lines = (carry + text).split("\n");
  const events: SidecarBootProgress[] = [];
  for (const line of lines.slice(0, -1)) {
    const trimmed = line.trim();
    if (!trimmed.startsWith("{")) continue;
    try {
      const parsed = JSON.parse(trimmed) as Partial<SidecarBootProgress>;
      if (typeof parsed.phase === "string") events.push(parsed as SidecarBootProgress);
    } catch {
      /* 非 JSON 日志行：忽略 */
    }
  }
  return { rest: lines[lines.length - 1], events };
}

export { instanceProof, extractProgressLines };
