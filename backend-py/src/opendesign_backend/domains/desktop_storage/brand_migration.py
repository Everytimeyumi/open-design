"""首次启动的品牌自动迁移：OpenDesign 旧根 → openDesign 新根。

判定与执行分离：判定只看「新根空/不存在 且 旧根有内容 且 无显式 env/--data-dir 覆盖」；
执行必须在**开库前**，先取旧目录实例锁，复制+双校验后才写新根指针，失败不写指针、
旧目录原样保留（用户仍可用旧版本打开）。.settings-key 与加密模型配置随目录整体迁移。

迁移可能远超壳的 20s 就绪窗口，所以每个进度点都往 stdout 写一行 NDJSON：壳据此把
就绪判定改成「静默超时」而不是「总时长超时」，同时给用户显示迁移进度。
"""
import json
import os
import shutil
import sys

from ...runtime import storagelocation, workspace_lock
from .location import save_migration
from .migrate import copy_closed_workspace
from .paths import SCRATCH_REL
from .snapshot import snapshot, verify_snapshot


def _emit(observer, progress: dict) -> None:
    if observer is not None:
        observer(progress)
    line = json.dumps({**progress, "phase": "migrating"}, ensure_ascii=False, separators=(",", ":"))
    try:
        sys.stdout.write(line + "\n")
        sys.stdout.flush()
    except OSError:
        pass


def _scratch_only(directory: str) -> bool:
    """目录里只有自有 scratch（cache/tmp 及其内容）时按空对待。

    壳在 sidecar 启动前就会 mkdir 新根并把 TMPDIR 指到 <新根>/cache/tmp；若把它当已有
    数据，首次迁移会被静默跳过，老用户升上来是空库。任何其它残留仍算已有数据。
    """
    entries = os.listdir(directory)
    if entries == ["cache"]:
        cache = os.path.join(directory, "cache")
        return os.path.isdir(cache) and os.listdir(cache) == ["tmp"]
    return not entries


def _clear_scratch(target: str) -> None:
    """清掉壳建的 scratch，让复制端的「目标必须为空」门禁保持严格。"""
    if not os.path.isdir(target):
        return
    shutil.rmtree(os.path.join(target, *SCRATCH_REL), ignore_errors=True)
    for directory in (os.path.join(target, "cache"), target):
        try:
            if os.path.isdir(directory) and not os.listdir(directory):
                os.rmdir(directory)
        except OSError:
            pass


def _exact_directory_entry(directory: str) -> bool:
    """仅接受目录项本身大小写完全匹配，避免大小写不敏感文件系统误认未知目录。"""
    try:
        return (os.path.basename(directory) in os.listdir(os.path.dirname(directory))
                and os.path.isdir(directory) and not os.path.islink(directory))
    except OSError:
        return False


def plan(argv=None) -> dict | None:
    """返回 {source, target, root}；不需要迁移时返回 None。"""
    resolved = storagelocation.resolve_desktop(argv)
    root = resolved[1]
    if not root:
        return None
    target = resolved[0]
    if os.path.exists(target) and not _scratch_only(target):
        return None
    legacy = storagelocation.legacy_root()
    if not _exact_directory_entry(str(legacy)):
        return None
    try:
        source = storagelocation.resolve(str(legacy))
        source_real = os.path.realpath(source)
        legacy_real = os.path.realpath(legacy)
        target_real = os.path.realpath(target)
        root_real = os.path.realpath(root)
        # 只迁移大小写品牌根本身；指针指向的其它目录仍由用户显式管理。
        if source_real != legacy_real:
            return None
        if target_real != root_real or source_real == target_real or not os.listdir(source):
            return None
    except (ValueError, OSError):
        return None
    return {"source": source, "target": target, "root": root}


def execute(migration: dict, observer=None) -> dict:
    source, target, root = migration["source"], migration["target"], migration["root"]
    lock = workspace_lock.acquire(source)
    try:
        files = snapshot(source)
        _clear_scratch(target)
        progress = copy_closed_workspace(source, target, lambda point: _emit(observer, point))
        verify_snapshot(target, files)
        save_migration(root, target, source, files)
        # 复制本身不广播 done，完成文案由这条链路补，壳才能显示「迁移完成」。
        progress["phase"], progress["detail"] = "done", "首次数据迁移完成，正在启动工作区"
        _emit(observer, progress)
        return progress
    finally:
        lock.close()