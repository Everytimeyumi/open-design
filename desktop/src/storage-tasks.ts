/**
 * 存储维护短进程（等价 cmd/desktop/storage.go 里必须由「无活动运行时」完成的那半段）。
 *
 * 纯 sidecar 拓扑下没有可以在同进程里 stop 的 HTTP 服务，所以复制/清理交给
 * `python -m opendesign_backend.storage_cli`：壳负责停 sidecar → 跑短进程 → 按结果换目录重启，
 * 并把进度留在 status() 里供 StorageMigrationStatus 轮询（等价 a.migrationProgress）。
 * 合同与 Go 一致：进度 6 字段全形、结果只认 `{"result":...}` 信封、退出码非 0 即抛业务文案。
 */
import { type ChildProcess, spawn } from "node:child_process";

import type { DesktopMigrationProgress, DesktopStorageUsage } from "./contracts.js";

const MIGRATING_MESSAGE = "数据正在迁移，请等待完成";
const BUSY_MESSAGE = "存储操作正在进行，请等待完成";

export interface StorageReceipt {
  dataDir: string;
  previousDir: string;
  previousFiles: Record<string, string>;
}

export interface MigrateOutcome extends StorageReceipt {
  usage: DesktopStorageUsage;
}

interface ResultEnvelope {
  ok?: boolean;
  error?: string;
  [key: string]: unknown;
}

interface SpawnOutcome {
  code: number | null;
  envelope: ResultEnvelope;
  stderr: string;
}

export interface StorageTasksOptions {
  /** 与 sidecar 同一个解释器：存储实现只能有一份，否则指针格式会分叉。 */
  command: string;
  module?: string;
  prefixArgs?: string[];
  cwd?: string;
  env?: NodeJS.ProcessEnv;
  /** 壳自身 argv，CLI 据此否决 --data-dir / CANVAS_DESKTOP_DATA_DIR 下的迁移。 */
  argv?: string[];
  executablePath?: string;
}

/** Go 的空 Progress 是零值结构体；前端按 phase 是否为空判断「当前没在迁移」。 */
export function emptyProgress(): DesktopMigrationProgress {
  return {
    phase: "" as DesktopMigrationProgress["phase"], detail: "",
    loadedBytes: 0, totalBytes: 0, completedFiles: 0, totalFiles: 0,
  };
}

export class StorageTasks {
  private progress: DesktopMigrationProgress = emptyProgress();
  private running: ChildProcess | null = null;

  constructor(private readonly options: StorageTasksOptions) {}

  status(): DesktopMigrationProgress {
    return { ...this.progress };
  }

  /** 等价 a.migrationCancel：退出应用时打断复制，短进程自己清私有 stage。 */
  cancel(): void {
    this.running?.kill("SIGTERM");
  }

  /** 只读用量：Go 的 StorageSettings 不抢 migrationMu，轮询不能被进行中的迁移挡住。 */
  async settings(): Promise<DesktopStorageUsage> {
    const envelope = await this.exec("usage", {});
    return envelope.usage as DesktopStorageUsage;
  }

  /** 清理原目录：Go 要求运行时已就绪，所以 sidecar 保持运行，只与其它存储操作互斥。 */
  async cleanup(): Promise<DesktopStorageUsage> {
    const envelope = await this.exec("cleanup", {}, { exclusive: true });
    return envelope.usage as DesktopStorageUsage;
  }

  /** 复制+核对，**不写指针**；壳在新目录开库成功后再 commit（照搬 Go 的顺序）。 */
  async migrate(target: string): Promise<MigrateOutcome> {
    this.progress = { ...emptyProgress(), phase: "preparing", detail: "正在停止后台任务并保存工作区" };
    const envelope = await this.exec("migrate", { "--target": target }, { exclusive: true, exeDir: true });
    // 后续阶段沿用复制结束时的计数，只换文案（等价 Go 复用 a.migrationProgress）。
    this.progress = { ...this.progress, phase: "processing", detail: "正在打开新目录并恢复工作区" };
    return envelope as unknown as MigrateOutcome;
  }

  /** done 由壳在最后一步设置：短进程不广播 done，避免两处抢话。 */
  finishMigration(): void {
    this.progress = { ...this.progress, phase: "done", detail: "迁移完成，正在重新载入" };
  }

