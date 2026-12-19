"""B8 资源存储比对（storage-v2 写入：bytes→落盘+resources 行/sha256 内容寻址/data URL）。"""
import base64
import pathlib
import sqlite3

import pytest

from opendesign_backend.domains import resource_store, workspace

SCHEMA = pathlib.Path(__file__).resolve().parents[2] / "src/opendesign_backend/runtime/schema_v29.sql"


@pytest.fixture()
def conn():
    c = sqlite3.connect(":memory:")
    c.executescript(SCHEMA.read_text())
    workspace.ensure_local_workspace(c)
    c.commit()
    yield c
    c.close()


def _uid(conn):
    return conn.execute("SELECT id FROM workspaces ORDER BY created_at ASC LIMIT 1").fetchone()[0]


def test_store_resource_writes_blob_and_row(conn, tmp_path):
    uid = _uid(conn)
    data = b"\x89PNG\r\n\x1a\n" + b"image-bytes"
    result = resource_store.store_resource(conn, str(tmp_path), uid, data, "image/png")
    assert result["mimeType"] == "image/png" and result["size"] == len(data)
    assert result["objectKey"].startswith("objects/")
    blob = tmp_path / "resources" / result["objectKey"]
    assert blob.read_bytes() == data
    row = conn.execute("SELECT status, provider, mime_type, size, e_tag FROM resources WHERE id = ?",
                       (result["resourceId"],)).fetchone()
    assert row[0] == "ready" and row[1] == "local" and row[2] == "image/png" and row[3] == len(data)
    assert row[4] == result["sha256"]


def test_store_resource_content_addressed_dedup(conn, tmp_path):
    uid = _uid(conn)
    data = b"same-bytes"
    r1 = resource_store.store_resource(conn, str(tmp_path), uid, data, "image/png")
    r2 = resource_store.store_resource(conn, str(tmp_path), uid, data, "image/png")
    assert r1["objectKey"] == r2["objectKey"] and r1["sha256"] == r2["sha256"]
    assert r1["resourceId"] != r2["resourceId"]  # 不同资源行，共享 blob


def test_store_data_url(conn, tmp_path):
    uid = _uid(conn)
    data = b"hello"
    data_url = "data:image/png;base64," + base64.b64encode(data).decode()
    result = resource_store.store_data_url(conn, str(tmp_path), uid, data_url)
    assert result["mimeType"] == "image/png" and result["size"] == 5
    blob = tmp_path / "resources" / result["objectKey"]
    assert blob.read_bytes() == data


def test_store_data_url_invalid(conn, tmp_path):
    with pytest.raises(ValueError):
        resource_store.store_data_url(conn, str(tmp_path), _uid(conn), "https://x/y.png")