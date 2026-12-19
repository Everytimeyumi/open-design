"""桌面业务桥（35 个桥方法，经 Electron sidecar.bridge 转发）。

POST /__desktop/bridge {method,args}→{ok,result,error}。鉴权由 AuthMatrixMiddleware protected()
（桌面 launch token + nonce）承担。方法分类：
- 纯本地 headless：参考素材对象存储配置/测试/上传、更新器状态（dev 无 feed→disabled）。
- 读字节供壳保存：ReadOwnedMediaBytes/ReadOwnedArchiveBytes（壳持 OS 保存对话框，main.ts 拦截 SaveOwned*）。
- 桌面生命周期：depth 组件下载、Eagle、InstallUpdate、ExportStartupDiagnostics 均由对应域实现。
错误文案为用户可见中文，前端原样展示。
"""
import base64
import io
import json
import os
import zipfile

from ..kernel.errors import AppError
from . import desktop_update, depth_components, eagle_bridge, reference_storage, resources, startup_diagnostics


class BridgeError(Exception):
    pass


def _owner(conn):
    return resources.require_user(conn)


def _read_owned_resource_bytes(conn, data_dir, resource_id):
    rid = (resource_id or "").strip()
    if not rid or any(c in rid for c in ("/", "\\", "..")):
        raise BridgeError("素材标识无效")
    user_id = _owner(conn)
    row = resources._resource_for_user(conn, user_id, rid)
    if row is None:
        raise BridgeError("素材不存在或不属于当前工作区")
    resource = resources._resource_json(row)
    if resource["provider"] != "local" or resource["status"] != "ready":
        raise BridgeError("素材尚未保存完成，无法导出")
    path = resources._blob_path(data_dir, resource["objectKey"])
    try:
        with open(path, "rb") as handle:
            return handle.read()
    except OSError:
        raise BridgeError("本地媒体文件不存在或已丢失")


# ---- 参考素材对象存储 ----

def _reference_settings(conn, data_dir):
    return reference_storage.public(reference_storage.load(data_dir))


def _reference_save(conn, data_dir, raw):
    config = reference_storage.bind_config(raw)
    reference_storage.save(data_dir, config)
    return reference_storage.public(reference_storage.load(data_dir))


def _reference_test(conn, data_dir):
    config = reference_storage.load(data_dir)
    temp_dir = os.path.join(data_dir, "cache", "tmp")
    os.makedirs(temp_dir, exist_ok=True)
    reference_storage.check(config, temp_dir)
    return None


def _reference_upload(conn, data_dir, ids):
    if not isinstance(ids, list) or not (1 <= len(ids) <= 20):
        raise BridgeError("一次最多上传 20 个参考素材")
    config = reference_storage.load(data_dir)
    if not config["enabled"]:
        raise BridgeError("尚未启用参考素材对象存储")
    temp_dir = os.path.join(data_dir, "cache", "tmp")
    os.makedirs(temp_dir, exist_ok=True)
    result = {}
    for rid in ids:
        data = _read_owned_resource_bytes(conn, data_dir, rid)
        staging = os.path.join(temp_dir, f"reference-upload-{os.urandom(6).hex()}")
        try:
            with open(staging, "wb") as handle:
                handle.write(data)
            result[rid] = reference_storage.upload(config, staging)
        finally:
            try:
                os.unlink(staging)
            except OSError:
                pass
    return result


def _reference_upload_status(conn, data_dir):
    # 桥为同步请求/响应，上传在 UploadReferenceMedia 内完成；空闲态零值进度。
    return {"label": "", "phase": "", "loadedBytes": 0, "totalBytes": 0,
            "bytesPerSecond": 0, "startedAt": 0, "updatedAt": 0}


# ---- 更新器 ----

def _update_engine(data_dir):
    return desktop_update.engine_for(data_dir)


def _update_status(conn, data_dir):
    return _update_engine(data_dir).status()


def _update_check(conn, data_dir):
    return _update_engine(data_dir).check()


def _update_download(conn, data_dir):
    return _update_engine(data_dir).download()


def _update_cancel(conn, data_dir):
    return _update_engine(data_dir).cancel()


def _update_install(conn, data_dir):
    return _update_engine(data_dir).install()


def _update_confirm_startup(conn, data_dir):
    return _update_engine(data_dir).confirm_startup()


# ---- 读字节供壳保存（main.ts 拦截 SaveOwned*，持 OS 保存对话框） ----

def _read_owned_media_bytes(conn, data_dir, resource_id):
    return base64.b64encode(_read_owned_resource_bytes(conn, data_dir, resource_id)).decode("ascii")


