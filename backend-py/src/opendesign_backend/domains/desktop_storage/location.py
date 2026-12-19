"""存储目录指针写入与回滚。

指针留在系统 profile，与所选数据卷无关。写入必须：临时文件 0600 + fsync + rename
+ 目录 fsync + **读回比对**；任何一步失败都回滚到旧指针（原本没有指针则删除），
回滚再失败要报 ErrLocationRollbackFailed——绝不能留下半写状态让下次启动读不到数据。
"""
import json
import os
import tempfile
from time import sleep

from .files import open_for_read, retryable_replace_error, sync_directory

from ...runtime import storagelocation
from .paths import LOCATION_FILE, canonical, paths_equal, same_location

ROLLBACK_FAILED = "回滚存储目录设置指针失败"


class LocationRollbackError(RuntimeError):
    pass


def _marshal(location: dict) -> bytes:
    """指针字节必须逐字节稳定：字段序 dataDir→previousDir→previousFiles（后两者空值
    省略）、字典键按码点序、并保留 HTML 转义（< > & 变 \u003c 等）。
    写入方与校验方读的是同一份文件，任何字节差都会让「读回比对」误判。"""
    ordered = {"dataDir": location["dataDir"]}
    if location.get("previousDir"):
        ordered["previousDir"] = location["previousDir"]
    if location.get("previousFiles"):
        ordered["previousFiles"] = dict(sorted(location["previousFiles"].items()))
    body = json.dumps(ordered, ensure_ascii=False, separators=(",", ":"))
    body = body.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    return body.encode("utf-8")


def _sync_directory(path: str) -> None:
    sync_directory(path)


def _read_pointer(root: str, prefix: str = ""):
    """指针按普通文件读：目录/权限/损坏都要带着业务上下文抛出，不能当成「没有指针」。"""
    try:
        with open_for_read(os.path.join(root, LOCATION_FILE)) as handle:
            return handle.read()
    except FileNotFoundError:
        return None
    except OSError as err:
        raise ValueError(f"{prefix}: {err}" if prefix else str(err)) from err


def _replace_pointer(temp: str, target: str) -> None:
    """先解除只读位再替换，权限类失败短暂重试（Windows 上
    只读指针会直接拒绝 rename，而用户可能刚手动 chmod 过）。"""
    for attempt in range(6):
        try:
            os.chmod(target, 0o600)
        except OSError:
            pass
        try:
            os.replace(temp, target)
            return
        except OSError as err:
            if not retryable_replace_error(err) or attempt == 5:
                raise
            sleep(0.04 * (attempt + 1))


def migration_location(root: str, current: str) -> dict:
    """指针里的 dataDir 必须就是当前目录，否则视为无迁移记录。"""
    root = os.path.normpath((root or "").strip())
    body = _read_pointer(root)
    if body is None:
        return {}
    location = json.loads(body.lstrip(b"\xef\xbb\xbf"))
    # 两个目录都先 canonical 化：空/相对/磁盘根都报「请选择磁盘中的文件夹」，不能静默当作无记录。
    if not paths_equal(canonical(current), canonical((location.get("dataDir") or "").strip())):
        return {}
    return location


def save(root: str, data_dir: str, previous_dir: str = "") -> None:
    save_location(root, {"dataDir": data_dir, "previousDir": previous_dir})


def save_migration(root: str, data_dir: str, previous_dir: str, files: dict) -> None:
    save_location(root, {"dataDir": data_dir, "previousDir": previous_dir, "previousFiles": files})


def save_location(root: str, location: dict) -> None:
    root = os.path.normpath((root or "").strip())
    data_dir = os.path.normpath((location.get("dataDir") or "").strip())
    previous_dir = (location.get("previousDir") or "").strip()
    previous_dir = os.path.normpath(previous_dir) if previous_dir else ""
    if (not root or root == "." or not os.path.isabs(root)
            or not data_dir or data_dir == "." or not os.path.isabs(data_dir)
            or os.path.dirname(data_dir) == data_dir):
        raise ValueError("存储目录设置无效")
    if not os.path.isdir(data_dir):
        raise ValueError(f"存储目录无法访问，请连接对应磁盘后重试：{data_dir}")

    normalized = {"dataDir": data_dir}
    if previous_dir:
        normalized["previousDir"] = previous_dir
    if location.get("previousFiles"):
        normalized["previousFiles"] = location["previousFiles"]
    body = _marshal(normalized)
    decoded = json.loads(body)
    if not same_location(decoded.get("dataDir", ""), data_dir):
        raise ValueError("存储目录设置校验失败")

    os.makedirs(root, mode=0o700, exist_ok=True)
    target = os.path.join(root, LOCATION_FILE)
    previous_bytes = _read_pointer(root, "读取既有存储目录设置失败")
    had_previous = previous_bytes is not None

    def rollback():
        if not had_previous:
            try:
                os.unlink(target)
            except FileNotFoundError:
                pass
            return
        fd, tmp = tempfile.mkstemp(prefix=".storage-location-rollback-", dir=root)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(previous_bytes)
                handle.flush()
                os.fsync(handle.fileno())
            _replace_pointer(tmp, target)
            _sync_directory(root)
        except OSError:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def with_rollback(cause: Exception):
        try:
            rollback()
        except OSError as err:
            raise LocationRollbackError(f"{cause} ({ROLLBACK_FAILED}: {err})") from err
        return cause

    fd, tmp = tempfile.mkstemp(prefix=".storage-location-", dir=root)
    try:
        with os.fdopen(fd, "wb") as handle:
            os.chmod(tmp, 0o600)
            handle.write(body)
            handle.flush()
            os.fsync(handle.fileno())
        _replace_pointer(tmp, target)
    finally:
        if os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass

    try:
        _sync_directory(root)
    except OSError as err:
        raise with_rollback(err)
    try:
        resolved = storagelocation.resolve(root)
    except (ValueError, OSError) as err:
        raise with_rollback(ValueError(f"校验存储目录设置失败: {err}"))
    if not same_location(resolved, data_dir):
        raise with_rollback(ValueError(f"存储目录设置读回不一致: 读回 {resolved}，期望 {data_dir}"))