/**
 * 存储桥的合同与端到端行为（等价 backend/cmd/desktop/storage.go 的桥接语义）。
 *
 * 第一组用假 CLI 钉住**壳这一侧**的消费合同：进度缓存、结果信封、退出码兜底、互斥、argv 形状。
 * 第二组跑真实 `opendesign_backend.storage_cli`，证明两边看得懂同一份指针与迁移回执。
 */
import { describe, expect, test } from "bun:test";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

import type { DesktopStorageUsage } from "../src/contracts.js";
import { claimInstanceLock, lockPath } from "../src/single-instance.js";
import { StorageTasks, emptyProgress, type StorageReceipt } from "../src/storage-tasks.js";

const ROOT = path.resolve(import.meta.dir, "../..");
const PYTHON = path.join(ROOT, "backend-py/.venv/bin/python");
const BACKEND_SRC = path.join(ROOT, "backend-py/src");
const available = fs.existsSync(PYTHON);

/** 行为由 FAKE_MODE 决定，argv 落盘到 FAKE_ARGV_FILE，这样每种壳侧分支都能单独驱动。 */
const FAKE_CLI = `
import json, os, sys, time

def emit(obj):
    print(json.dumps(obj, ensure_ascii=False, separators=(",", ":")), flush=True)

argv_file = os.environ.get("FAKE_ARGV_FILE")
if argv_file:
    with open(argv_file, "w", encoding="utf-8") as handle:
        json.dump(sys.argv[1:], handle)

mode = os.environ.get("FAKE_MODE", "ok")
if mode == "crash":
    sys.stderr.write("traceback: exploded\\n")
    sys.exit(1)
if mode == "busy":
    time.sleep(0.6)
emit({"phase": "transferring", "detail": "正在复制文件", "loadedBytes": 10,
      "totalBytes": 10, "completedFiles": 2, "totalFiles": 2})
if mode == "refuse":
    emit({"result": {"ok": False, "error": "请选择空文件夹，避免覆盖已有文件"}})
    sys.exit(1)
emit({"result": {"ok": True, "usage": {"dataDir": "/tmp/x", "usedBytes": 10, "freeBytes": 20},
                 "dataDir": "/tmp/y", "previousDir": "/tmp/x", "previousFiles": {"a": "0"}}})
`;

interface FakeOptions {
  mode?: string;
  argv?: string[];
  executablePath?: string;
}

function withFakeCli<T>(options: FakeOptions, body: (tasks: StorageTasks, recorded: () => string[]) => Promise<T>): Promise<T> {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "od-fakecli-"));
  const packageDir = path.join(dir, "fakecli");
  const argvFile = path.join(dir, "argv.json");
  fs.mkdirSync(packageDir);
  fs.writeFileSync(path.join(packageDir, "__init__.py"), "");
  fs.writeFileSync(path.join(packageDir, "__main__.py"), FAKE_CLI);
  const tasks = new StorageTasks({
    command: "python3",
    module: "fakecli",
    env: { ...process.env, PYTHONPATH: dir, FAKE_MODE: options.mode ?? "ok", FAKE_ARGV_FILE: argvFile },
    argv: options.argv ?? [],
    executablePath: options.executablePath ?? "/Applications/openDesign.app/Contents/MacOS/openDesign",
  });
  return body(tasks, () => JSON.parse(fs.readFileSync(argvFile, "utf8")) as string[]).finally(() => {
    fs.rmSync(dir, { recursive: true, force: true });
  });
}

