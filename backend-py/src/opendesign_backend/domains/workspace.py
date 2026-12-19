"""workspace/bootstrap 只读投影：本地桌面 profile 的启动载荷。"""
import secrets
from datetime import datetime, timezone

from ..kernel.errors import AppError
from ..kernel.timestamps import ZERO_TIME, format_ts, parse_ts


def ensure_local_workspace(conn):
    """没有任何工作区时，种一个本地 owner 工作区。"""
    row = conn.execute("SELECT id FROM workspaces ORDER BY created_at ASC LIMIT 1").fetchone()
    if row is not None:
        return
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
    conn.execute("INSERT INTO workspaces (id, name, created_at, updated_at) VALUES (?, ?, ?, ?)",
                 (secrets.token_hex(16), "本地工作区", now, now))

# local 模式常量：运行时配额与功能默认开关。
RUNTIME_LIMITS = {"activeTaskLimit": 999, "resourceUploadMB": 999, "recycleBinRetentionDays": 0}
FEATURE_DEFAULTS = {
    "shortDramaEnabled": True,
    "taskCenterEnabled": True,
    "customChannelsEnabled": True,
    "frontendModelsEnabled": False,
    "pluginCenterEnabled": True,
    "systemPluginsVisibleToUsers": True,
    "timelineTranscriptionEnabled": True,
}


def bootstrap(conn):
    row = conn.execute(
        "SELECT id, name, created_at, updated_at FROM workspaces ORDER BY created_at ASC LIMIT 1"
    ).fetchone()
    if row is None:
        raise AppError(401, "本地工作区尚未初始化")
    workspace_id, name, created_at, updated_at = row
    return {
        "contractVersion": 1,
        "profile": "local",
        "capabilities": {"localAssets": True, "providerCalls": True},
        "workspace": {"id": workspace_id, "name": "本地工作区", "owner": "local", "storage": "sqlite"},
        "user": {
            "id": workspace_id,
            "username": "local",
            "displayName": name,
            "role": "admin",
            "status": "active",
            "createdAt": format_ts(parse_ts(created_at)),
            "updatedAt": format_ts(parse_ts(updated_at)),
        },
        "storageMode": "local",
        "logicalModels": [],
        "runtimeLimits": dict(RUNTIME_LIMITS),
        "features": {**FEATURE_DEFAULTS, "configured": False, "updatedAt": ZERO_TIME},
    }