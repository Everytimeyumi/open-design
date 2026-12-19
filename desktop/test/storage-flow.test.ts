/**
 * 迁移时序的可测化证明（storage.go:175-231 的等价顺序）。
 *
 * 这里不测文案的每个标点——那由 Go 侧金标准锁死——只测**调用顺序**这条不变量：
 * 指针必须晚于新工作区启动，失败必须回到原目录，且绝不出现「指针指向打不开的目录」的中间态。
 */
import { describe, expect, test } from "bun:test";

import type { DesktopStorageUsage } from "../src/contracts.js";
import {
  cleanupPreviousStorage, migrateWorkspace, type MigrationPorts, type StorageOps,
} from "../src/storage-flow.js";
import type { MigrateOutcome, StorageReceipt } from "../src/storage-tasks.js";

const SOURCE = "/data/old";
const TARGET = "/data/new";
const USAGE: DesktopStorageUsage = { dataDir: TARGET, usedBytes: 10, freeBytes: 20 };
const ROLLBACK_ERROR = "回滚存储目录设置指针失败: errno:EACCES:/config/storage-location.json";

interface Options {
  migrate?: () => Promise<MigrateOutcome>;
  commit?: () => Promise<DesktopStorageUsage>;
  resetPointer?: () => Promise<void>;
  startFailsOn?: string;
  restoreStartFails?: boolean;
  closing?: boolean;
  ready?: boolean;
}

function harness(options: Options): { ports: MigrationPorts; calls: string[] } {
  const calls: string[] = [];
  let started = false;
  const storage: StorageOps = {
    migrate: async (target) => {
      calls.push(`migrate:${target}`);
      if (options.migrate) return options.migrate();
      return {
        dataDir: TARGET, previousDir: SOURCE, previousFiles: { "open_ai_canvas.db": "abc" }, usage: USAGE,
      };
    },
    commit: async (receipt: StorageReceipt) => {
      calls.push(`commit:${receipt.dataDir}`);
      if (options.commit) return options.commit();
      return USAGE;
    },
    resetPointer: async (to) => {
      calls.push(`reset:${to}`);
      if (options.resetPointer) return options.resetPointer();
    },
    cleanup: async () => {
      calls.push("cleanup");
      return USAGE;
    },
    finishMigration: () => { calls.push("finish"); },
  };
  const ports: MigrationPorts = {
    closing: () => Boolean(options.closing),
    ready: () => options.ready !== false,
    dataDir: () => (started ? TARGET : SOURCE),
    stopRuntime: async () => { calls.push("stop"); },
    startRuntime: async (dir) => {
      calls.push(`start:${dir}`);
      if (options.startFailsOn === dir) throw new Error("数据库打不开");
      // 失败路径才会去拉原目录：restore 是唯一 start(SOURCE) 的调用方。
      if (options.restoreStartFails && dir === SOURCE) throw new Error("原目录也起不来");
      started = dir === TARGET;
    },
    install: (dir) => { calls.push(`install:${dir}`); },
    storage: () => storage,
  };
  return { ports, calls };
}

async function failure(body: () => Promise<unknown>): Promise<string> {
  try {
    await body();
  } catch (error) {
    return error instanceof Error ? error.message : String(error);
  }
  throw new Error("预期失败但成功了");
}

