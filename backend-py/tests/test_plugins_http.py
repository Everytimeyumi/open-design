"""Batch D 插件管理/市场/eagle 桥接 HTTP 功能验证（Python 权威，mock 上游 + 假 Eagle 服务）。

功能正确性 + mock 上游 + 安全负例（jailed-read 防穿越/zip-slip/门禁）。
eagle 固定 loopback:41595；npm 抓取注入 fake fetcher（真实 npm 子进程安装环境受限，另行标记）。
"""
import hashlib
import io
import json
import sqlite3
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from fastapi.testclient import TestClient

from opendesign_backend.api.app import create_app
from opendesign_backend.config import Config
from opendesign_backend.domains.plugins import fetch as plugins_fetch, market as plugins_market, registry as plugins_registry


def _make_plugin_zip(plugin_id="test-plugin", version="1.0.0", extra=None):
    manifest = {"metadata": {"id": plugin_id, "version": version, "name": plugin_id, "author": "mock"},
                "contributes": {"providers": []}}
    files = {"manifest.json": json.dumps(manifest).encode(), "assets/logo.png": b"\x89PNG\r\n"}
    if extra:
        files.update(extra)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as writer:
        for path in sorted(files):
            writer.writestr(path, files[path])
    return buf.getvalue()


class _EagleHandler(BaseHTTPRequestHandler):
    library_path = ""

    def log_message(self, *args):
        pass

    def _send(self, payload, status=200):
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/api/library/info":
            return self._send({"status": "success", "data": {
                "applicationVersion": "4.0", "library": {"name": "测试库", "path": _EagleHandler.library_path},
                "folders": [{"id": "f1", "name": "文件夹", "children": []}]}})
        if path == "/api/item/list":
            return self._send({"status": "success", "data": [
                {"id": "item1", "name": "图片", "size": 100, "ext": "PNG", "tags": [], "folders": ["f1"],
                 "width": 10, "height": 10, "modificationTime": 1}]})
        if path == "/api/item/thumbnail":
            import os
            from urllib.parse import quote
            thumb = os.path.join(_EagleHandler.library_path, "images", "item1.info", "图片_thumbnail.png")
            return self._send({"status": "success", "data": quote(thumb)})
        return self._send({"status": "error"}, 404)

    def do_POST(self):
        path = self.path.split("?")[0]
        length = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(length)) if length else {}
        if path == "/api/item/addFromURL":
            return self._send({"status": "success", "data": {"id": "new-item", "name": body.get("name", "")}})
        if path == "/api/folder/create":
            return self._send({"status": "success", "data": {"id": "f2", "name": body.get("folderName", "")}})
        return self._send({"status": "error"}, 404)


