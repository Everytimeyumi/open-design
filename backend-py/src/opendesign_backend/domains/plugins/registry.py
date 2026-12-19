"""插件注册表权威存储。

SystemSetting `plugin_registry`（JSON []RegistryRecord）是唯一持久注册表权威；
plugin_platform_states / user_plugin_states 承载平台/用户启用态。commit 事务化：
写 registry JSON + 可选平台 upsert + 可选删除某插件全部状态。包 blob 在 dataDir/plugin-packages，
package(id) 按 record.PackageSHA256 校验。全部 v29 表，无 schema 变更。
"""
import errno
import hashlib
import json
import os
import re
import secrets
import stat
import zipfile
from datetime import datetime
from pathlib import Path

from ...kernel.errors import AppError
from ...runtime.dbutil import _db_now

REGISTRY_SETTING_KEY = "plugin_registry"
_PACKAGE_NAME_RE = re.compile(r"([0-9a-f]{64})\.opendesign-plugin\Z")
_PACKAGE_MAX_BYTES = 48 << 20


def _rows(conn, sql, params=()):
    cursor = conn.execute(sql, params)
    columns = [d[0] for d in cursor.description]
    return [dict(zip(columns, row)) for row in cursor.fetchall()]


def load_registry(conn):
    """从系统设置读取插件注册表，返回 (records, found)。"""
    row = conn.execute("SELECT value_json FROM system_settings WHERE key = ?",
                       (REGISTRY_SETTING_KEY,)).fetchone()
    if row is None:
        return [], False
    try:
        records = json.loads(row[0]) if row[0] else []
    except ValueError:
        raise AppError(500, "插件 registry 数据无法解析")
    if not isinstance(records, list):
        raise AppError(500, "插件 registry 数据无法解析")
    return records, True


def registry_record(conn, plugin_id):
    records, _ = load_registry(conn)
    for record in records:
        if record.get("id") == plugin_id:
            return record
    return None


def commit_plugin_registry(conn, records, platform=None, delete_id=""):
    """事务化写 registry；上传写入器的临时包名在同一提交内规范化为内容寻址名。"""
    plans = _canonicalize_uploaded_packages(records)
    applied = []
    try:
        for record, source, target, target_existed in plans:
            if target_existed:
                source.unlink()
            else:
                os.replace(source, target)
            applied.append((record, source, target, target_existed))
            record["packagePath"] = target.name
        _commit_plugin_registry(conn, records, platform, delete_id)
    except Exception:
        rollback_errors = []
        for record, source, target, target_existed in reversed(applied):
            try:
                if target_existed:
                    os.link(target, source)
                else:
                    os.replace(target, source)
                record["packagePath"] = source.name
            except OSError as err:
                rollback_errors.append(err)
        if rollback_errors:
            raise AppError(500, "插件包规范化回滚失败", reason="plugin_package_rollback_failed") from rollback_errors[0]
        raise


def _commit_plugin_registry(conn, records, platform=None, delete_id=""):
    data = json.dumps(records, ensure_ascii=False, separators=(",", ":"))
    now = _db_now()
    with conn:
        conn.execute(
            "INSERT INTO system_settings (key, value_json, updated_by, created_at, updated_at) "
            "VALUES (?, ?, '', ?, ?) ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json, "
            "updated_at = excluded.updated_at",
            (REGISTRY_SETTING_KEY, data, now, now))
        if delete_id:
            conn.execute("DELETE FROM user_plugin_states WHERE plugin_id = ?", (delete_id,))
            conn.execute("DELETE FROM plugin_platform_states WHERE plugin_id = ?", (delete_id,))
        if platform is not None:
            _upsert_platform(conn, platform, now)


def _upsert_platform(conn, platform, now):
    conn.execute(
        "INSERT INTO plugin_platform_states (plugin_id, available, updated_by, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?) ON CONFLICT(plugin_id) DO UPDATE SET available = excluded.available, "
        "updated_by = excluded.updated_by, updated_at = excluded.updated_at",
        (platform["pluginId"], 1 if platform.get("available") else 0,
         platform.get("updatedBy", ""), now, now))


