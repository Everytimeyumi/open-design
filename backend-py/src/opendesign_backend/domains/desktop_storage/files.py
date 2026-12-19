"""平台差异原语。

Windows 上别的进程持句柄时 open/rename 会 EBUSY/权限类失败：开文件重试 3 次并报
「文件仍在使用中」，替换指针时短暂重试；unix 侧 file_in_use 恒为 False，不做无谓等待。
"""
import os
from time import sleep

BUSY_MESSAGE = "文件仍在使用中，请关闭其他 OpenDesign 窗口后重试"
MAX_OPEN_ATTEMPTS = 3
# Windows ERROR_SHARING_VIOLATION / ERROR_LOCK_VIOLATION：文件被别的进程占用。
_WIN_IN_USE = (32, 33)
_WIN_ACCESS_DENIED = 5


def file_in_use(err: OSError) -> bool:
    if os.name != "nt":
        return False
    return getattr(err, "winerror", None) in _WIN_IN_USE


def retryable_replace_error(err: OSError) -> bool:
    if os.name != "nt":
        return False
    return file_in_use(err) or getattr(err, "winerror", None) == _WIN_ACCESS_DENIED


def open_for_read(path: str):
    """只重试使用中错误，其它错误立即上抛。"""
    for attempt in range(MAX_OPEN_ATTEMPTS):
        try:
            return open(path, "rb")
        except OSError as err:
            last = file_in_use(err)
            if not last or attempt == MAX_OPEN_ATTEMPTS - 1:
                if last:
                    raise OSError(f"{BUSY_MESSAGE}: {err}") from err
                raise
            sleep(0.1 * (attempt + 1))


def sync_directory(path: str) -> None:
    """nt 上目录 fsync 会得到访问拒绝，这种情况直接视为成功。"""
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    except OSError as err:
        if os.name == "nt":
            return
        raise err
    finally:
        os.close(fd)