def _read_owned_archive_bytes(conn, data_dir, entries):
    if not isinstance(entries, list) or not (1 <= len(entries) <= 50000):
        raise BridgeError("打包条目数无效")
    buffer = io.BytesIO()
    total_inline = 0
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_STORED) as archive:
        for entry in entries:
            if not isinstance(entry, dict):
                raise BridgeError("打包条目格式无效")
            name = entry.get("name") or ""
            if not name or ".." in name or "\\" in name or ":" in name or name.startswith("/"):
                raise BridgeError("打包文件名无效")
            has_resource = bool(entry.get("resourceId"))
            has_data = entry.get("data") is not None
            if has_resource == has_data:
                raise BridgeError("打包条目须且仅提供素材标识或内嵌数据之一")
            if has_resource:
                data = _read_owned_resource_bytes(conn, data_dir, entry["resourceId"])
            else:
                try:
                    data = base64.b64decode(entry["data"])
                except Exception:
                    raise BridgeError("打包内嵌数据无效")
                total_inline += len(data)
                if total_inline > 32 * 1024 * 1024:
                    raise BridgeError("打包内嵌数据超过 32MB 上限")
            archive.writestr(name, data)
    return base64.b64encode(buffer.getvalue()).decode("ascii")


# ---- 深度组件 / Eagle / 启动诊断 ----

_DEPTH_ENGINES = {}


def _depth_engine(data_dir):
    key = os.path.realpath(data_dir)
    engine = _DEPTH_ENGINES.get(key)
    if engine is None:
        engine = depth_components.ComponentManager(key)
        _DEPTH_ENGINES[key] = engine
    return engine


def _depth_status(conn, data_dir, refresh=False):
    return _depth_engine(data_dir).status(refresh)


def _depth_download(conn, data_dir):
    return _depth_engine(data_dir).start_download()


def _depth_pause(conn, data_dir):
    return _depth_engine(data_dir).pause_download()


def _read_eagle_media_bytes(conn, data_dir, base_url, item_id):
    data = eagle_bridge.EagleClient().media_bytes(base_url, item_id)
    return base64.b64encode(data).decode("ascii")


def _boot_events(data_dir, client_payload):
    events = []
    logs = os.path.join(data_dir, "logs")
    for name in ("boot.jsonl.1", "boot.jsonl"):
        try:
            with open(os.path.join(logs, name), encoding="utf-8") as handle:
                for line in handle:
                    if len(line) > 64 * 1024:
                        continue
                    try:
                        value = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(value, dict):
                        events.append(value)
        except OSError:
            continue
    if isinstance(client_payload, dict):
        events.extend(client_payload.get("bootEvents") or [])
    return events


def _export_startup_diagnostics(conn, data_dir, client_payload):
    payload = client_payload
    if isinstance(payload, str):
        try:
            payload = json.loads(payload) if payload.strip() else {}
        except ValueError as error:
            raise BridgeError("启动诊断客户端数据无效") from error
    if payload is None:
        payload = {}
    if not isinstance(payload, dict):
        raise BridgeError("启动诊断客户端数据无效")
    runtime = payload.get("runtime") or {}
    data = startup_diagnostics.build_startup_bundle(payload, runtime, _boot_events(data_dir, payload))
    return base64.b64encode(data).decode("ascii")


_HANDLERS = {
    "ReferenceStorageSettings": lambda c, d, a: _reference_settings(c, d),
    "SaveReferenceStorage": lambda c, d, a: _reference_save(c, d, a[0] if a else None),
    "TestReferenceStorage": lambda c, d, a: _reference_test(c, d),
    "UploadReferenceMedia": lambda c, d, a: _reference_upload(c, d, a[0] if a else []),
    "ReferenceUploadStatus": lambda c, d, a: _reference_upload_status(c, d),
    "UpdateStatus": lambda c, d, a: _update_status(c, d),
    "CheckForUpdate": lambda c, d, a: _update_check(c, d),
    "DownloadUpdate": lambda c, d, a: _update_download(c, d),
    "CancelUpdate": lambda c, d, a: _update_cancel(c, d),
    "InstallUpdate": lambda c, d, a: _update_install(c, d),
    "ConfirmUpdateStartup": lambda c, d, a: _update_confirm_startup(c, d),
    "ReadOwnedMediaBytes": lambda c, d, a: _read_owned_media_bytes(c, d, a[0] if a else ""),
    "ReadOwnedArchiveBytes": lambda c, d, a: _read_owned_archive_bytes(c, d, a[0] if a else []),
    "ReadEagleMediaBytes": lambda c, d, a: _read_eagle_media_bytes(c, d, a[0] if a else "", a[1] if len(a) > 1 else ""),
    "DepthComponentStatus": lambda c, d, a: _depth_status(c, d, a[0] if a else False),
    "DownloadDepthComponents": lambda c, d, a: _depth_download(c, d),
    "PauseDepthComponentDownload": lambda c, d, a: _depth_pause(c, d),
    "ExportStartupDiagnostics": lambda c, d, a: _export_startup_diagnostics(c, d, a[0] if a else ""),
}


def dispatch(conn, data_dir, method, args):
    handler = _HANDLERS.get(method)
    if handler is None:
        return {"ok": False, "error": f"未知桥方法: {method}"}
    if not isinstance(args, list):
        return {"ok": False, "error": "桥参数无效"}
    try:
        return {"ok": True, "result": handler(conn, data_dir, args)}
    except (BridgeError, desktop_update.UpdateError, depth_components.DepthComponentError,
            reference_storage.ReferenceStorageError, AppError) as error:
        return {"ok": False, "error": str(error)}
    except Exception as error:  # noqa: BLE001 - 桥错误须以信封返回，不能 500 断链
        return {"ok": False, "error": str(error)}