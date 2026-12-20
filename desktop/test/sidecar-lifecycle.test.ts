/**
 * 壳↔真实 Python sidecar 的握手与生命周期对拍（不需要 Electron）。
 * 证明：预监听 fd 继承、nonce 证明就绪、桌面 token 链、ensure 幂等、stop 释放实例锁。
 */
import { afterAll, describe, expect, test } from "bun:test";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

import { RUNTIME_CONFIG_BASE_URL } from "../src/contracts.js";
import { type SidecarBootProgress, Sidecar } from "../src/sidecar.js";
import { instanceProof } from "../src/sidecar-handshake.js";
import { acquireInstanceLock, lockPath } from "../src/single-instance.js";

const ROOT = path.resolve(import.meta.dir, "../..");
const PYTHON = path.join(ROOT, "backend-py/.venv/bin/python");
const available = fs.existsSync(PYTHON);
const LAUNCH_TOKEN = "a".repeat(64);

const BUILD_WORKSPACE_DB = `
import sys
from pathlib import Path
from opendesign_backend.api.app import DDL_PATH
from opendesign_backend.runtime import schema
conn = schema.open_workspace_db(Path(sys.argv[1]), DDL_PATH)
conn.execute("INSERT INTO projects (id, name) VALUES ('p-1', 'legacy-project')")
conn.commit()
conn.close()
`;

const live: Sidecar[] = [];
afterAll(async () => {
  for (const sidecar of live) await sidecar.stop();
});

function makeSidecar(dataDir: string): Sidecar {
  const sidecar = new Sidecar({
    command: PYTHON,
    args: ["-m", "opendesign_backend.main"],
    cwd: path.join(ROOT, "backend-py"),
    dataDir,
    version: "0.0.0-test",
    hostToken: "host-token",
    launchToken: LAUNCH_TOKEN,
    readyTimeoutMs: 30_000,
  });
  live.push(sidecar);
  return sidecar;
}

