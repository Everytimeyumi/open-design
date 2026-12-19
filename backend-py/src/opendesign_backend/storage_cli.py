"""桌面存储 CLI：壳在**停掉 sidecar 之后**用短命令进程做迁移/清理（必须由
「无活动运行时」完成的那半段）。

为什么是独立进程而不是 HTTP 端点：复制必须在所有写者停止、SQLite 关闭之后进行，而那时
没有可用的 HTTP 服务；纯 sidecar 拓扑下的做法就是
「壳停运行时 → 短进程干活 → 壳按结果重启」。

输出合同：进度按行 NDJSON 写 stdout（与首次品牌迁移同形，壳的 extractProgressLines 复用），
最终结果只写**最后一行** `{"result":...}` 信封；退出码 0=成功、1=失败。日志走 stderr。
锁合同：migrate/cleanup 必须先取数据目录实例锁（与 sidecar 同一把），拿不到就报另一实例。
迁移分两步：`migrate` 只复制+核对并回传 previousFiles 回执，
壳在新目录开库成功后才用 stdin 把回执交给 `commit` 落指针——坏目录不会被写成当前存储。
"""
import argparse
import json
import os
import sys

from .domains import desktop_storage
from .runtime import storagelocation, workspace_lock

RESULT_PREFIX = '{"result":'


def _progress(phase: str, detail: str, **overrides) -> dict:
    """进度行必须凑齐 6 个字段的全部键（空值也照常输出，不做省略），
    壳的进度条按这些键读数，缺字段会显示成空白。"""
    return {**desktop_storage.new_progress(), "phase": phase, "detail": detail, **overrides}


def _emit(point: dict) -> None:
    sys.stdout.write(json.dumps(point, ensure_ascii=False, separators=(",", ":")) + "\n")
    sys.stdout.flush()


def _fail(message: str) -> int:
    _emit({"result": {"ok": False, "error": message}})
    return 1


def _explicit_refusal(argv) -> str:
    """显式指定数据目录时拒绝 CLI 迁移：必须在应用内迁移，且要说明是哪一种显式。"""
    if (os.environ.get("CANVAS_DESKTOP_DATA_DIR") or os.environ.get("OPENDESIGN_DATA_DIR") or "").strip():
        return "请先移除 CANVAS_DESKTOP_DATA_DIR 环境变量，再在设置中迁移存储目录"
    if any(item == "--data-dir" or item.startswith("--data-dir=") for item in argv):
        return "请先移除 --data-dir 启动参数，再在设置中迁移存储目录"
    return ""


def _usage(path: str, root: str) -> dict:
    usage = desktop_storage.inspect(path)
    location = desktop_storage.migration_location(root, path)
    previous_dir = location.get("previousDir") or ""
    if previous_dir and location.get("previousFiles"):
        try:
            previous = desktop_storage.inspect(previous_dir)
        except OSError:
            return usage
        return desktop_storage.with_previous(usage, previous_dir, previous["usedBytes"])
    return usage


def command_usage(args) -> int:
    data_dir, root = storagelocation.resolve_desktop(args.argv or [])
    _emit({"result": {"ok": True, "usage": _usage(data_dir, root or str(storagelocation.default_root()))}})
    return 0


def command_validate(args) -> int:
    data_dir, _root = storagelocation.resolve_desktop(args.argv or [])
    try:
        target = desktop_storage.validate(data_dir, args.target)
    except (ValueError, OSError) as err:
        return _fail(str(err))
    _emit({"result": {"ok": True, "target": target, "usage": _usage(data_dir, "")["usedBytes"]}})
    return 0


