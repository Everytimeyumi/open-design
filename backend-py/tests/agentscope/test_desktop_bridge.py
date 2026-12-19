"""桌面业务桥 dispatch 单测：信封/参考存储配置/读字节/更新器 disabled/未知方法。"""
import base64
import json
import pathlib
import sqlite3

import pytest

from opendesign_backend.domains import desktop_bridge as bridge, workspace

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


def test_unknown_method(conn, tmp_path):
    out = bridge.dispatch(conn, str(tmp_path), "NoSuchMethod", [])
    assert out["ok"] is False and "未知桥方法" in out["error"]


def test_reference_settings_default(conn, tmp_path):
    out = bridge.dispatch(conn, str(tmp_path), "ReferenceStorageSettings", [])
    assert out["ok"] is True and out["result"]["region"] == "auto" and out["result"]["enabled"] is False


def test_reference_save_roundtrip(conn, tmp_path):
    cfg = {"enabled": True, "endpoint": "http://127.0.0.1:9000", "bucket": "my-bucket",
           "region": "auto", "accessKeyId": "AK", "secretAccessKey": "SK", "publicBaseURL": "http://127.0.0.1:9000/my-bucket"}
    out = bridge.dispatch(conn, str(tmp_path), "SaveReferenceStorage", [cfg])
    assert out["ok"] is True and out["result"]["hasSecret"] is True and "secretAccessKey" not in out["result"]
    got = bridge.dispatch(conn, str(tmp_path), "ReferenceStorageSettings", [])
    assert got["result"]["bucket"] == "my-bucket" and got["result"]["enabled"] is True


def test_update_status_disabled(conn, tmp_path):
    out = bridge.dispatch(conn, str(tmp_path), "UpdateStatus", [])
    assert out["ok"] is True and out["result"]["status"] == "disabled"
    check = bridge.dispatch(conn, str(tmp_path), "CheckForUpdate", [])
    assert check["ok"] is False


def test_cancel_update_bridge(conn, tmp_path, monkeypatch):
    class Engine:
        def cancel(self):
            return {"cancelled": True}

    monkeypatch.setattr(bridge, "_update_engine", lambda _directory: Engine())
    out = bridge.dispatch(conn, str(tmp_path), "CancelUpdate", [])
    assert out == {"ok": True, "result": {"cancelled": True}}


def test_reference_upload_status_idle(conn, tmp_path):
    out = bridge.dispatch(conn, str(tmp_path), "ReferenceUploadStatus", [])
    assert out["ok"] is True and out["result"]["totalBytes"] == 0


def test_read_owned_media_bytes(conn, tmp_path):
    uid = _uid(conn)
    ts = "2026-01-02 03:00:00.000000+00:00"
    conn.execute("INSERT INTO resources (id, user_id, kind, status, provider, object_key, mime_type, size, created_at, updated_at) "
                 "VALUES ('res1', ?, 'image', 'ready', 'local', 'img/a.png', 'image/png', 4, ?, ?)", (uid, ts, ts))
    conn.commit()
    blob = tmp_path / "resources" / "img" / "a.png"
    blob.parent.mkdir(parents=True, exist_ok=True)
    blob.write_bytes(b"test")
    out = bridge.dispatch(conn, str(tmp_path), "ReadOwnedMediaBytes", ["res1"])
    assert out["ok"] is True and base64.b64decode(out["result"]) == b"test"
    missing = bridge.dispatch(conn, str(tmp_path), "ReadOwnedMediaBytes", ["ghost"])
    assert missing["ok"] is False


def test_read_owned_archive_bytes(conn, tmp_path):
    entries = [{"name": "a.txt", "data": base64.b64encode(b"hello").decode()}]
    out = bridge.dispatch(conn, str(tmp_path), "ReadOwnedArchiveBytes", [entries])
    assert out["ok"] is True
    import io, zipfile
    with zipfile.ZipFile(io.BytesIO(base64.b64decode(out["result"]))) as z:
        assert z.read("a.txt") == b"hello"
    bad = bridge.dispatch(conn, str(tmp_path), "ReadOwnedArchiveBytes", [[{"name": "../evil", "data": "aGk="}]])
    assert bad["ok"] is False


def test_startup_diagnostics_bridge_returns_redacted_zip(conn, tmp_path):
    payload = '{"description":"token=secret","clientEvents":[]}'
    out = bridge.dispatch(conn, str(tmp_path), "ExportStartupDiagnostics", [payload])
    assert out["ok"] is True, out
    import io, zipfile
    with zipfile.ZipFile(io.BytesIO(base64.b64decode(out["result"]))) as archive:
        raw = archive.read("manifest.json")
    assert b"secret" not in raw


def test_eagle_bridge_returns_original_bytes(conn, tmp_path, monkeypatch):
    class Client:
        def __init__(self):
            pass

        def media_bytes(self, base_url, item_id):
            assert base_url == "http://127.0.0.1:41595"
            assert item_id == "ITEM123"
            return b"eagle-media"

    monkeypatch.setattr(bridge.eagle_bridge, "EagleClient", Client)
    out = bridge.dispatch(conn, str(tmp_path), "ReadEagleMediaBytes", ["http://127.0.0.1:41595", "ITEM123"])
    assert out == {"ok": True, "result": base64.b64encode(b"eagle-media").decode("ascii")}


def test_depth_status_does_not_start_download(conn, tmp_path, monkeypatch):
    calls = []

    class Engine:
        def status(self, refresh=False):
            calls.append(refresh)
            return {"status": "not_installed", "downloadBytes": 100, "requiredBytes": 200}

    monkeypatch.setattr(bridge, "_depth_engine", lambda _directory: Engine())
    out = bridge.dispatch(conn, str(tmp_path), "DepthComponentStatus", [True])
    assert out == {"ok": True, "result": {"status": "not_installed", "downloadBytes": 100, "requiredBytes": 200}}
    assert calls == [True]


def test_install_without_prepared_update_errors(conn, tmp_path):
    out = bridge.dispatch(conn, str(tmp_path), "InstallUpdate", [])
    assert out["ok"] is False and out["error"]