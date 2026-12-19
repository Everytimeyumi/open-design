"""迁移快照与校验。

快照只含哈希，绝不含文件内容或凭据。跳过 scratch 与固定 profile 指针文件；
遇到链接或特殊文件直接拒绝（不能把链接当常规文件复制）。
"""
import hashlib
import os

from .files import open_for_read
from .paths import LOCATION_FILE, is_scratch, walk_regular

_CHUNK = 256 << 10


def _hash_file(path: str) -> str:
    digest = hashlib.sha256()
    with open_for_read(path) as handle:
        while True:
            chunk = handle.read(_CHUNK)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def snapshot(directory: str) -> dict:
    files = {}
    for full, rel, is_dir, _mode in walk_regular(directory, skip_scratch=True):
        if is_dir:
            if os.path.islink(full):
                raise ValueError("数据目录含链接或特殊文件，无法清理或迁移")
            continue
        if rel == LOCATION_FILE:
            continue
        if os.path.islink(full) or not os.path.isfile(full):
            raise ValueError("数据目录含链接或特殊文件，无法清理或迁移")
        files[rel] = _hash_file(full)
    return files


def verify_snapshot(directory: str, files: dict, allow_missing: bool = False) -> None:
    current = snapshot(directory)
    for rel, digest in current.items():
        if files.get(rel) != digest:
            raise ValueError("原目录有新增或修改的数据，已停止清理，请保留并检查原目录")
    if not allow_missing and len(current) != len(files):
        raise ValueError("迁移文件数量不一致，原数据已保留")