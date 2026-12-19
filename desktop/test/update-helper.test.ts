import { afterEach, describe, expect, test } from "bun:test";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

import {
  APP_BUNDLE_NAME, executeUpdateHelper, parseHelperRequest, parseHelperRequestArg,
  runUpdateHelperRequestFile, validateStagedLayout, waitForPreparedUpdate, type HelperRequest,
} from "../src/update-helper.js";

const roots: string[] = [];
afterEach(() => {
  for (const root of roots.splice(0)) fs.rmSync(root, { recursive: true, force: true });
});

function fixture(): HelperRequest & { root: string; marker: string } {
  const root = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), "od-update-")));
  roots.push(root);
  const request: HelperRequest = {
    schema: 1,
    parentPid: process.pid,
    platform: "darwin-arm64",
    targetPath: path.join(root, APP_BUNDLE_NAME),
    stagedPath: path.join(root, "payload"),
    backupPath: path.join(root, "work", "backup"),
    preparedPath: path.join(root, "work", "prepared"),
    resultPath: path.join(root, "work", "result.json"),
    waitTimeoutSec: 2,
    dataDir: path.join(root, "must-not-be-created"),
    webViewProfileDir: path.join(root, "must-not-be-created", "profile"),
  };
  const marker = path.join(request.targetPath, "version.txt");
  fs.mkdirSync(path.join(request.targetPath, "Contents/MacOS"), { recursive: true });
  fs.mkdirSync(path.join(request.targetPath, "Contents/Resources/python-runtime"), { recursive: true });
  fs.mkdirSync(path.join(request.targetPath, "Contents/Resources/web"), { recursive: true });
  fs.writeFileSync(path.join(request.targetPath, "Contents/MacOS/openDesign"), "old", { mode: 0o755 });
  fs.writeFileSync(marker, "old");
  const staged = path.join(request.stagedPath, APP_BUNDLE_NAME);
  fs.mkdirSync(path.join(staged, "Contents/MacOS"), { recursive: true });
  fs.mkdirSync(path.join(staged, "Contents/Resources/python-runtime"), { recursive: true });
  fs.mkdirSync(path.join(staged, "Contents/Resources/web"), { recursive: true });
  fs.writeFileSync(path.join(staged, "Contents/MacOS/openDesign"), "new", { mode: 0o755 });
  fs.writeFileSync(path.join(staged, "version.txt"), "new");
  return { ...request, root, marker };
}

function readResult(request: HelperRequest) {
  return JSON.parse(fs.readFileSync(request.resultPath!, "utf8"));
}

test("重复 helper 被安装锁拒绝，结束后锁被清理", async () => {
  const request = fixture();
  const requestPath = path.join(request.root, "work", "request.json");
  fs.mkdirSync(path.dirname(requestPath), { recursive: true });
  fs.writeFileSync(requestPath, JSON.stringify(request));
  const lockPath = `${requestPath}.lock`;
  fs.writeFileSync(lockPath, String(process.pid));
  await expect(runUpdateHelperRequestFile(requestPath)).rejects.toThrow("另一个更新助手");
  expect(fs.existsSync(lockPath)).toBe(true);
  fs.rmSync(lockPath);
  fs.writeFileSync(lockPath, "not-a-live-pid");
  const recovery = await runUpdateHelperRequestFile(requestPath);
  expect(recovery?.error).toContain("等待应用退出超时");
  expect(fs.existsSync(lockPath)).toBe(false);
});

test("安装等待读取 Python 暂存目录并忽略旧目录", async () => {
  const root = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), "od-update-wait-")));
  roots.push(root);
  const legacy = path.join(root, "updates", "install-legacy");
  fs.mkdirSync(legacy, { recursive: true });
  fs.writeFileSync(path.join(legacy, "request.json"), "{}");
  fs.writeFileSync(path.join(legacy, "prepared"), "ok\n");
  const install = path.join(root, "cache", "updates", "install-current");
  fs.mkdirSync(install, { recursive: true });
  fs.writeFileSync(path.join(install, "request.json"), "{}");
  await expect(waitForPreparedUpdate(root, Date.now() + 60_000, 10)).rejects.toThrow("超时");
  fs.writeFileSync(path.join(install, "prepared"), "ok\n");
  expect(await waitForPreparedUpdate(root, Date.now(), 1000)).toBe(install);
});

