/**
 * 退出协调（不依赖 Electron，可脱离 GUI 单测）。
 *
 * 所有退出入口（window-all-closed、before-quit、SIGTERM/SIGINT/SIGHUP、启动失败）
 * 汇入同一份幂等清理流程：取消存储短进程 → 等待 sidecar 真正退出 → 释放实例锁 → app.exit。
 * before-quit 每次都 preventDefault：清理期间重复触发 quit（重复信号/重复 Cmd+Q）
 * 也不能让 Electron 提前退出，否则 sidecar 会以孤儿进程存活并占住挂载卷。
 */
export interface QuitEvent {
  preventDefault(): void;
}

export interface QuitApp {
  on(event: "before-quit", listener: (event: QuitEvent) => void): unknown;
  on(event: "window-all-closed", listener: () => void): unknown;
  quit(): void;
  exit(code: number): void;
}

export interface ShutdownPorts {
  stopSidecar(): Promise<void>;
  cancelStorage?(): void;
  releaseLock?(): void;
  log?(message: string): void;
}

export class ShutdownCoordinator {
  private closing = false;
  private shutdownPromise: Promise<void> | null = null;

  constructor(private readonly app: QuitApp, private readonly ports: ShutdownPorts) {}

  get isClosing(): boolean {
    return this.closing;
  }

  install(): void {
    this.app.on("window-all-closed", () => {
      this.app.quit();
    });
    this.app.on("before-quit", (event) => {
      event.preventDefault();
      void this.begin("before-quit", 0);
    });
  }

  /** 信号入口：保持监听并收敛到同一清理流程，重复信号不落入默认的立即终止。 */
  handleSignal(signal: string): void {
    void this.begin(`signal ${signal}`, 0);
    this.app.quit();
  }

  /** 启动失败等非 before-quit 路径：先清理干净，再以指定退出码退出。 */
  shutdown(code: number, reason = "shutdown"): Promise<void> {
    return this.begin(reason, code);
  }

  private begin(reason: string, exitCode: number): Promise<void> {
    if (this.shutdownPromise) return this.shutdownPromise;
    this.closing = true;
    this.log(`shutdown requested (${reason})`);
    this.shutdownPromise = this.run(exitCode);
    return this.shutdownPromise;
  }

  private async run(exitCode: number): Promise<void> {
    try {
      try {
        this.ports.cancelStorage?.();
      } catch (error) {
        this.log(`cancel storage failed: ${String(error)}`);
      }
      try {
        await this.ports.stopSidecar();
      } catch (error) {
        this.log(`stop sidecar failed: ${String(error)}`);
      }
    } finally {
      try {
        this.ports.releaseLock?.();
      } catch (error) {
        this.log(`release lock failed: ${String(error)}`);
      }
      this.app.exit(exitCode);
    }
  }

  private log(message: string): void {
    this.ports.log?.(message);
  }
}