  async commit(receipt: StorageReceipt): Promise<DesktopStorageUsage> {
    const envelope = await this.exec("commit", {}, { exclusive: true, stdin: JSON.stringify(receipt) });
    return envelope.usage as DesktopStorageUsage;
  }

  /** 指针可能已指向坏目录时的兜底：等价 storage.go:158 把指针强制写回原目录。 */
  async resetPointer(to: string): Promise<void> {
    await this.exec("reset-pointer", { "--to": to }, { exclusive: true });
  }

  private exec(command: string, flags: Record<string, string>,
               opts: { exclusive?: boolean; exeDir?: boolean; stdin?: string } = {}): Promise<ResultEnvelope> {
    if (opts.exclusive && this.running) return Promise.reject(new Error(command === "migrate" ? MIGRATING_MESSAGE : BUSY_MESSAGE));
    const argv = [...(this.options.prefixArgs ?? []), "-m",
      this.options.module ?? "opendesign_backend.storage_cli", command];
    for (const [flag, value] of Object.entries(flags)) argv.push(flag, value);
    argv.push("--argv", JSON.stringify(this.options.argv ?? []));
    if (opts.exeDir) argv.push("--exe-dir", this.options.executablePath ?? "");
    return this.spawn(argv, opts.stdin ?? "").then((outcome) => {
      if (!outcome.envelope.ok) {
        const suffix = outcome.stderr ? `\n${outcome.stderr}` : "";
        throw new Error(outcome.envelope.error || `存储操作未完成（退出码 ${outcome.code ?? "未知"}）${suffix}`);
      }
      return outcome.envelope;
    });
  }

  private spawn(argv: string[], stdin: string): Promise<SpawnOutcome> {
    const child = spawn(this.options.command, argv, {
      env: (this.options.env ?? process.env) as NodeJS.ProcessEnv,
      cwd: this.options.cwd,
      stdio: [stdin ? "pipe" : "ignore", "pipe", "pipe"],
    });
    if (stdin) child.stdin?.end(stdin);
    this.running = child;
    let carry = "";
    let stderr = "";
    let envelope: ResultEnvelope = {};
    child.stdout?.on("data", (chunk: Buffer) => {
      const scan = scanLines(carry, chunk.toString("utf8"));
      carry = scan.rest;
      for (const event of scan.events) {
        // 结果行是 `{"result":{...}}` 信封：取**内层**，否则 ok/error 永远读不到。
        if (event.result) envelope = event.result as ResultEnvelope;
        else this.progress = toProgress(event);
      }
    });
    child.stderr?.on("data", (chunk: Buffer) => { stderr = (stderr + chunk.toString("utf8")).slice(-4000); });
    return new Promise((resolve) => {
      const settle = (code: number | null, failure?: Error) => {
        if (this.running === child) this.running = null;
        resolve(failure
          ? { code, envelope: { ok: false, error: `无法启动存储进程：${failure.message}` }, stderr }
          : { code, envelope, stderr });
      };
      child.once("close", (code) => settle(code));
      child.once("error", (error) => settle(-1, error));
    });
  }
}

function toProgress(event: Record<string, unknown>): DesktopMigrationProgress {
  return {
    phase: (event.phase as DesktopMigrationProgress["phase"]) || "processing",
    detail: String(event.detail ?? ""),
    loadedBytes: Number(event.loadedBytes ?? 0),
    totalBytes: Number(event.totalBytes ?? 0),
    completedFiles: Number(event.completedFiles ?? 0),
    totalFiles: Number(event.totalFiles ?? 0),
  };
}

/**
 * 逐行 NDJSON。不能复用 sidecar 的 extractProgressLines：它只认带 phase 的启动进度，
 * 会把 `{"result":...}` 信封当噪声丢掉，而结果正是这里唯一需要的东西。
 */
function scanLines(carry: string, text: string): { rest: string; events: Array<Record<string, unknown>> } {
  const lines = (carry + text).split("\n");
  const events: Array<Record<string, unknown>> = [];
  for (const line of lines.slice(0, -1)) {
    const trimmed = line.trim();
    if (!trimmed.startsWith("{")) continue;
    try {
      events.push(JSON.parse(trimmed) as Record<string, unknown>);
    } catch {
      /* 非 JSON 日志行：忽略 */
    }
  }
  return { rest: lines[lines.length - 1], events };
}
