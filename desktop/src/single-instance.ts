/**
 * 按数据目录 keyed 的单实例锁（等价 desktopstorage/lock.go + skill_links.go:52-54）。
 *
 * Electron 的 requestSingleInstanceLock 是**全局**的，而源合同要求同一数据目录互斥、
 * 不同数据目录允许并存，所以必须自建 flock。锁文件放在数据目录**旁边**，
 * 拷贝/删除目录内容都不能替换被锁的 inode。
 */
import { createHash } from "node:crypto";
import fs from "node:fs";
import path from "node:path";

export const LOCK_MESSAGE = "此数据目录正在被另一实例使用，请先关闭其他 openDesign 窗口";

export function instanceId(dataDir: string): string {
  return "opendesign-" + createHash("sha256").update(dataDir).digest("hex");
}

export function lockPath(dataDir: string): string {
  const canonical = fs.realpathSync(dataDir);
  return path.join(path.dirname(canonical), "." + path.basename(canonical) + ".opendesign-lock");
}

export interface InstanceLock {
  id: string;
  path: string;
  release: () => void;
}

/**
 * 取锁。flock 在 Node 里没有原生 API，用 O_EXCL 独占创建 + pid 存活探测等价实现：
 * 残留锁（持有进程已死）会被回收，避免父进程被 SIGKILL 后永久 workspace_locked。
 */
export function acquireInstanceLock(dataDir: string): InstanceLock {
  const file = lockPath(dataDir);
  fs.mkdirSync(path.dirname(file), { recursive: true });
  const id = instanceId(fs.realpathSync(dataDir));
  for (let attempt = 0; attempt < 2; attempt += 1) {
    try {
      const fd = fs.openSync(file, "wx", 0o600);
      fs.writeSync(fd, String(process.pid));
      fs.fsyncSync(fd);
      fs.closeSync(fd);
      return { id, path: file, release: () => releaseIfOwner(file) };
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code !== "EEXIST") throw error;
      if (attempt === 0 && reclaimStaleLock(file)) continue;
      throw new Error(LOCK_MESSAGE);
    }
  }
  throw new Error(LOCK_MESSAGE);
}

/**
 * 迁移成功后把实例锁搬到新目录旁边。
 *
 * 新目录的锁文件此刻可能已被我们自己的 sidecar 用 flock 占住（sidecar 先起、壳后搬家），
 * 那是父子进程之间的同一份所有权，不能当「另一个实例」。所以这里**只认领路径、绝不 unlink**
 * ——删掉正在被 flock 的 inode 会让第三个实例开出新文件并重复加锁。
 */
export function claimInstanceLock(dataDir: string, childPid: number): InstanceLock {
  const file = lockPath(dataDir);
  const id = instanceId(fs.realpathSync(dataDir));
  const owned: InstanceLock = { id, path: file, release: () => releaseIfOwner(file) };
  for (let attempt = 0; attempt < 2; attempt += 1) {
    try {
      const fd = fs.openSync(file, "wx", 0o600);
      fs.writeSync(fd, String(process.pid));
      fs.fsyncSync(fd);
      fs.closeSync(fd);
      return owned;
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code !== "EEXIST") throw error;
      const holder = readLockPid(file);
      if (holder === process.pid || (childPid !== 0 && holder === childPid)) {
        return { id, path: file, release: () => { /* 持有者是子进程：随它自己释放 */ } };
      }
      if (attempt === 0 && reclaimStaleLock(file)) continue;
      throw new Error(LOCK_MESSAGE);
    }
  }
  throw new Error(LOCK_MESSAGE);
}

function readLockPid(file: string): number {
  try {
    return Number.parseInt(fs.readFileSync(file, "utf8").trim(), 10);
  } catch {
    return 0;
  }
}

function reclaimStaleLock(file: string): boolean {
  let pid = 0;
  try {
    pid = Number.parseInt(fs.readFileSync(file, "utf8").trim(), 10);
  } catch {
    return false;
  }
  if (!Number.isFinite(pid) || pid <= 0 || pid === process.pid) return false;
  try {
    process.kill(pid, 0);
    return false;
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code !== "ESRCH") return false;
  }
  try {
    fs.unlinkSync(file);
    return true;
  } catch {
    return false;
  }
}

function releaseIfOwner(file: string): void {
  try {
    if (Number.parseInt(fs.readFileSync(file, "utf8").trim(), 10) === process.pid) fs.unlinkSync(file);
  } catch {
    /* 已被回收或不属于本进程：不动 */
  }
}
