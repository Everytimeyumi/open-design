"""存储域共享路径/容量原语。

canonical 允许目标尚不存在：逐级回退到已存在的祖先做 EvalSymlinks，再把缺失段拼回，
这样"选一个新文件夹"也能拿到真实路径做重叠判定。
"""
import os
import shutil
import stat
from pathlib import Path

SCRATCH_REL = ("cache", "tmp")
LOCATION_FILE = "storage-location.json"


def canonical(path: str) -> str:
    trimmed = (path or "").strip()
    cleaned = os.path.normpath(trimmed)
    if not os.path.isabs(cleaned) or os.path.dirname(cleaned) == cleaned:
        raise ValueError("请选择磁盘中的文件夹，例如 D:\\OpenDesign")
    missing = []
    current = cleaned
    while True:
        try:
            resolved = os.path.realpath(current)
        except OSError:
            resolved = ""
        if resolved and os.path.exists(resolved):
            for segment in reversed(missing):
                resolved = os.path.join(resolved, segment)
            return resolved
        parent = os.path.dirname(current)
        if parent == current:
            raise ValueError("请选择磁盘中的文件夹，例如 D:\\OpenDesign")
        missing.append(os.path.basename(current))
        current = parent


def contains(root: str, path: str) -> bool:
    try:
        rel = os.path.relpath(path, root)
    except ValueError:
        return False
    return rel != ".." and not rel.startswith(".." + os.sep)


def overlaps(left: str, right: str) -> bool:
    a, b = canonical(left), canonical(right)
    return contains(a, b) or contains(b, a)


def paths_equal(left: str, right: str) -> bool:
    if os.name == "nt":
        return left.lower() == right.lower()
    return left == right


def same_location(left: str, right: str) -> bool:
    a = os.path.normpath((left or "").strip())
    b = os.path.normpath((right or "").strip())
    if not a or not b or a == "." or b == ".":
        return False
    if paths_equal(a, b):
        return True
    try:
        return paths_equal(canonical(a), canonical(b))
    except ValueError:
        return False


def is_scratch(root: str, path: str, is_dir: bool) -> bool:
    """只有自有的 cache/tmp 可丢弃；其它 cache 与 .tmp 文件可能是持久数据，必须复制并校验。"""
    return is_dir and os.path.normpath(path) == os.path.join(os.path.normpath(root), *SCRATCH_REL)


def free_bytes(path: str) -> int:
    """读卷容量，不遍历项目与媒体文件；路径不存在时逐级回退到已存在的祖先。"""
    current = path
    while True:
        if os.path.exists(current):
            return shutil.disk_usage(current).free
        parent = os.path.dirname(current)
        if parent == current:
            raise OSError(f"无法读取磁盘容量: {path}")
        current = parent


def walk_regular(root: str, skip_scratch: bool):
    """产出 (绝对路径, 相对路径, is_dir, mode)；跳过 scratch 子树。不跟随符号链接。

    跳过 scratch 时整棵子树一起跳过：目录本身既不产出也不下降，
    否则复制端会把空壳 `cache/tmp` 重新建出来。

    遍历顺序固定：每层条目按名排序、目录与文件穿插、遇目录先产出再立即下降。
    进度事件的先后与「第一个报错的链接名」都取决于这个顺序，不能自行按类型分组。
    """
    root = os.path.normpath(root)

    def descend(directory: str):
        for name in sorted(os.listdir(directory)):
            full = os.path.join(directory, name)
            info = os.lstat(full)
            is_dir = stat.S_ISDIR(info.st_mode)
            if skip_scratch and is_scratch(root, full, is_dir):
                continue
            rel = os.path.relpath(full, root)
            yield full, rel, is_dir, info.st_mode & 0o777
            if is_dir:
                yield from descend(full)

    yield from descend(root)


def is_local_rel(rel: str) -> bool:
    """相对路径可安全拼接：非空、非绝对、不含 .. 段、不是盘根。"""
    if not rel or os.path.isabs(rel):
        return False
    parts = Path(rel).parts
    return ".." not in parts and rel != "." and os.path.normpath(rel) == rel