describe.skipIf(!available)("真实 sidecar 生命周期", () => {
  test("预监听 fd 继承 + nonce 证明 + token 链 + stop 释放锁", async () => {
    const dataDir = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), "od-sidecar-")));
    const sidecar = makeSidecar(dataDir);
    const launched = await sidecar.ensure();
    expect(launched).toBe(true);

    const state = sidecar.state();
    expect(state.running).toBe(true);
    expect(RUNTIME_CONFIG_BASE_URL.test(state.endpoint + "/api")).toBe(true);

    const health = await sidecar.probe();
    expect(health.ok).toBe(true);
    expect(health.instance).toMatch(/^[0-9a-f]{16}$/);

    // 探针响应里绝不能出现 nonce 本身（只回证明）。
    const raw = await fetch(state.endpoint + "/health", {
      headers: { "X-Opendesign-Instance-Nonce": health.instance ?? "" },
    }).then((r) => r.text()).catch(() => "");
    expect(raw).not.toContain(instanceProof(health.instance ?? ""));

    // 桌面 token 链：壳反代必须同时注入 desktop token 与 nonce（缺任一都 403）。
    const noToken = await fetch(state.endpoint + "/api/health/live");
    expect(noToken.status).toBe(403);
    expect((await noToken.json()).reason).toBe("desktop_token_required");
    const onlyDesktop = await fetch(state.endpoint + "/api/health/live", {
      headers: { "X-Desktop-Token": LAUNCH_TOKEN },
    });
    expect(onlyDesktop.status).toBe(403);
    const withToken = await fetch(state.endpoint + "/api/health/live", {
      headers: sidecar.proxyHeaders(),
    });
    expect(withToken.status).toBe(200);
    expect(sidecar.runtimeConfig().baseURL).toBe(state.endpoint + "/api");
    expect(sidecar.runtimeConfig().launchToken).toBe(LAUNCH_TOKEN);

    // 运行期间实例锁独占。
    expect(fs.existsSync(lockPath(dataDir))).toBe(true);
    expect(() => acquireInstanceLock(dataDir)).toThrow();

    // ensure 幂等：已运行不再拉起。
    expect(await sidecar.ensure()).toBe(false);

    const sidecarPid = sidecar.pid();
    expect(sidecarPid).toBeGreaterThan(0);
    await sidecar.stop();
    expect(sidecar.state().running).toBe(false);
    expect(sidecar.state().endpoint).toBe("");
    // stop 必须等到进程真正退出（已回收，pid 不再可寻址）后才返回。
    expect(() => process.kill(sidecarPid, 0)).toThrow();
    const reacquired = acquireInstanceLock(dataDir);
    reacquired.release();
    fs.rmSync(dataDir, { recursive: true, force: true });
  }, 90_000);

  test("restart 换端口且旧进程不残留", async () => {
    const dataDir = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), "od-restart-")));
    const sidecar = makeSidecar(dataDir);
    await sidecar.ensure();
    const first = sidecar.state().endpoint;
    await sidecar.restart();
    const second = sidecar.state().endpoint;
    expect(second).not.toBe("");
    expect(second).not.toBe(first);
    expect(sidecar.state().running).toBe(true);
    await sidecar.stop();
    fs.rmSync(dataDir, { recursive: true, force: true });
  }, 90_000);

  test("就绪超时会停掉子进程，绝不留下活着的空 endpoint", async () => {
    const dataDir = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), "od-notready-")));
    const sidecar = new Sidecar({
      command: "/bin/cat",
      args: [],
      dataDir,
      version: "0.0.0-test",
      hostToken: "host-token",
      readyTimeoutMs: 500,
    });
    live.push(sidecar);
    const launched = await sidecar.ensure();
    expect(launched).toBe(true);
    const state = sidecar.state();
    // 等价 process.go:280-285：waitChildReady 失败必须 stop，不能让调用方看到 running 却无 endpoint。
    expect(state.running).toBe(false);
    expect(state.endpoint).toBe("");
    expect(state.lastError).toContain("就绪超时");
    fs.rmSync(dataDir, { recursive: true, force: true });
  }, 30_000);

  test("拉起过程中并发 ensure 等待同一次 start，不重复 spawn", async () => {
    const dataDir = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), "od-concurrent-")));
    const sidecar = makeSidecar(dataDir);
    const first = sidecar.ensure();
    await new Promise((resolve) => setTimeout(resolve, 50));
    const second = sidecar.ensure();
    expect(await first).toBe(true);
    expect(await second).toBe(false);
    expect(sidecar.state().running).toBe(true);
    expect(RUNTIME_CONFIG_BASE_URL.test(sidecar.state().endpoint + "/api")).toBe(true);
    await sidecar.stop();
    fs.rmSync(dataDir, { recursive: true, force: true });
  }, 90_000);

  test("未知数据根不自动迁移，显式新根只创建自己的库", async () => {
    const home = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), "od-brand-")));
    const support = path.join(home, "Library", "Application Support");
    const unknown = path.join(support, "unknown-legacy-app");
    const target = path.join(support, "openDesign");
    fs.mkdirSync(path.join(unknown, "resources"), { recursive: true });
    const unknownDb = path.join(unknown, "open_ai_canvas.db");
    const build = Bun.spawnSync({
      cmd: [PYTHON, "-c", BUILD_WORKSPACE_DB, unknownDb],
      cwd: path.join(ROOT, "backend-py"),
      env: { ...process.env, PYTHONPATH: path.join(ROOT, "backend-py", "src") },
    });
    expect(build.exitCode).toBe(0);
    fs.writeFileSync(path.join(unknown, "resources", "clip.mp4"), "unknown-media");
    fs.mkdirSync(path.join(target, "cache", "tmp"), { recursive: true });

    const progress: SidecarBootProgress[] = [];
    const sidecar = new Sidecar({
      command: PYTHON,
      args: ["-m", "opendesign_backend.main"],
      cwd: path.join(ROOT, "backend-py"),
      dataDir: target,
      storageRoot: target,
      version: "0.0.0-test",
      hostToken: "host-token",
      launchToken: LAUNCH_TOKEN,
      readyTimeoutMs: 30_000,
      baseEnv: { ...process.env, HOME: home },
      onBootProgress: (event) => progress.push(event),
    });
    live.push(sidecar);
    try {
      expect(await sidecar.ensure()).toBe(true);
      expect(sidecar.state().running).toBe(true);
      expect(fs.readFileSync(path.join(unknown, "resources", "clip.mp4"), "utf8")).toBe("unknown-media");
      expect(fs.existsSync(path.join(unknown, "open_ai_canvas.db"))).toBe(true);
      expect(fs.existsSync(path.join(target, "resources", "clip.mp4"))).toBe(false);
      expect(fs.existsSync(path.join(target, "storage-location.json"))).toBe(false);
      expect(progress.filter((event) => event.phase === "migrating").length).toBe(0);
      const runtime = JSON.parse(fs.readFileSync(path.join(target, "runtime.json"), "utf8"));
      expect(runtime.baseUrl).toBe(sidecar.state().endpoint + "/api");
      expect(runtime.pid).toBeGreaterThan(0);
      await sidecar.stop();
    } finally {
      fs.rmSync(home, { recursive: true, force: true });
    }
  }, 120_000);
});