describe("StorageTasks 消费合同", () => {
  test("进度进缓存、结果从信封取、argv 带 --argv 与 --exe-dir", async () => {
    await withFakeCli({ argv: ["--data-dir=/tmp/whatever"] }, async (tasks, recorded) => {
      const usage = await tasks.settings();
      expect(usage).toEqual<DesktopStorageUsage>({ dataDir: "/tmp/x", usedBytes: 10, freeBytes: 20 });
      expect(tasks.status()).toEqual({
        phase: "transferring", detail: "正在复制文件",
        loadedBytes: 10, totalBytes: 10, completedFiles: 2, totalFiles: 2,
      });
      expect(recorded()).toEqual(["usage", "--argv", JSON.stringify(["--data-dir=/tmp/whatever"])]);

      const outcome = await tasks.migrate("/tmp/y");
      expect(outcome.previousFiles).toEqual({ a: "0" });
      // migrate 之后缓存只换文案、保留复制计数；done 由壳最后设置（短进程自己不广播）。
      expect(tasks.status().detail).toBe("正在打开新目录并恢复工作区");
      expect(tasks.status().totalBytes).toBe(10);
      tasks.finishMigration();
      expect(tasks.status().phase).toBe("done");
      expect(tasks.status().detail).toBe("迁移完成，正在重新载入");
      expect(recorded().slice(0, 4)).toEqual(["migrate", "--target", "/tmp/y", "--argv"]);
      expect(recorded().slice(-2)).toEqual(["--exe-dir", "/Applications/openDesign.app/Contents/MacOS/openDesign"]);
    });
  });

  test("结果信封 ok:false 时只抛业务文案", async () => {
    await withFakeCli({ mode: "refuse" }, async (tasks) => {
      await expect(tasks.migrate("/tmp/y")).rejects.toThrow("请选择空文件夹，避免覆盖已有文件");
    });
  });

  test("没有结果行时用退出码 + stderr 兜底", async () => {
    await withFakeCli({ mode: "crash" }, async (tasks) => {
      await expect(tasks.cleanup()).rejects.toThrow(/存储操作未完成（退出码 1）[\s\S]*traceback/);
    });
  });

  test("解释器起不来时报启动失败而不是挂住", async () => {
    const tasks = new StorageTasks({ command: path.join(os.tmpdir(), "no-such-python"), argv: [] });
    await expect(tasks.settings()).rejects.toThrow("无法启动存储进程");
  });

  test("写操作互斥，只读用量不受阻", async () => {
    await withFakeCli({ mode: "busy" }, async (tasks) => {
      const pending = tasks.cleanup();
      await new Promise((resolve) => setTimeout(resolve, 150));
      await expect(tasks.migrate("/tmp/y")).rejects.toThrow("数据正在迁移，请等待完成");
      await expect(tasks.commit({ dataDir: "/tmp/y", previousDir: "/tmp/x", previousFiles: { a: "0" } }))
        .rejects.toThrow("存储操作正在进行，请等待完成");
      await expect(tasks.settings()).resolves.toBeDefined();
      await expect(pending).resolves.toEqual<DesktopStorageUsage>({ dataDir: "/tmp/x", usedBytes: 10, freeBytes: 20 });
    });
  });

  test("空闲时进度是零值形状（前端据此判断没在迁移）", () => {
    const idle = emptyProgress();
    expect([idle.phase as string, idle.detail]).toEqual(["", ""]);
    expect([idle.loadedBytes, idle.totalBytes, idle.completedFiles, idle.totalFiles]).toEqual([0, 0, 0, 0]);
  });
});

function writeWorkspace(root: string): void {
  fs.mkdirSync(path.join(root, "resources"), { recursive: true });
  fs.mkdirSync(path.join(root, "cache", "tmp"), { recursive: true });
  fs.writeFileSync(path.join(root, "open_ai_canvas.db"), "sqlite-fixture");
  fs.writeFileSync(path.join(root, "resources", "video.mp4"), "media");
  fs.writeFileSync(path.join(root, "cache", "tmp", "busy.part"), "scratch");
}

const DB_BYTES = "sqlite-fixture".length;
const MEDIA_BYTES = "media".length;
const SCRATCH_BYTES = "scratch".length;

function realTasks(root: string, options: { argv?: string[]; executablePath?: string } = {}): StorageTasks {
  return new StorageTasks({
    command: PYTHON,
    cwd: path.join(ROOT, "backend-py"),
    env: { ...process.env, CANVAS_DESKTOP_STORAGE_ROOT: root, PYTHONPATH: BACKEND_SRC },
    argv: options.argv ?? [],
    executablePath: options.executablePath ?? path.join(root, "App", "openDesign"),
  });
}

describe("迁移后的实例锁搬家", () => {
  function tempDir(): string {
    return fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), "od-lock-")));
  }

  test("空目录直接认领，release 归零时删除锁文件", () => {
    const dir = tempDir();
    try {
      const claimed = claimInstanceLock(dir, 0);
      expect(fs.readFileSync(claimed.path, "utf8")).toBe(String(process.pid));
      claimed.release();
      expect(fs.existsSync(claimed.path)).toBe(false);
    } finally {
      fs.rmSync(dir, { recursive: true, force: true });
    }
  });

  test("锁被自己的 sidecar 占着时认领而不当另一实例，且不删别人 flock 的 inode", () => {
    const dir = tempDir();
    try {
      const file = lockPath(dir);
      fs.writeFileSync(file, String(process.ppid)); // 假装是子进程的 pid
      const claimed = claimInstanceLock(dir, process.ppid);
      const before = fs.statSync(file);
      expect(claimed.path).toBe(file);
      claimed.release(); // 持有者是子进程：随它自己释放
      expect(fs.existsSync(file)).toBe(true);
      expect(fs.statSync(file).ino).toBe(before.ino);
      expect(fs.readFileSync(file, "utf8")).toBe(String(process.ppid));
    } finally {
      fs.rmSync(dir, { recursive: true, force: true });
    }
  });

  test("真正的外部实例仍然拒绝，残留锁照常回收", () => {
    const dir = tempDir();
    try {
      fs.writeFileSync(lockPath(dir), "1"); // launchd 一定活着
      expect(() => claimInstanceLock(dir, 0)).toThrow("此数据目录正在被另一实例使用，请先关闭其他 openDesign 窗口");
      fs.writeFileSync(lockPath(dir), "999999"); // 不可能存活的 pid
      const claimed = claimInstanceLock(dir, 0);
      expect(fs.readFileSync(claimed.path, "utf8")).toBe(String(process.pid));
      claimed.release();
    } finally {
      fs.rmSync(dir, { recursive: true, force: true });
    }
  });
});

