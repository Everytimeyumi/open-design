"""迁移校验与复制。

调用方必须先停所有写者并关闭 SQLite。复制进**私有 stage**、逐文件写后重读 sha256
双校验、再发布目录；源目录始终不动。任何一步失败都清掉 stage，原数据保留。
Progress 从不暴露单个文件路径或内容。
"""
import hashlib
import os
import shutil
import tempfile

from .files import open_for_read
from .paths import canonical, contains, free_bytes, is_scratch, walk_regular
from .usage import inspect

MIN_FREE_MARGIN = 16 << 20
_CHUNK = 256 << 10


class MigrationCancelled(RuntimeError):
    """取消信号：调用方取消后必须停止，且源目录与已建 stage 都不留残留。"""


def new_progress() -> dict:
    return {"phase": "preparing", "detail": "正在统计待迁移文件",
            "loadedBytes": 0, "totalBytes": 0, "completedFiles": 0, "totalFiles": 0}


def validate(source: str, target: str) -> str:
    source = canonical(source)
    target = canonical(target)
    if contains(source, target) or contains(target, source):
        raise ValueError("新目录不能与当前数据目录重叠")
    if os.path.isdir(target) and os.listdir(target):
        raise ValueError("请选择空文件夹，避免覆盖已有文件")
    try:
        os.makedirs(target, mode=0o700, exist_ok=True)
        fd, probe = tempfile.mkstemp(prefix=".opendesign-write-check-", dir=target)
        os.close(fd)
        os.unlink(probe)
    except OSError as err:
        raise ValueError(f"新目录无法写入: {err}") from err
    usage = inspect(source, migrating=True)
    if free_bytes(target) < usage["usedBytes"] + MIN_FREE_MARGIN:
        raise ValueError("目标磁盘空间不足，请选择其他磁盘")
    return target


def _copy_verified(source: str, dest: str, mode: int, on_copied=None, on_verifying=None,
                   should_cancel=None) -> None:
    digest = hashlib.sha256()
    with open_for_read(source) as reader:
        fd = os.open(dest, os.O_CREAT | os.O_EXCL | os.O_WRONLY, mode)
        with os.fdopen(fd, "wb") as writer:
            while True:
                if should_cancel is not None:
                    should_cancel()
                chunk = reader.read(_CHUNK)
                if not chunk:
                    break
                digest.update(chunk)
                writer.write(chunk)
                if on_copied is not None:
                    on_copied(len(chunk))
            writer.flush()
            os.fsync(writer.fileno())
    if on_verifying is not None:
        on_verifying()
    verified = hashlib.sha256()
    with open(dest, "rb") as check:
        while True:
            chunk = check.read(_CHUNK)
            if not chunk:
                break
            verified.update(chunk)
    if digest.digest() != verified.digest():
        raise ValueError("迁移文件校验失败，原数据已保留")


def copy_closed_workspace(source: str, target: str, observer=None, is_cancelled=None) -> dict:
    progress = new_progress()

    def observe():
        if observer is not None:
            observer(dict(progress))

    def check_cancelled():
        if is_cancelled is not None and is_cancelled():
            raise MigrationCancelled("迁移已取消")

    observe()
    check_cancelled()
    target = validate(source, target)
    source = canonical(source)

    if observer is not None:
        for full, _rel, is_dir, _mode in walk_regular(source, skip_scratch=True):
            check_cancelled()
            if is_dir or os.path.islink(full) or not os.path.isfile(full):
                continue
            progress["totalBytes"] += os.lstat(full).st_size
            progress["totalFiles"] += 1

    stage = tempfile.mkdtemp(prefix=".opendesign-migrate-", dir=os.path.dirname(target))
    try:
        for full, rel, is_dir, mode in walk_regular(source, skip_scratch=True):
            check_cancelled()
            if os.path.islink(full):
                raise ValueError(f"数据目录包含链接，请先处理后再迁移：{rel}")
            dest = os.path.join(stage, rel)
            if is_dir:
                os.makedirs(dest, mode=mode, exist_ok=True)
                continue
            if not os.path.isfile(full):
                raise ValueError(f"无法迁移特殊文件：{rel}")
            progress["phase"], progress["detail"] = "transferring", "正在复制文件"
            observe()

            def on_copied(count: int):
                progress["loadedBytes"] += count
                observe()

            def on_verifying():
                progress["phase"], progress["detail"] = "processing", "正在校验已复制的文件"
                observe()

            _copy_verified(full, dest, mode, on_copied, on_verifying, check_cancelled)
            progress["completedFiles"] += 1
            observe()

        # 重查而不是删除别的进程可能放进来的东西。
        if os.listdir(target):
            raise ValueError("目标目录已有文件，迁移已停止")
        os.rmdir(target)
        os.rename(stage, target)
    finally:
        if os.path.exists(stage):
            shutil.rmtree(stage, ignore_errors=True)
    # copy 不广播 done：完成文案由调用方（壳/CLI）在自己那一步设置，避免两处抢话。
    progress["phase"], progress["detail"] = "done", "迁移完成"
    return progress