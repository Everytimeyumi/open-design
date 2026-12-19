"""资源存储核心（storage-v2 写入：生成媒体 bytes→资源）。

store_resource：sha256 内容寻址 object_key（objects/<sha[:2]>/<sha>）→写 bytes 到
data_dir/resources/<object_key>→插入 resources 行（status=ready/mime/size/e_tag）→
resourceId。完整上传预约/多部分/播放转码随 B8 存储层。
"""
import hashlib
import secrets
from pathlib import Path

from .projects import _tx
from .resources import _blob_path
from ..runtime.dbutil import _db_now


def store_resource(conn, data_dir, user_id, data, mime_type, kind="image"):
    if isinstance(data, str):
        data = data.encode("utf-8")
    from .media.hydrate import image_dimensions
    width, height = image_dimensions(data) if kind == "image" else (0, 0)
    sha = hashlib.sha256(data).hexdigest()
    object_key = f"objects/{sha[:2]}/{sha}"
    resource_id = secrets.token_hex(16)
    path = _blob_path(data_dir, object_key)
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        path.write_bytes(data)
    now = _db_now()
    with _tx(conn):
        conn.execute(
            "INSERT INTO resources (id, user_id, kind, status, provider, object_key, mime_type, size, width, height, "
            "e_tag, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (resource_id, user_id, kind, "ready", "local", object_key, mime_type, len(data), width, height,
             sha, now, now))
    return {"resourceId": resource_id, "objectKey": object_key, "mimeType": mime_type,
            "size": len(data), "width": width, "height": height, "sha256": sha}


def store_data_url(conn, data_dir, user_id, data_url, kind="image"):
    """data:<mime>;base64,<...> → 解码 bytes → store_resource。"""
    import base64
    if not data_url.startswith("data:"):
        raise ValueError("not a data url")
    header, _, payload = data_url.partition(",")
    mime = header[5:].split(";")[0] or "application/octet-stream"
    data = base64.b64decode(payload)
    return store_resource(conn, data_dir, user_id, data, mime, kind)