@pytest.fixture()
def eagle_library(tmp_path):
    lib = tmp_path / "eagle-library"
    item_dir = lib / "images" / "item1.info"
    item_dir.mkdir(parents=True)
    (item_dir / "图片.png").write_bytes(b"\x89PNG-original")
    (item_dir / "图片_thumbnail.png").write_bytes(b"\x89PNG-thumb")
    (item_dir / "metadata.json").write_text("{}")
    _EagleHandler.library_path = str(lib)

    class _ReuseServer(HTTPServer):
        allow_reuse_address = True

    server = _ReuseServer(("127.0.0.1", 41595), _EagleHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield str(lib)
    server.shutdown()
    server.server_close()


class _LazyApp:
    def __init__(self, data_dir):
        self.data_dir = data_dir
        self._app = None

    async def __call__(self, scope, receive, send):
        if self._app is None:
            self._app = create_app(Config().with_defaults(), self.data_dir)
        await self._app(scope, receive, send)


@pytest.fixture()
def client(tmp_path):
    with TestClient(_LazyApp(str(tmp_path)), base_url="http://127.0.0.1",
                    client=("127.0.0.1", 12345)) as c:
        yield c, str(tmp_path)


def _seed_eagle_plugin(data_dir):
    from pathlib import Path
    from opendesign_backend.runtime import schema
    from opendesign_backend.api.app import DDL_PATH
    conn = schema.open_workspace_db(Path(data_dir) / "open_ai_canvas.db", DDL_PATH)
    try:
        record = {"id": "eagle-asset-connector", "manifest": {"metadata": {"id": "eagle-asset-connector", "version": "1.0.0", "name": "Eagle"}},
                  "source": "package", "status": "enabled", "packageDir": str(data_dir), "skillDirs": []}
        plugins_registry.commit_plugin_registry(conn, [record], platform={"pluginId": "eagle-asset-connector", "available": True})
    finally:
        conn.close()


# ---- 管理 ----

def test_plugins_list_merges_bundled(client):
    c, _ = client
    res = c.get("/api/plugins")
    assert res.status_code == 200, res.text
    data = res.json()["data"]
    ids = [p["metadata"]["id"] for p in data["plugins"]]
    assert "opendesign-plugin-market" in ids
    assert "states" in data


def test_upload_install_enable_disable_uninstall(client):
    c, data_dir = client
    data = _make_plugin_zip("my-plugin")
    res = c.post("/api/plugins", content=data, headers={"Content-Type": "application/zip"})
    assert res.status_code == 200, res.text
    plugin = res.json()["data"]["plugin"]
    assert plugin["metadata"]["id"] == "my-plugin"
    assert plugin["management"]["origin"] == "uploaded"
    canonical_name = f"{hashlib.sha256(data).hexdigest()}.opendesign-plugin"
    assert (plugins_registry.package_dir(data_dir) / canonical_name).is_file()
    assert not (plugins_registry.package_dir(data_dir) / "my-plugin.zip").exists()
    # disable (admin) → platform unavailable
    res = c.post("/api/plugins/my-plugin/disable")
    assert res.status_code == 200, res.text
    assert res.json()["data"]["state"]["platformAvailable"] is False
    # enable
    res = c.post("/api/plugins/my-plugin/enable")
    assert res.json()["data"]["state"]["platformAvailable"] is True
    # package download SHA256
    res = c.get("/api/plugins/my-plugin/package")
    assert res.status_code == 200
    assert res.headers["content-type"] == "application/zip"
    assert res.content == data
    # uninstall
    res = c.delete("/api/plugins/my-plugin")
    assert res.status_code == 200
    assert res.json()["data"]["deleted"] is True
    # 卸载后插件不再可见 → 403（可见性门）
    res = c.get("/api/plugins/my-plugin/package")
    assert res.status_code == 403


def test_upload_zip_slip_rejected(client):
    c, _ = client
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as writer:
        writer.writestr("manifest.json", json.dumps({"metadata": {"id": "evil", "version": "1.0.0"}}))
        writer.writestr("../escape.txt", b"bad")
    res = c.post("/api/plugins", content=buf.getvalue(), headers={"Content-Type": "application/zip"})
    assert res.status_code == 400


def test_activation_user_level(client):
    c, _ = client
    # portrait-clearance is an official application with user activation scope
    res = c.put("/api/plugins/portrait-clearance/activation", json={"enabled": True})
    assert res.status_code == 200, res.text
    state = res.json()["data"]["state"]
    assert state["userEnabled"] is True
    res = c.put("/api/plugins/portrait-clearance/activation", json={"enabled": False})
    assert res.json()["data"]["state"]["userEnabled"] is False


def test_system_plugin_activation_forbidden(client):
    c, _ = client
    c.post("/api/plugins", content=_make_plugin_zip("sys-plugin"), headers={"Content-Type": "application/zip"})
    res = c.put("/api/plugins/sys-plugin/activation", json={"enabled": True})
    assert res.status_code == 403


def test_load_error(client):
    c, _ = client
    c.post("/api/plugins", content=_make_plugin_zip("err-plugin"), headers={"Content-Type": "application/zip"})
    res = c.post("/api/plugins/err-plugin/load-error", json={"error": "加载失败", "stage": "init"})
    assert res.status_code == 200, res.text
    assert res.json()["data"]["plugin"]["error"] == "加载失败"


def test_files_jailed_read(client):
    c, _ = client
    c.post("/api/plugins", content=_make_plugin_zip("file-plugin"), headers={"Content-Type": "application/zip"})
    res = c.get("/api/plugins/file-plugin/files/assets/logo.png")
    assert res.status_code == 200
    assert res.headers["x-content-type-options"] == "nosniff"
    assert res.headers["cache-control"] == "no-store"
    # node_modules blocked
    res = c.get("/api/plugins/file-plugin/files/node_modules/x.js")
    assert res.status_code == 400
    # unsupported type blocked
    res = c.get("/api/plugins/file-plugin/files/assets/evil.exe")
    assert res.status_code == 400


def test_package_checksum_mismatch(client):
    c, data_dir = client
    data = _make_plugin_zip("sum-plugin")
    c.post("/api/plugins", content=data, headers={"Content-Type": "application/zip"})
    blob = plugins_registry.package_dir(data_dir) / f"{hashlib.sha256(data).hexdigest()}.opendesign-plugin"
    blob.write_bytes(b"tampered")
    res = c.get("/api/plugins/sum-plugin/package")
    assert res.status_code == 409
    assert res.json()["reason"] == "plugin_package_checksum_mismatch"


def test_missing_package_disables_runtime_and_download(client):
    c, data_dir = client
    data = _make_plugin_zip("missing-package")
    c.post("/api/plugins", content=data, headers={"Content-Type": "application/zip"})
    package = plugins_registry.package_dir(data_dir) / f"{hashlib.sha256(data).hexdigest()}.opendesign-plugin"
    package.unlink()

    res = c.get("/api/plugins/missing-package/package")
    assert res.status_code == 404
    assert res.json()["reason"] == "plugin_package_not_found"
    res = c.get("/api/plugins")
    plugin = next(p for p in res.json()["data"]["plugins"] if p["metadata"]["id"] == "missing-package")
    assert plugin["status"] == "error"
    assert plugin["errorStage"] == "package"
    assert res.json()["data"]["states"]["missing-package"]["effectiveEnabled"] is False
    res = c.post("/api/plugins/missing-package/enable")
    assert res.status_code == 409
    assert res.json()["reason"] == "plugin_package_unavailable"


def test_missing_package_reference_disables_uploaded_plugin(client):
    c, data_dir = client
    c.post("/api/plugins", content=_make_plugin_zip("no-reference"),
           headers={"Content-Type": "application/zip"})
    from pathlib import Path
    conn = sqlite3.connect(Path(data_dir) / "open_ai_canvas.db")
    try:
        records = plugins_registry.load_registry(conn)[0]
        records[0].pop("packagePath", None)
        records[0].pop("packageSha256", None)
        conn.execute("UPDATE system_settings SET value_json=? WHERE key=?",
                     (json.dumps(records), plugins_registry.REGISTRY_SETTING_KEY))
        conn.commit()
    finally:
        conn.close()

    res = c.get("/api/plugins/no-reference/package")
    assert res.status_code == 404
    assert res.json()["reason"] == "plugin_package_not_found"
    res = c.get("/api/plugins")
    plugin = next(p for p in res.json()["data"]["plugins"] if p["metadata"]["id"] == "no-reference")
    assert plugin["status"] == "error"
    assert plugin["errorStage"] == "package"


def test_corrupt_canonical_package_fails_closed(client):
    c, data_dir = client
    c.post("/api/plugins", content=_make_plugin_zip("corrupt-package"),
           headers={"Content-Type": "application/zip"})
    package_dir = plugins_registry.package_dir(data_dir)
    package = next(package_dir.glob("*.opendesign-plugin"))
    damaged = b"matching-hash-but-corrupt"
    package.unlink()
    package_dir.joinpath(f"{hashlib.sha256(damaged).hexdigest()}.opendesign-plugin").write_bytes(damaged)

    from pathlib import Path
    from opendesign_backend.api.app import DDL_PATH
    from opendesign_backend.runtime import schema
    conn = schema.open_workspace_db(Path(data_dir) / "open_ai_canvas.db", DDL_PATH)
    try:
        records = plugins_registry.load_registry(conn)[0]
        record = next(r for r in records if r.get("id") == "corrupt-package")
        record["packagePath"] = f"{hashlib.sha256(damaged).hexdigest()}.opendesign-plugin"
        record["packageSha256"] = hashlib.sha256(damaged).hexdigest()
        plugins_registry.commit_plugin_registry(conn, records)
    finally:
        conn.close()

    res = c.get("/api/plugins/corrupt-package/package")
    assert res.status_code == 409
    assert res.json()["reason"] == "plugin_package_corrupt"
    res = c.get("/api/plugins/corrupt-package/files/assets/logo.png")
    assert res.status_code == 403


def test_stray_temporary_package_is_not_used_as_compatibility_source(client):
    c, data_dir = client
    data = _make_plugin_zip("stray-package")
    c.post("/api/plugins", content=data, headers={"Content-Type": "application/zip"})
    (plugins_registry.package_dir(data_dir) / "stray-package.zip").write_bytes(b"unrelated")
    res = c.get("/api/plugins/stray-package/package")
    assert res.status_code == 200
    assert res.content == data


def test_uninstall_rejects_persisted_package_traversal_without_deleting(client):
    c, data_dir = client
    c.post("/api/plugins", content=_make_plugin_zip("escape-plugin"),
           headers={"Content-Type": "application/zip"})
    from pathlib import Path
    conn = sqlite3.connect(Path(data_dir) / "open_ai_canvas.db")
    try:
        records = plugins_registry.load_registry(conn)[0]
        records[0]["packagePath"] = "../victim.bin"
        conn.execute("UPDATE system_settings SET value_json=? WHERE key=?",
                     (json.dumps(records), plugins_registry.REGISTRY_SETTING_KEY))
        conn.commit()
    finally:
        conn.close()
    victim = Path(data_dir) / "victim.bin"
    victim.write_bytes(b"keep")

    res = c.delete("/api/plugins/escape-plugin")
    assert res.status_code == 400
    assert res.json()["reason"] == "plugin_file_path_invalid"
    assert victim.read_bytes() == b"keep"


# ---- 市场（注入 fake npm fetcher）----

def test_market_search(client, monkeypatch):
    c, _ = client
    payload = {"objects": [{"package": {"name": "opendesign-plugin-demo", "version": "1.0.0",
                                        "description": "演示", "keywords": ["opendesign-plugin"],
                                        "publisher": {"username": "mock"}, "links": {}}}]}
    monkeypatch.setattr(plugins_market, "_default_fetcher", lambda url, accept: (200, json.dumps(payload).encode()))
    res = c.get("/api/plugins/market/search?q=demo")
    assert res.status_code == 200, res.text
    items = res.json()["data"]["items"]
    assert any(i["packageName"] == "opendesign-plugin-demo" for i in items)


def test_market_curated(client, monkeypatch):
    c, _ = client
    curated = {"plugins": [{"id": "opendesign-plugin-demo", "packageName": "opendesign-plugin-demo",
                            "name": "演示", "version": "1.0.0", "description": "d",
                            "tarball": "https://example.com/x.tgz", "sha256": "a" * 64}]}
    monkeypatch.setattr(plugins_market, "_default_fetcher", lambda url, accept: (200, json.dumps(curated).encode()))
    res = c.get("/api/plugins/market/curated")
    assert res.status_code == 200
    assert res.json()["data"]["items"][0]["official"] is True


def test_market_updates(client, monkeypatch):
    c, data_dir = client
    from pathlib import Path
    from opendesign_backend.runtime import schema
    from opendesign_backend.api.app import DDL_PATH
    conn = schema.open_workspace_db(Path(data_dir) / "open_ai_canvas.db", DDL_PATH)
    try:
        record = {"id": "demo", "manifest": {"metadata": {"id": "demo", "version": "1.0.0"}},
                  "source": "package", "packageSpec": "opendesign-plugin-demo", "status": "enabled"}
        plugins_registry.commit_plugin_registry(conn, [record])
    finally:
        conn.close()
    summary = {"name": "opendesign-plugin-demo", "version": "2.0.0", "description": "d"}
    monkeypatch.setattr(plugins_market, "_default_fetcher", lambda url, accept: (200, json.dumps(summary).encode()))
    res = c.get("/api/plugins/updates")
    assert res.status_code == 200, res.text
    data = res.json()["data"]
    assert any(u["id"] == "demo" and u["latest"] == "2.0.0" for u in data["updates"])


# ---- 抓取安装（注入 fake fetcher，真实 npm 子进程环境受限）----

def test_install_package_with_fake_fetcher(client, monkeypatch, tmp_path):
    c, data_dir = client
    counter = {"n": 0}

    def fake_fetcher():
        def fetch(spec, registry, prefix_dir):
            counter["n"] += 1
            staged = tmp_path / f"staged-pkg-{counter['n']}"
            staged.mkdir()
            (staged / "manifest.json").write_text(json.dumps({"metadata": {"id": "fetch-plugin", "version": "1.0.0", "name": "Fetch"}}))
            (staged / "package.json").write_text("{}")
            return str(staged)
        return fetch
    monkeypatch.setattr(plugins_fetch, "npm_package_fetcher", fake_fetcher)
    res = c.post("/api/plugins/install", json={"source": "opendesign-plugin-fetch", "registry": ""})
    assert res.status_code == 200, res.text
    plugin = res.json()["data"]["plugin"]
    assert plugin["metadata"]["id"] == "fetch-plugin"
    assert plugin["source"] == "package"
    # update (source=package, packageSpec set)
    res = c.post("/api/plugins/fetch-plugin/update", json={"registry": ""})
    assert res.status_code == 200, res.text


def test_install_package_unsupported_registry(client):
    c, _ = client
    res = c.post("/api/plugins/install", json={"source": "opendesign-plugin-x", "registry": "https://evil.example.com"})
    assert res.status_code == 400
    assert res.json()["reason"] == "plugin_registry_unsupported"


# ---- eagle 桥接 ----

def test_eagle_library_items(client, eagle_library):
    c, data_dir = client
    _seed_eagle_plugin(data_dir)
    res = c.get("/api/plugins/eagle/library")
    assert res.status_code == 200, res.text
    lib = res.json()["data"]["library"]
    assert lib["libraryName"] == "测试库"
    assert lib["libraryPath"] == ""  # cleared
    res = c.get("/api/plugins/eagle/items?limit=10")
    assert res.status_code == 200
    assert res.json()["data"]["items"][0]["id"] == "item1"
    assert res.json()["data"]["items"][0]["extension"] == "png"


def test_eagle_file_thumbnail_binary(client, eagle_library):
    c, data_dir = client
    _seed_eagle_plugin(data_dir)
    res = c.get("/api/plugins/eagle/items/item1/file")
    assert res.status_code == 200, res.text
    assert res.content == b"\x89PNG-original"
    assert res.headers["cache-control"] == "private, no-store"
    assert res.headers["x-content-type-options"] == "nosniff"
    assert "attachment" in res.headers["content-disposition"]
    res = c.get("/api/plugins/eagle/items/item1/thumbnail")
    assert res.status_code == 200
    assert res.content == b"\x89PNG-thumb"
    assert res.headers["cache-control"] == "private, max-age=60"


def test_eagle_alias_prefixes(client, eagle_library):
    c, data_dir = client
    _seed_eagle_plugin(data_dir)
    for prefix in ("eagle-asset-connector", "opendesign-plugin-eagle-asset-connector"):
        res = c.get(f"/api/plugins/{prefix}/library")
        assert res.status_code == 200, res.text


def test_eagle_add_item_media_gate(client, eagle_library):
    c, data_dir = client
    _seed_eagle_plugin(data_dir)
    res = c.post("/api/plugins/eagle/items", json={"url": "data:image/png;base64,AAAA", "name": "新图"})
    assert res.status_code == 200, res.text
    assert res.json()["data"]["item"]["id"] == "new-item"
    # non-media data URL rejected
    res = c.post("/api/plugins/eagle/items", json={"url": "data:text/plain;base64,AAAA", "name": "x"})
    assert res.status_code == 400
    # missing name rejected
    res = c.post("/api/plugins/eagle/items", json={"url": "data:image/png;base64,AAAA"})
    assert res.status_code == 400


def test_eagle_folders(client, eagle_library):
    c, data_dir = client
    _seed_eagle_plugin(data_dir)
    res = c.post("/api/plugins/eagle/folders", json={"name": "新文件夹", "parentId": "f1"})
    assert res.status_code == 200
    assert res.json()["data"]["created"] is True


def test_eagle_non_loopback_rejected(client, eagle_library):
    c, data_dir = client
    _seed_eagle_plugin(data_dir)
    res = c.get("/api/plugins/eagle/library?baseUrl=http://192.168.1.5:41595")
    assert res.status_code == 400
    res = c.get("/api/plugins/eagle/library?baseUrl=http://127.0.0.1:9999")
    assert res.status_code == 400


def test_eagle_invalid_item_id(client, eagle_library):
    c, data_dir = client
    _seed_eagle_plugin(data_dir)
    res = c.get("/api/plugins/eagle/items/..%2F..%2Fetc/file")
    assert res.status_code in (400, 404)


def test_eagle_gate_requires_enabled_plugin(client, eagle_library):
    c, _ = client
    # no eagle plugin seeded → gate fails (plugin not found / not enabled)
    res = c.get("/api/plugins/eagle/library")
    assert res.status_code in (403, 404)