def platform_state(conn, plugin_id):
    rows = _rows(conn, "SELECT plugin_id, available, updated_by FROM plugin_platform_states WHERE plugin_id = ?",
                 (plugin_id,))
    if not rows:
        return None
    row = rows[0]
    return {"pluginId": row["plugin_id"], "available": bool(row["available"]),
            "updatedBy": row["updated_by"] or ""}


def user_plugin_state(conn, user_id, plugin_id):
    rows = _rows(conn, "SELECT id, user_id, plugin_id, enabled FROM user_plugin_states "
                 "WHERE user_id = ? AND plugin_id = ?", (user_id, plugin_id))
    if not rows:
        return None
    row = rows[0]
    return {"id": row["id"], "userId": row["user_id"], "pluginId": row["plugin_id"],
            "enabled": bool(row["enabled"])}


def save_plugin_platform_state(conn, plugin_id, available, updated_by=""):
    now = _db_now()
    with conn:
        _upsert_platform(conn, {"pluginId": plugin_id, "available": available, "updatedBy": updated_by}, now)


def save_user_plugin_state(conn, user_id, plugin_id, enabled):
    now = _db_now()
    with conn:
        conn.execute(
            "INSERT INTO user_plugin_states (id, user_id, plugin_id, enabled, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(user_id, plugin_id) DO UPDATE SET "
            "enabled = excluded.enabled, updated_at = excluded.updated_at",
            (secrets.token_hex(16), user_id, plugin_id, 1 if enabled else 0, now, now))


def delete_plugin_states(conn, plugin_id):
    with conn:
        conn.execute("DELETE FROM user_plugin_states WHERE plugin_id = ?", (plugin_id,))
        conn.execute("DELETE FROM plugin_platform_states WHERE plugin_id = ?", (plugin_id,))


def enabled_plugin_user_counts(conn):
    rows = _rows(conn, "SELECT plugin_id, COUNT(*) AS count FROM user_plugin_states "
                 "WHERE enabled = 1 GROUP BY plugin_id")
    return {row["plugin_id"]: row["count"] for row in rows}


def package_dir(data_dir):
    return Path(data_dir) / "plugin-packages"


def _expected_sha(record):
    expected = (record.get("packageSha256") or "").strip()
    if not re.fullmatch(r"[0-9a-f]{64}", expected):
        raise AppError(409, "插件包缺少有效 SHA-256", reason="plugin_package_checksum_mismatch")
    return expected


def validate_package_reference(record):
    """包引用必须且只能是 <sha256>.opendesign-plugin；不接受其它兼容名。"""
    package_path = (record.get("packagePath") or "").strip()
    if not package_path:
        raise AppError(404, "插件没有可下载的安装包", reason="plugin_package_not_found")
    expected = _expected_sha(record)
    matched = _PACKAGE_NAME_RE.fullmatch(package_path)
    if matched is None or matched.group(1) != expected:
        raise AppError(400, "插件包路径或哈希标识无效", reason="plugin_file_path_invalid")
    return package_path, expected


def _read_regular_file(path, expected):
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        raise AppError(404, "插件安装包不存在", reason="plugin_package_not_found")
    except OSError as err:
        reason = "plugin_file_path_invalid" if err.errno == errno.ELOOP else "plugin_package_unreadable"
        raise AppError(400, "插件安装包无法读取", reason=reason) from err
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise AppError(400, "插件安装包不是普通文件", reason="plugin_file_path_invalid")
        with os.fdopen(fd, "rb") as handle:
            fd = -1
            data = handle.read(_PACKAGE_MAX_BYTES + 1)
    except AppError:
        raise
    except OSError as err:
        raise AppError(400, "插件安装包无法读取", reason="plugin_package_unreadable") from err
    finally:
        if fd >= 0:
            os.close(fd)
    if len(data) > _PACKAGE_MAX_BYTES:
        raise AppError(409, "插件安装包超过大小限制", reason="plugin_package_corrupt")
    if hashlib.sha256(data).hexdigest() != expected:
        raise AppError(409, "插件包校验失败", reason="plugin_package_checksum_mismatch")
    return data


