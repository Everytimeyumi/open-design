"""目录用量。

Usage 5 字段，previousDir/previousBytes 空值时省略；只统计常规文件，
迁移态跳过 scratch（cache/tmp），因为那部分不会被复制。
"""
import os

from .paths import free_bytes, is_scratch, walk_regular


def inspect(path: str, migrating: bool = False) -> dict:
    used = 0
    for full, _rel, is_dir, _mode in walk_regular(path, skip_scratch=migrating):
        if is_dir:
            continue
        if os.path.islink(full) or not os.path.isfile(full):
            continue
        used += os.lstat(full).st_size
    return {"dataDir": path, "usedBytes": used, "freeBytes": free_bytes(path)}


def with_previous(usage: dict, previous_dir: str, previous_bytes: int) -> dict:
    out = dict(usage)
    if previous_dir:
        out["previousDir"] = previous_dir
    if previous_bytes:
        out["previousBytes"] = previous_bytes
    return out