def command_migrate(args) -> int:
    """停运行时后复制：锁源 → 快照 → 私有 stage 双校验复制 → 双向核对 → 回迁移回执。

    指针不在这一步写（见 command_commit）：新目录能被运行时打开之后才留记录，
    失败或还没开库时原目录与原指针都不动。
    """
    refusal = _explicit_refusal(args.argv or [])
    if refusal:
        return _fail(refusal)
    data_dir, root = storagelocation.resolve_desktop(args.argv or [])
    if not root:
        return _fail("请使用应用内存储设置迁移，或移除显式数据目录后再试")
    _emit(_progress("preparing", "正在检查存储目录与磁盘空间"))
    try:
        target = desktop_storage.validate(data_dir, args.target)
    except (ValueError, OSError) as err:
        return _fail(str(err))
    if args.exe_dir and desktop_storage.overlaps(os.path.dirname(args.exe_dir), target):
        return _fail("数据目录不能使用程序安装目录")
    try:
        lock = workspace_lock.acquire(data_dir)
    except (RuntimeError, OSError) as err:
        return _fail(str(err))
    try:
        try:
            _emit(_progress("processing", "正在检查原目录文件"))
            files = desktop_storage.snapshot(data_dir)
            # 沿用复制结束时的计数，核对阶段只换文案。
            final = desktop_storage.copy_closed_workspace(data_dir, target, _emit)
            _emit({**final, "phase": "processing", "detail": "正在核对原目录与新目录的完整性"})
            desktop_storage.verify_snapshot(data_dir, files)
            desktop_storage.verify_snapshot(target, files)
        except (ValueError, OSError, RuntimeError) as err:
            return _fail(f"迁移失败，原数据已保留: {err}")
        # 指针**不在这里写**：必须等在新目录开库成功后才落指针，
        # 否则首次启动失败的会话会留下指向坏目录的设置。壳开完新运行时再调 commit。
        usage = desktop_storage.inspect(target)
        _emit({"result": {"ok": True, "dataDir": target, "previousDir": data_dir,
                          "usage": usage, "previousFiles": files}})
        return 0
    finally:
        lock.close()


def command_commit(args) -> int:
    """把 migrate 的回执（stdin JSON）落成迁移指针。"""
    _data_dir, root = storagelocation.resolve_desktop(args.argv or [])
    if not root:
        return _fail("请使用应用内存储设置迁移，或移除显式数据目录后再试")
    try:
        receipt = json.loads(sys.stdin.read() or "")
    except ValueError as err:
        return _fail(f"迁移回执无法解析: {err}")
    target = (receipt.get("dataDir") or "").strip()
    previous = (receipt.get("previousDir") or "").strip()
    files = receipt.get("previousFiles") or {}
    if not target or not previous or not isinstance(files, dict) or not files:
        return _fail("迁移回执无效")
    try:
        desktop_storage.save_migration(root, target, previous, files)
    except (ValueError, OSError, RuntimeError) as err:
        return _fail(str(err))
    _emit({"result": {"ok": True, "usage": desktop_storage.inspect(target)}})
    return 0


def command_reset_pointer(args) -> int:
    """把指针显式写回某个目录：回滚失败后的强制对齐入口。

    壳只有在「commit 报回滚失败」时才需要它——那时指针可能已指向新目录，
    而工作区被恢复到了原目录，必须强制对齐，否则下次启动会开到坏目录。
    """
    _data_dir, root = storagelocation.resolve_desktop(args.argv or [])
    if not root:
        return _fail("请使用应用内存储设置迁移，或移除显式数据目录后再试")
    try:
        desktop_storage.save(root, args.to)
    except (ValueError, OSError, RuntimeError) as err:
        return _fail(str(err))
    _emit({"result": {"ok": True, "usage": desktop_storage.inspect(args.to)}})
    return 0


def command_cleanup(args) -> int:
    data_dir, root = storagelocation.resolve_desktop(args.argv or [])
    if not root:
        return _fail("请使用应用内存储设置清理，或移除显式数据目录后再试")
    try:
        desktop_storage.cleanup_previous(root, data_dir, workspace_lock.acquire)
    except (ValueError, OSError, RuntimeError) as err:
        return _fail(str(err))
    _emit({"result": {"ok": True, "usage": _usage(data_dir, root)}})
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="opendesign-storage", description="OpenDesign 桌面存储维护命令")
    sub = parser.add_subparsers(dest="command", required=True)
    for name, handler in (("usage", command_usage), ("validate", command_validate),
                          ("migrate", command_migrate), ("commit", command_commit),
                          ("reset-pointer", command_reset_pointer), ("cleanup", command_cleanup)):
        entry = sub.add_parser(name)
        if name in ("validate", "migrate"):
            entry.add_argument("--target", required=True)
        if name == "reset-pointer":
            entry.add_argument("--to", required=True)
        entry.add_argument("--argv", default="[]", help="需要透传给数据目录判定的原始启动参数（JSON 数组）")
        if name == "migrate":
            entry.add_argument("--exe-dir", default="", help="程序所在目录，用于拒绝把数据放进安装目录")
        entry.set_defaults(handler=handler)
    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(sys.argv[1:] if argv is None else list(argv))
    args.argv = [str(item) for item in json.loads(args.argv)]
    try:
        return args.handler(args)
    except KeyboardInterrupt:
        return _fail("迁移已取消")


if __name__ == "__main__":
    sys.exit(main())