describe("迁移编排", () => {
  test("指针在新工作区起来之后才写，成功后才搬家", async () => {
    const { ports, calls } = harness({});
    const usage = await migrateWorkspace(ports, TARGET);
    expect(usage).toEqual(USAGE);
    expect(calls).toEqual(["stop", `migrate:${TARGET}`, `start:${TARGET}`, `commit:${TARGET}`,
      `install:${TARGET}`, "finish"]);
    expect(calls.indexOf(`commit:${TARGET}`)).toBeGreaterThan(calls.indexOf(`start:${TARGET}`));
    expect(calls).not.toContain(`install:${SOURCE}`);
  });

  test("复制失败：指针根本没写，回到原目录", async () => {
    const { ports, calls } = harness({ migrate: async () => { throw new Error("目标磁盘空间不足，请选择其他磁盘"); } });
    const message = await failure(() => migrateWorkspace(ports, TARGET));
    expect(calls).toEqual(["stop", `migrate:${TARGET}`, `start:${SOURCE}`, `install:${SOURCE}`]);
    expect(message).toContain("迁移未完成，已恢复原工作区，存储目录未更改");
    expect(message).toContain("目标磁盘空间不足，请选择其他磁盘");
    expect(message).not.toContain("commit:");
  });

  test("新目录打不开：不落指针，并且把这个原因带回去", async () => {
    const { ports, calls } = harness({ startFailsOn: TARGET });
    const message = await failure(() => migrateWorkspace(ports, TARGET));
    expect(calls).toEqual(["stop", `migrate:${TARGET}`, `start:${TARGET}`, `start:${SOURCE}`, `install:${SOURCE}`]);
    expect(message).toContain("新目录无法打开，继续使用原目录");
    expect(message).toContain("数据库打不开");
    expect(message).toContain("迁移未完成，已恢复原工作区，存储目录未更改");
  });

  test("指针没保存成功：会话回原目录，不需要 reset", async () => {
    const { ports, calls } = harness({ commit: async () => { throw new Error("存储目录设置读回不一致"); } });
    const message = await failure(() => migrateWorkspace(ports, TARGET));
    expect(calls).toEqual(["stop", `migrate:${TARGET}`, `start:${TARGET}`, `commit:${TARGET}`,
      `start:${SOURCE}`, `install:${SOURCE}`]);
    expect(message).toContain("存储目录设置未保存，继续使用原目录");
    expect(message).toContain("迁移未完成，已恢复原工作区，存储目录未更改");
  });

  test("指针回滚失败：恢复会话后把指针写回原目录", async () => {
    const { ports, calls } = harness({ commit: async () => { throw new Error(ROLLBACK_ERROR); } });
    const message = await failure(() => migrateWorkspace(ports, TARGET));
    expect(calls).toEqual(["stop", `migrate:${TARGET}`, `start:${TARGET}`, `commit:${TARGET}`,
      `start:${SOURCE}`, `install:${SOURCE}`, `reset:${SOURCE}`]);
    expect(message).toContain("已恢复原工作区并将存储目录设置重置回原目录");
    expect(message).toContain(ROLLBACK_ERROR);
  });

  test("连指针都写不回去时如实报「可能已指向新目录」", async () => {
    const { ports, calls } = harness({
      commit: async () => { throw new Error(ROLLBACK_ERROR); },
      resetPointer: async () => { throw new Error("errno:EACCES"); },
    });
    const message = await failure(() => migrateWorkspace(ports, TARGET));
    expect(calls).toContain(`reset:${SOURCE}`);
    expect(message).toContain("但存储目录设置可能已指向新目录");
  });

  test("原目录也起不来时不能假装已恢复", async () => {
    const { ports, calls } = harness({
      migrate: async () => { throw new Error("数据目录包含链接，请先处理后再迁移：link"); },
      restoreStartFails: true,
    });
    const message = await failure(() => migrateWorkspace(ports, TARGET));
    expect(calls).toContain(`start:${SOURCE}`);
    expect(message).toContain("原数据已保留，但工作区未能重新打开");
    expect(message).toContain("数据目录包含链接");
    expect(message).toContain("原目录也起不来");
  });

  test("退出应用时不再开始迁移，也没人被动过", async () => {
    const { ports, calls } = harness({ closing: true });
    expect(await failure(() => migrateWorkspace(ports, TARGET))).toBe("应用正在关闭，迁移未开始");
    expect(calls).toEqual([]);
  });

  test("工作区没就绪时拒绝，且不会停掉运行时", async () => {
    const { ports, calls } = harness({ ready: false });
    expect(await failure(() => migrateWorkspace(ports, TARGET))).toContain("工作区尚未就绪，迁移未开始");
    expect(calls).toEqual([]);
  });

  test("清理原目录同样要求就绪，就绪后只跑清理", async () => {
    const blocked = harness({ ready: false });
    expect(await failure(() => cleanupPreviousStorage(blocked.ports))).toBe("当前工作区尚未就绪，暂不清理原目录");
    expect(blocked.calls).toEqual([]);
    const open = harness({});
    expect(await cleanupPreviousStorage(open.ports)).toEqual(USAGE);
    expect(open.calls).toEqual(["cleanup"]);
  });
});
