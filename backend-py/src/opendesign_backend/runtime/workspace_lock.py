"""数据目录实例锁。

锁文件放在数据目录**旁边**而不是里面：拷贝或删除目录内容都不能替换掉被锁的 inode。
所有本地运行时必须**先获锁再开库**。获锁失败即另一个实例正在用这份数据。
"""
import os
from pathlib import Path

LOCK_MESSAGE = "此数据目录正在被另一实例使用，请先关闭其他 OpenDesign 窗口"


class WorkspaceLockedError(RuntimeError):
    def __init__(self):
        super().__init__(LOCK_MESSAGE)


def lock_path(data_dir: str) -> Path:
    canonical = Path(os.path.realpath(data_dir))
    return canonical.parent / ("." + canonical.name + ".opendesign-lock")


def _try_lock(fh):
    if os.name == "nt":
        import msvcrt
        fh.seek(0)
        msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def acquire(data_dir: str):
    """返回保持打开的文件句柄；调用方必须持有它直到进程退出（关闭即释放）。

    flock 是权威锁（进程死亡自动释放，含 SIGKILL）。额外写入 pid 供跨语言识别残留锁：
    Electron 壳用 O_EXCL+pid 存活探测做单实例门禁，读到空文件会误判持有者仍在。
    """
    path = lock_path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    fh = open(path, "a+b")
    try:
        os.chmod(path, 0o600)
        _try_lock(fh)
        fh.seek(0)
        fh.truncate()
        fh.write(str(os.getpid()).encode())
        fh.flush()
        os.fsync(fh.fileno())
    except OSError:
        fh.close()
        raise WorkspaceLockedError() from None
    return fh


def overlaps(left: str, right: str) -> bool:
    a = Path(os.path.realpath(left))
    b = Path(os.path.realpath(right))
    return a == b or a in b.parents or b in a.parents