describe("helper 请求与布局校验", () => {
  test("两种命令行形式", () => {
    expect(parseHelperRequestArg(["x", "--opendesign-update-helper", "/tmp/request.json"])).toEqual({ found: true, requestPath: "/tmp/request.json" });
    expect(parseHelperRequestArg(["--opendesign-update-helper=/tmp/request.json"])).toEqual({ found: true, requestPath: "/tmp/request.json" });
    expect(parseHelperRequestArg([])).toEqual({ found: false, requestPath: "" });
    expect(parseHelperRequestArg(["--opendesign-update-helper"])).toEqual({ found: true, requestPath: "" });
    expect(parseHelperRequestArg(["/Applications/openDesign.app/Contents/MacOS/openDesign", "--opendesign-update-helper", "/tmp/request.json"])).toEqual({ found: true, requestPath: "/tmp/request.json" });
  });

  test("拒绝非法 schema、PID、平台和旧产品名", () => {
    const request = fixture();
    for (const change of [
      { schema: 2 }, { schema: "1" }, { parentPid: 0 }, { parentPid: 1.5 },
      { platform: "linux-amd64" }, { platform: "windows-amd64" },
      { targetPath: path.join(request.root, "OpenDesign.app") },
      { preparedPath: path.join(request.targetPath, "prepared") },
      { resultPath: path.join(request.targetPath, "result.json") },
    ]) {
      expect(() => parseHelperRequest({ ...request, ...change })).toThrow();
    }
  });

  test("所有请求路径必须绝对且不能与 target 重叠", () => {
    const request = fixture();
    for (const change of [
      { targetPath: "relative/openDesign.app" }, { stagedPath: "relative" },
      { backupPath: "relative" }, { preparedPath: "relative" }, { resultPath: "relative" },
      { stagedPath: request.targetPath }, { backupPath: path.join(request.targetPath, "backup") },
    ]) {
      expect(() => parseHelperRequest({ ...request, ...change })).toThrow();
    }
  });

  test("stagedPath 的 payload 必须包含完整 app 与资源", () => {
    const request = fixture();
    expect(() => validateStagedLayout(request)).not.toThrow();
    for (const entry of ["Contents/MacOS/openDesign", "Contents/Resources/python-runtime", "Contents/Resources/web"]) {
      const target = path.join(request.stagedPath, APP_BUNDLE_NAME, entry);
      fs.rmSync(target, { recursive: true });
      expect(() => validateStagedLayout(request)).toThrow();
      if (entry.endsWith("openDesign")) fs.writeFileSync(target, "x");
      else fs.mkdirSync(target, { recursive: true });
    }
  });
});