def _verify_package_data(data, expected):
    if hashlib.sha256(data).hexdigest() != expected:
        raise AppError(409, "插件包校验失败", reason="plugin_package_checksum_mismatch")
    from ..plugins import install as plugins_install
    try:
        plugins_install.parse_plugin_package(data)
    except (AppError, zipfile.BadZipFile, RuntimeError, OSError, EOFError, ValueError) as err:
        raise AppError(409, "插件包损坏", reason="plugin_package_corrupt") from err


def _read_verified_package(path, expected):
    data = _read_regular_file(path, expected)
    _verify_package_data(data, expected)
    return data


def package_bytes_from_record(record, data_dir):
    """读取唯一规范包，校验路径、文件类型、权限、内容哈希与 ZIP 完整性。"""
    package_path, expected = validate_package_reference(record)
    try:
        root = package_dir(data_dir).resolve()
        target = root / package_path
        resolved = target.resolve()
        resolved.relative_to(root)
        if resolved.parent != root:
            raise ValueError("package escaped root")
    except ValueError as err:
        raise AppError(400, "插件包路径越界", reason="plugin_file_path_invalid") from err
    except OSError as err:
        raise AppError(400, "插件包路径无法访问", reason="plugin_package_unreadable") from err
    return _read_verified_package(target, expected)


def package_bytes(conn, data_dir, plugin_id):
    record = registry_record(conn, plugin_id)
    if record is None:
        raise AppError(404, f'插件 "{plugin_id}" 不存在', reason="plugin_not_found")
    return package_bytes_from_record(record, data_dir)


def _canonicalize_uploaded_packages(records):
    """预校验全部临时上传包，再交由 commit 做可回滚的原子改名。

    只识别当前上传写入器产生的 <plugin_id>.zip；任何其它非规范名直接拒绝，
    不扫描、不复制、不删除所谓旧包。数据库提交失败时恢复原包名与字节。
    """
    plans = []
    for record in records:
        if not isinstance(record, dict):
            raise AppError(500, "插件 registry 记录无效")
        package_path = (record.get("packagePath") or "").strip()
        if not package_path:
            continue
        expected = _expected_sha(record)
        matched = _PACKAGE_NAME_RE.fullmatch(package_path)
        if matched is not None:
            if matched.group(1) != expected:
                raise AppError(400, "插件包路径与哈希标识不一致", reason="plugin_file_path_invalid")
            continue
        plugin_id = (record.get("id") or "").strip()
        if (not plugin_id or plugin_id in (".", "..") or "/" in plugin_id or "\\" in plugin_id
                or package_path != plugin_id + ".zip"):
            raise AppError(400, "插件包路径不是规范内容寻址名", reason="plugin_file_path_invalid")
        package_home = (record.get("packageDir") or "").strip()
        if not package_home:
            raise AppError(400, "插件包缺少安装目录", reason="plugin_file_path_invalid")
        try:
            install_root = Path(package_home).resolve()
            if install_root.parent.name != "plugins":
                raise ValueError("invalid install root")
            root = package_dir(install_root.parent.parent).resolve()
            source = root / package_path
            target = root / (expected + ".opendesign-plugin")
            source.resolve().relative_to(root)
            target.resolve().relative_to(root)
        except (ValueError, OSError) as err:
            raise AppError(400, "插件包路径越界", reason="plugin_file_path_invalid") from err
        _read_verified_package(source, expected)
        target_existed = os.path.lexists(target)
        if target_existed:
            _read_verified_package(target, expected)
        plans.append((record, source, target, target_existed))
    return plans