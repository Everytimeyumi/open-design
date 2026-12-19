/**
 * 存储迁移/清理的编排（等价 cmd/desktop/storage.go:83-236 的时序）。
 *
 * 单独成模块只为了一件事：**顺序是可测的**。指针必须在新工作区已经打开之后才写，
 * 所以任何中途失败都只可能留下原指针 + 一份孤儿副本；这条不变量靠假端口就能证明，
 * 不需要起 Electron。业务文案与 Go 逐字一致，前端直接展示。
 */
import type { DesktopStorageUsage } from "./contracts.js";
import type { MigrateOutcome, StorageReceipt } from "./storage-tasks.js";

/** Go 的 LocationRollbackError 前缀：据此区分「指针可能已指向新目录」与「指针没动」。 */
const ROLLBACK_MARKER = "回滚存储目录设置指针失败";

/** 编排只需要存储短进程的这五个动作（StorageTasks 结构上即满足）。 */
export interface StorageOps {
  migrate(target: string): Promise<MigrateOutcome>;
  commit(receipt: StorageReceipt): Promise<DesktopStorageUsage>;
  resetPointer(to: string): Promise<void>;
  cleanup(): Promise<DesktopStorageUsage>;
  finishMigration(): void;
}

export interface MigrationPorts {
  /** 用户正在退出应用：迁移不再开始，restore 也不再拉起重运行时。 */
  closing(): boolean;
  /** boot 就绪且 sidecar 在跑（Go 的 runtime().Ready()）。 */
  ready(): boolean;
  dataDir(): string;
  stopRuntime(): Promise<void>;
  /** 在 dir 上把运行时拉起来（含临时目录重定向）；起不来必须抛。 */
  startRuntime(dir: string): Promise<void>;
  /** 运行时已在 dir 上：搬实例锁、换壳内 dataDir、刷新就绪状态。 */
  install(dir: string): void;
  storage(): StorageOps;
}

/**
 * 停运行时 → 复制+核对 → 新目录起运行时 → 落指针 → 搬家。
 *
 * stopRuntime 在 Node 侧不会失败（stdin → SIGTERM → SIGKILL 三级兜底），
 * 所以 Go 的「工作区未能完整关闭，迁移未开始」分支在这里不可达，不另造错误。
 */
export async function migrateWorkspace(ports: MigrationPorts, target: string): Promise<DesktopStorageUsage> {
  if (ports.closing()) throw new Error("应用正在关闭，迁移未开始");
  if (!ports.ready()) throw new Error("工作区尚未就绪，迁移未开始。请重启 openDesign 后重试");
  const source = ports.dataDir();
  const storage = ports.storage();
  await ports.stopRuntime();
  let outcome;
  try {
    outcome = await storage.migrate(target);
  } catch (error) {
    return restoreWorkspace(ports, source, asError(error), false);
  }
  try {
    await ports.startRuntime(outcome.dataDir);
  } catch (error) {
    return restoreWorkspace(ports, source, new Error(`新目录无法打开，继续使用原目录: ${asError(error).message}`), false);
  }
  try {
    await storage.commit({
      dataDir: outcome.dataDir, previousDir: outcome.previousDir, previousFiles: outcome.previousFiles,
    });
  } catch (error) {
    const cause = asError(error);
    const drifted = cause.message.includes(ROLLBACK_MARKER);
    return restoreWorkspace(ports, source, new Error(drifted
      ? `存储目录设置保存校验失败且未能自动恢复原指针，请检查系统配置目录: ${cause.message}`
      : `存储目录设置未保存，继续使用原目录: ${cause.message}`), drifted);
  }
  ports.install(outcome.dataDir);
  storage.finishMigration();
  return outcome.usage;
}

/** 清理原目录：Go 要求运行时就绪，源目录归短进程自己上锁。 */
export async function cleanupPreviousStorage(ports: MigrationPorts): Promise<DesktopStorageUsage> {
  if (!ports.ready()) throw new Error("当前工作区尚未就绪，暂不清理原目录");
  return ports.storage().cleanup();
}

/**
 * 回到原目录继续用：源目录从没动过，所以只需把运行时拉回来。
 * 指针可能已被写坏时按 Go 的顺序——先恢复会话，再尝试把指针写回原目录。
 */
async function restoreWorkspace(ports: MigrationPorts, source: string, cause: Error,
                                pointerDrifted: boolean): Promise<never> {
  if (ports.closing()) throw cause;
  try {
    await ports.startRuntime(source);
    ports.install(source);
  } catch (error) {
    throw new Error(`迁移未完成，原数据已保留，但工作区未能重新打开。请重启 openDesign\n\n`
      + `${cause.message}\n${asError(error).message}`);
  }
  if (!pointerDrifted) {
    throw new Error(`迁移未完成，已恢复原工作区，存储目录未更改。请查看错误详情\n\n${cause.message}`);
  }
  let reset = false;
  try {
    await ports.storage().resetPointer(source);
    reset = true;
  } catch {
    /* 写不回去也只能如实报「指针可能指向新目录」，绝不能假装指针没动 */
  }
  throw new Error(reset
    ? `迁移未完成，已恢复原工作区并将存储目录设置重置回原目录。请查看错误详情\n\n${cause.message}`
    : `迁移未完成，当前会话已恢复原工作区，但存储目录设置可能已指向新目录，`
      + `请先在存储设置核对并重新保存后再继续操作\n\n${cause.message}`);
}

function asError(error: unknown): Error {
  return error instanceof Error ? error : new Error(String(error));
}