describe("helper 执行与恢复", () => {
  test("先等父 PID 退出，再复制原子替换并重启；不访问数据目录", async () => {
    const request = fixture();
    const events: string[] = [];
    let tick = 0;
    const states: unknown[] = [];
    const result = await executeUpdateHelper(request, ["--data-dir=/tmp/workspace", "--user-data-dir=/tmp/workspace/electron-profile", "--opendesign-update-helper", "/tmp/request.json"], {
      processAlive: () => ++tick < 3,
      now: () => tick * 50,
      sleep: async () => { events.push("wait"); },
      copyBundle: (req, destination) => {
        events.push("copy");
        expect(fs.readFileSync(req.targetPath + "/version.txt", "utf8")).toBe("old");
        fs.cpSync(path.join(req.stagedPath, APP_BUNDLE_NAME), destination, { recursive: true });
      },
      rename: (from, to) => { events.push("rename"); fs.renameSync(from, to); },
      launch: async (_req, args) => { events.push("launch"); expect(args).toEqual(["--data-dir=/tmp/workspace", "--user-data-dir=/tmp/workspace/electron-profile"]); },
      writeResult: (_req, state) => { states.push(state); },
    });
    expect(events).toEqual(["wait", "wait", "copy", "rename", "rename", "launch"]);
    expect(result).toMatchObject({ status: "launched", phase: "done", parentExited: true, launched: true, restored: false });
    expect(fs.readFileSync(request.marker, "utf8")).toBe("new");
    expect(fs.readFileSync(path.join(request.backupPath, "version.txt"), "utf8")).toBe("old");
    expect(fs.readFileSync(request.preparedPath!, "utf8")).toBe("ok\n");
    expect(states).toHaveLength(4);
    expect(fs.existsSync(request.dataDir!)).toBe(false);
  });

  test("替换失败从 backup 恢复并重启旧版本", async () => {
    const request = fixture();
    let launches = 0;
    const result = await executeUpdateHelper(request, ["--data-dir", request.dataDir!, "--opendesign-update-helper", "/tmp/request.json"], {
      processAlive: () => false,
      rename: (from, to) => {
        if (from.startsWith(path.dirname(request.targetPath) + path.sep + ".openDesign.app.update-")) {
          throw new Error("injected replace failure");
        }
        fs.renameSync(from, to);
      },
      launch: async (req, args) => {
        launches += 1;
        expect(args).toEqual(["--data-dir", request.dataDir!]);
        expect(fs.readFileSync(req.targetPath + "/version.txt", "utf8")).toBe("old");
      },
    });
    expect(launches).toBe(1);
    expect(result).toMatchObject({ status: "rolled_back", restored: true, launched: true, parentExited: true });
    expect(result.error).toContain("injected replace failure");
    expect(fs.readFileSync(request.marker, "utf8")).toBe("old");
    expect(fs.existsSync(request.backupPath)).toBe(false);
    expect(readResult(request).restored).toBe(true);
  });

  test("新版本重启失败，回滚后重启旧版本", async () => {
    const request = fixture();
    let launches = 0;
    const result = await executeUpdateHelper(request, [], {
      processAlive: () => false,
      launch: async (req) => {
        launches += 1;
        const version = fs.readFileSync(req.targetPath + "/version.txt", "utf8");
        if (launches === 1) {
          expect(version).toBe("new");
          throw new Error("injected launch failure");
        }
        expect(version).toBe("old");
      },
    });
    expect(launches).toBe(2);
    expect(result).toMatchObject({ status: "rolled_back", restored: true, launched: true });
    expect(fs.readFileSync(request.marker, "utf8")).toBe("old");
    expect(readResult(request)).toEqual(result);
  });

  test("复制失败不破坏原程序，也不重启", async () => {
    const request = fixture();
    const result = await executeUpdateHelper(request, [], {
      processAlive: () => false,
      copyBundle: () => { throw new Error("injected copy failure"); },
      launch: async () => { throw new Error("injected rollback launch failure"); },
    });
    expect(result).toMatchObject({ status: "rolled_back", restored: true, launched: false });
    expect(result.error).toContain("injected copy failure");
    expect(fs.readFileSync(request.marker, "utf8")).toBe("old");
    expect(fs.existsSync(request.dataDir!)).toBe(false);
  });

  test("等待超时不替换、不重启", async () => {
    const request = fixture();
    let copied = false;
    let launched = false;
    let tick = 0;
    const result = await executeUpdateHelper(request, [], {
      processAlive: () => true,
      now: () => 3_000 + tick++ * 50,
      sleep: async () => {},
      copyBundle: () => { copied = true; },
      launch: async () => { launched = true; },
    });
    expect(result.status).toBe("failed");
    expect(result.error).toBe("等待应用退出超时");
    expect(copied).toBe(false);
    expect(launched).toBe(false);
    expect(fs.readFileSync(request.marker, "utf8")).toBe("old");
  });

  test("请求校验失败也写 result JSON，且不触碰 staged/target", async () => {
    const request = fixture();
    const requestPath = path.join(request.root, "invalid-request.json");
    fs.writeFileSync(requestPath, JSON.stringify({ ...request, schema: 99 }));
    await expect(runUpdateHelperRequestFile(requestPath)).rejects.toThrow("更新请求版本不支持");
    expect(readResult(request)).toMatchObject({ status: "failed", phase: "done", restored: false, launched: false });
    expect(fs.readFileSync(request.marker, "utf8")).toBe("old");
    expect(fs.existsSync(request.preparedPath!)).toBe(false);
  });

  test("从请求文件执行并写出恢复结果 JSON", async () => {
    const request = fixture();
    const requestPath = path.join(request.root, "request.json");
    fs.writeFileSync(requestPath, JSON.stringify(request));
    const result = await runUpdateHelperRequestFile(requestPath, [], {
      processAlive: () => false,
      launch: async () => {},
    });
    expect(result?.status).toBe("launched");
    expect(readResult(request)).toEqual(result);
  });
});
