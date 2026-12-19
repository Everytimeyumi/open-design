"""清理原目录。

调用方必须拒绝仍存活的旧运行时。删除前先校验全部剩余源文件；文件系统失败后重复
清理是安全的，但任何新增或修改的文件都会停止它。scratch 先处理（子进程可能仍持句柄），
保留回执以便句柄关闭后重试；只删空目录，固定 profile 指针保留。
"""
import os
import shutil

from ...runtime import workspace_lock
from .location import migration_location, save_location
from .paths import LOCATION_FILE, SCRATCH_REL, is_local_rel, overlaps
from .snapshot import verify_snapshot


def cleanup_previous(root: str, current: str, acquire_lock=None) -> None:
    location = migration_location(root, current)
    previous_dir = location.get("previousDir") or ""
    previous_files = location.get("previousFiles") or {}
    if not previous_dir or not previous_files:
        raise ValueError("没有可自动清理的原目录")
    if overlaps(current, previous_dir):
        raise ValueError("原目录与当前目录重叠，无法清理")

    acquire = acquire_lock or workspace_lock.acquire
    lock = acquire(previous_dir)
    try:
        verify_snapshot(previous_dir, previous_files, allow_missing=True)
        for rel in previous_files:
            # 快照路径是持久化的不可信数据：防遍历。
            if not is_local_rel(rel) or os.path.normpath(rel) != rel or rel == LOCATION_FILE:
                raise ValueError("迁移记录无效，无法清理")
        scratch = os.path.join(previous_dir, *SCRATCH_REL)
        try:
            # 整目录删除：缺失即成功，但任何真实失败必须报错并保留回执可重试。
            shutil.rmtree(scratch)
        except FileNotFoundError:
            pass
        except OSError as err:
            raise ValueError(
                "临时文件未能清理，当前存储目录不受影响。请检查原目录的访问权限和磁盘状态\n\n"
                f"{err}") from err
        scratch_prefix = os.path.join(*SCRATCH_REL) + os.sep
        for rel in previous_files:
            if rel.startswith(scratch_prefix):
                continue
            try:
                os.unlink(os.path.join(previous_dir, rel))
            except FileNotFoundError:
                pass
            except OSError as err:
                raise ValueError(
                    "原目录清理未完成，当前存储目录不受影响。请保留当前目录并检查错误详情\n\n"
                    f"{err}") from err
        dirs = []
        for dirpath, dirnames, _filenames in os.walk(previous_dir, followlinks=False):
            dirs.append(dirpath)
            dirnames.sort()
        for directory in reversed(dirs):
            try:
                os.rmdir(directory)
            except OSError:
                pass
    finally:
        lock.close()
    save_location(root, {"dataDir": current})