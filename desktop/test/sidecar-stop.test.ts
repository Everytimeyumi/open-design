import { afterEach, describe, expect, test } from "bun:test";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

import { Sidecar } from "../src/sidecar.js";

const sidecars: Sidecar[] = [];
const dirs: string[] = [];

afterEach(async () => {
  for (const sidecar of sidecars.splice(0)) sidecar.killNow();
  for (const dir of dirs.splice(0)) fs.rmSync(dir, { recursive: true, force: true });
});

function tempDir(prefix: string): string {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), prefix));
  dirs.push(dir);
  return dir;
}

function makeSidecar(dir: string, options: { command: string; args?: string[]; readyTimeoutMs?: number; stopGraceMs?: number; killGraceMs?: number }): Sidecar {
  const sidecar = new Sidecar({
    command: options.command,
    args: options.args,
    dataDir: dir,
    version: "0.0.0-test",
    hostToken: "host-token",
    readyTimeoutMs: options.readyTimeoutMs ?? 60_000,
    stopGraceMs: options.stopGraceMs ?? 120,
    killGraceMs: options.killGraceMs ?? 120,
  });
  sidecars.push(sidecar);
  return sidecar;
}

async function waitFor(check: () => boolean, timeoutMs = 5_000): Promise<void> {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    if (check()) return;
    await new Promise((resolve) => setTimeout(resolve, 20));
  }
  throw new Error("condition not met in time");
}

function alive(pid: number): boolean {
  try {
    process.kill(pid, 0);
    return true;
  } catch (error) {
    return (error as NodeJS.ErrnoException).code === "EPERM";
  }
}

async function waitForDead(pid: number, timeoutMs = 3_000): Promise<void> {
  await waitFor(() => !alive(pid), timeoutMs);
}

function readPid(file: string): number {
  return Number.parseInt(fs.readFileSync(file, "utf8").trim(), 10);
}

describe("sidecar 停止可靠性", () => {
  test("启动与停止并发时，stop 返回后不会再 spawn 子进程", async () => {
    const dir = tempDir("od-stop-race-");
    const marker = path.join(dir, "spawned.pid");
    const script = `require("node:fs").writeFileSync(${JSON.stringify(marker)}, String(process.pid)); setInterval(() => {}, 1000);`;
    const sidecar = makeSidecar(dir, {
      command: process.execPath,
      args: ["-e", script],
      readyTimeoutMs: 2_000,
    });

    const ensuring = sidecar.ensure();
    await sidecar.stop();
    await new Promise((resolve) => setTimeout(resolve, 150));
    const spawned = fs.existsSync(marker);
    if (spawned) process.kill(readPid(marker), "SIGKILL");
    expect(spawned).toBe(false);
    await ensuring;
    expect(sidecar.state().running).toBe(false);
    expect(sidecar.pid()).toBe(0);
  });

  test.skipIf(process.platform === "win32")("超时后 SIGKILL 兜底并带走同一进程组的衍生进程", async () => {
    const dir = tempDir("od-stop-kill-");
    const pidFile = path.join(dir, "child.pid");
    const grandchildFile = path.join(dir, "grandchild.pid");
    const script = [
      "trap '' TERM",
      'echo $$ > "$1"',
      "sleep 60 &",
      'echo $! > "$2"',
      "while :; do sleep 0.2; done",
    ].join("\n");
    const sidecar = makeSidecar(dir, {
      command: "/bin/sh",
      args: ["-c", script, "sidecar-stop-test", pidFile, grandchildFile],
      stopGraceMs: 120,
      killGraceMs: 120,
    });

    const ensuring = sidecar.ensure();
    await waitFor(() => fs.existsSync(pidFile) && fs.existsSync(grandchildFile));
    const childPid = readPid(pidFile);
    const grandchildPid = readPid(grandchildFile);
    expect(alive(childPid)).toBe(true);
    expect(alive(grandchildPid)).toBe(true);

    const startedAt = Date.now();
    await sidecar.stop();
    const elapsed = Date.now() - startedAt;

    // 先等 stdin EOF grace，再等 SIGTERM grace，最后才 SIGKILL：两次 grace 都必须走完。
    expect(elapsed).toBeGreaterThanOrEqual(200);
    await waitForDead(childPid);
    await waitForDead(grandchildPid);
    expect(sidecar.state().running).toBe(false);
    expect(sidecar.pid()).toBe(0);
    await ensuring;
  }, 10_000);

  test("killNow 同步终止进程组（进程退出兜底）", async () => {
    if (process.platform === "win32") return;
    const dir = tempDir("od-stop-now-");
    const pidFile = path.join(dir, "child.pid");
    const grandchildFile = path.join(dir, "grandchild.pid");
    const script = [
      "trap '' TERM",
      'echo $$ > "$1"',
      "sleep 60 &",
      'echo $! > "$2"',
      "while :; do sleep 0.2; done",
    ].join("\n");
    const sidecar = makeSidecar(dir, {
      command: "/bin/sh",
      args: ["-c", script, "sidecar-kill-now-test", pidFile, grandchildFile],
    });

    const ensuring = sidecar.ensure();
    await waitFor(() => fs.existsSync(pidFile) && fs.existsSync(grandchildFile));
    const childPid = readPid(pidFile);
    const grandchildPid = readPid(grandchildFile);

    sidecar.killNow();
    await waitForDead(childPid);
    await waitForDead(grandchildPid);
    expect(sidecar.state().running).toBe(false);
    await ensuring;
  }, 10_000);

  test("stop 可重复与并发调用，只终止一次且两个调用都等到进程退出", async () => {
    if (process.platform === "win32") return;
    const dir = tempDir("od-stop-twice-");
    const pidFile = path.join(dir, "child.pid");
    const script = "trap '' TERM\n" + `echo $$ > ${JSON.stringify(pidFile)}\n` + "while :; do sleep 0.2; done\n";
    const sidecar = makeSidecar(dir, {
      command: "/bin/sh",
      args: ["-c", script],
      stopGraceMs: 80,
      killGraceMs: 80,
    });

    const ensuring = sidecar.ensure();
    await waitFor(() => fs.existsSync(pidFile));
    const childPid = readPid(pidFile);

    const first = sidecar.stop();
    const second = sidecar.stop();
    await Promise.all([first, second]);
    await waitForDead(childPid);
    expect(sidecar.state().running).toBe(false);
    await ensuring;
  }, 10_000);
});