describe.skipIf(!available)("壳 ↔ 真实存储 CLI", () => {
  test("migrate 不落的指针由 commit 生效，cleanup 收走原目录", async () => {
    const work = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), "od-storage-")));
    const root = path.join(work, "root");
    const target = path.join(work, "moved");
    fs.mkdirSync(root);
    fs.mkdirSync(target);
    writeWorkspace(root);

    const usage = await realTasks(root).settings();
    expect(usage.dataDir).toBe(root);
    // 普通用量连自有 scratch 一起算（与 Go 一致），复制才跳过它。
    expect(usage.usedBytes).toBe(DB_BYTES + MEDIA_BYTES + SCRATCH_BYTES);

    const mover = realTasks(root);
    const outcome = await mover.migrate(target);
    expect(outcome.previousDir).toBe(root);
    expect(Object.keys(outcome.previousFiles).sort()).toEqual(["open_ai_canvas.db", "resources/video.mp4"]);
    expect(fs.existsSync(path.join(root, "storage-location.json"))).toBe(false);
    expect(fs.readdirSync(target).sort()).toEqual(["cache", "open_ai_canvas.db", "resources"]);
    expect(fs.readdirSync(path.join(target, "cache"))).toEqual([]);
    // 源目录一个字节都不动（复制而非移动），失败时才有的退路。
    expect(fs.readdirSync(root).sort()).toEqual(["cache", "open_ai_canvas.db", "resources"]);
    expect(mover.status()).toEqual({
      phase: "processing", detail: "正在打开新目录并恢复工作区",
      loadedBytes: DB_BYTES + MEDIA_BYTES, totalBytes: DB_BYTES + MEDIA_BYTES,
      completedFiles: 2, totalFiles: 2,
    });

    const receipt: StorageReceipt = {
      dataDir: outcome.dataDir, previousDir: outcome.previousDir, previousFiles: outcome.previousFiles,
    };
    const committed = await realTasks(root).commit(receipt);
    expect(committed.dataDir).toBe(target);
    const pointerFile = path.join(root, "storage-location.json");
    expect(fs.readFileSync(pointerFile, "utf8").startsWith(`{"dataDir":${JSON.stringify(target)},`)).toBe(true);

    // 指针生效后用量跟着走：原目录作为 previousDir 带出 previousBytes（指针本身也在原目录里）。
    const after = await realTasks(root).settings();
    expect(after.dataDir).toBe(target);
    expect(after.previousDir).toBe(root);
    expect(after.previousBytes).toBe(DB_BYTES + MEDIA_BYTES + SCRATCH_BYTES + fs.statSync(pointerFile).size);

    const cleaned = await realTasks(root).cleanup();
    expect(cleaned.dataDir).toBe(target);
    expect(fs.readdirSync(root)).toEqual(["storage-location.json"]);
    expect(JSON.parse(fs.readFileSync(pointerFile, "utf8"))).toEqual({ dataDir: target });
    fs.rmSync(work, { recursive: true, force: true });
  }, 120_000);

  test("显式数据目录永久拒绝迁移，坏回执与安装目录都不动指针", async () => {
    const work = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), "od-storage-")));
    const root = path.join(work, "root");
    const target = path.join(work, "moved");
    fs.mkdirSync(root);
    fs.mkdirSync(target);
    writeWorkspace(root);
    await realTasks(root).migrate(target);

    await expect(realTasks(root, { argv: [`--data-dir=${root}`] }).migrate(target))
      .rejects.toThrow("请先移除 --data-dir 启动参数，再在设置中迁移存储目录");

    await expect(realTasks(root).commit({ dataDir: target, previousDir: root, previousFiles: {} }))
      .rejects.toThrow("迁移回执无效");
    expect(fs.existsSync(path.join(root, "storage-location.json"))).toBe(false);

    // 数据目录不能落在程序安装目录里（exe 的同级目录）。
    const inside = path.join(work, "App", "data");
    fs.mkdirSync(inside, { recursive: true });
    await expect(realTasks(root, { executablePath: path.join(work, "App", "openDesign") }).migrate(inside))
      .rejects.toThrow("数据目录不能使用程序安装目录");
    expect(fs.existsSync(path.join(root, "storage-location.json"))).toBe(false);

    // 回执能把指针写回原目录（Go 在回滚失败后的兜底）。
    const receipt: StorageReceipt = {
      dataDir: target, previousDir: root,
      previousFiles: { "open_ai_canvas.db": "0".repeat(64) },
    };
    await realTasks(root).commit(receipt);
    await realTasks(root).resetPointer(root);
    expect(JSON.parse(fs.readFileSync(path.join(root, "storage-location.json"), "utf8"))).toEqual({ dataDir: root });
    fs.rmSync(work, { recursive: true, force: true });
  }, 120_000);
});
