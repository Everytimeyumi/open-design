import { describe, expect, test } from "bun:test";

import { ShutdownCoordinator, type QuitApp, type QuitEvent } from "../src/shutdown.js";

class FakeApp implements QuitApp {
  private beforeQuit: Array<(event: QuitEvent) => void> = [];
  private windowAllClosed: Array<() => void> = [];
  quitCalls = 0;
  exits: number[] = [];
  order: string[] = [];

  on(event: "before-quit", listener: (event: QuitEvent) => void): unknown;
  on(event: "window-all-closed", listener: () => void): unknown;
  on(event: "before-quit" | "window-all-closed", listener: ((event: QuitEvent) => void) | (() => void)): unknown {
    if (event === "before-quit") this.beforeQuit.push(listener as (event: QuitEvent) => void);
    else this.windowAllClosed.push(listener as () => void);
    return this;
  }

  quit(): void {
    this.quitCalls += 1;
    this.order.push("quit");
    this.fireBeforeQuit();
  }

  exit(code: number): void {
    this.exits.push(code);
    this.order.push(`exit:${code}`);
  }

  fireBeforeQuit(event: QuitEvent = { preventDefault() { /* 由调用方覆盖 */ } }): boolean {
    let prevented = false;
    const current: QuitEvent = {
      preventDefault: () => {
        prevented = true;
        event.preventDefault();
      },
    };
    for (const listener of this.beforeQuit) listener(current);
    this.order.push(prevented ? "prevented" : "quit-allowed");
    return prevented;
  }

  fireWindowAllClosed(): void {
    for (const listener of this.windowAllClosed) listener();
  }
}

describe("退出协调", () => {
  test("before-quit 等待 sidecar 停止完成后再退出，重复触发仍 preventDefault", async () => {
    const app = new FakeApp();
    let releaseStop!: () => void;
    const stopGate = new Promise<void>((resolve) => { releaseStop = resolve; });
    const coordinator = new ShutdownCoordinator(app, {
      cancelStorage: () => { app.order.push("cancel-storage"); },
      stopSidecar: async () => {
        app.order.push("stop-start");
        await stopGate;
        app.order.push("stop-done");
      },
      releaseLock: () => { app.order.push("release-lock"); },
    });
    coordinator.install();

    expect(app.fireBeforeQuit()).toBe(true);
    expect(app.exits).toEqual([]);
    expect(app.order).toEqual(["cancel-storage", "stop-start", "prevented"]);

    // 清理进行中再次 before-quit：必须仍然拦住 Electron，且不能重复启动停止流程。
    expect(app.fireBeforeQuit()).toBe(true);
    expect(app.order.filter((entry) => entry === "stop-start")).toHaveLength(1);

    const done = coordinator.shutdown(0);
    expect(coordinator.isClosing).toBe(true);
    releaseStop();
    await done;

    expect(app.exits).toEqual([0]);
    expect(app.order).toEqual([
      "cancel-storage", "stop-start", "prevented", "prevented",
      "stop-done", "release-lock", "exit:0",
    ]);
  });

  test("window-all-closed 走正常 quit 并在清理后退出", async () => {
    const app = new FakeApp();
    const coordinator = new ShutdownCoordinator(app, {
      stopSidecar: async () => { app.order.push("stop"); },
      cancelStorage: () => { app.order.push("cancel-storage"); },
      releaseLock: () => { app.order.push("release-lock"); },
    });
    coordinator.install();

    app.fireWindowAllClosed();
    expect(app.quitCalls).toBe(1);
    await coordinator.shutdown(0);

    expect(app.exits).toEqual([0]);
    expect(app.order).toEqual(["quit", "cancel-storage", "stop", "prevented", "release-lock", "exit:0"]);
  });

  test("重复信号不会提前退出且只停一次 sidecar", async () => {
    const app = new FakeApp();
    let stopCalls = 0;
    let releaseStop!: () => void;
    const stopGate = new Promise<void>((resolve) => { releaseStop = resolve; });
    const coordinator = new ShutdownCoordinator(app, {
      stopSidecar: async () => {
        stopCalls += 1;
        await stopGate;
        app.order.push("stop-done");
      },
      releaseLock: () => { app.order.push("release-lock"); },
    });
    coordinator.install();

    coordinator.handleSignal("SIGTERM");
    expect(app.quitCalls).toBe(1);
    expect(app.fireBeforeQuit()).toBe(true);
    expect(app.exits).toEqual([]);
    coordinator.handleSignal("SIGTERM");
    expect(stopCalls).toBe(1);
    expect(app.exits).toEqual([]);
    expect(app.order).toContain("prevented");

    releaseStop();
    await coordinator.shutdown(0);
    expect(app.exits).toEqual([0]);
    expect(stopCalls).toBe(1);
  });

  test("sidecar 停止抛错仍释放锁并按指定退出码退出", async () => {
    const app = new FakeApp();
    const logs: string[] = [];
    const coordinator = new ShutdownCoordinator(app, {
      stopSidecar: async () => { throw new Error("boom"); },
      releaseLock: () => { app.order.push("release-lock"); },
      log: (message) => { logs.push(message); },
    });
    coordinator.install();

    await coordinator.shutdown(1, "bootstrap failed");
    expect(app.exits).toEqual([1]);
    expect(app.order).toEqual(["release-lock", "exit:1"]);
    expect(logs.some((line) => line.includes("stop sidecar failed"))).toBe(true);
  });
});