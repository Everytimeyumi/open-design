import io
import json
import sqlite3
import zipfile
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from opendesign_backend.api.app import create_app
from opendesign_backend.config import Config
from opendesign_backend.domains import appearance
from opendesign_backend.domains.diagnostics import export as diagnostics_export


class _LazyApp:
    def __init__(self, data_dir):
        self.data_dir = data_dir
        self.app = None

    async def __call__(self, scope, receive, send):
        if self.app is None:
            self.app = create_app(Config().with_defaults(), self.data_dir)
        await self.app(scope, receive, send)


def _conn():
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE system_settings (key text PRIMARY KEY, value_json text, updated_at text)")
    return conn


def _store(conn, document):
    conn.execute(
        "INSERT OR REPLACE INTO system_settings (key, value_json, updated_at) VALUES (?, ?, ?)",
        ("appearance", json.dumps(document), "2026-01-01 00:00:00.000000+00:00"),
    )
    conn.commit()


def test_default_appearance_and_diagnostics_share_open_design_brand():
    conn = _conn()
    try:
        public = appearance.public(conn, "/missing")
    finally:
        conn.close()

    assert public["brandName"] == "openDesign"
    assert public["brandSlug"] == "opendesign"
    assert public["logoUrl"] == "/opendesign-logo-v1.svg"
    assert public["darkLogoUrl"] == "/opendesign-logo-dark-v1.svg"
    assert public["authVideoUrl"] == ""
    assert public["authVideoPosterUrl"] == ""

    collection = {
        "Window": {"From": datetime(2026, 1, 1, tzinfo=timezone.utc),
                   "To": datetime(2026, 1, 2, tzinfo=timezone.utc)},
        "Collectors": {}, "ClientEvents": [], "BackendEvents": [], "Tasks": [], "TaskLogs": [],
        "APICalls": [], "AssistantTurns": [], "AssistantEvidence": [], "Resources": [],
        "CanvasBindings": [], "BootEvents": [],
    }
    bundle = diagnostics_export.export_bundle(collection, now=lambda: datetime(2026, 1, 2, tzinfo=timezone.utc),
                                              new_id=lambda: "abcdef1234567890")
    assert bundle["fileName"].startswith("opendesign-diagnostics-")
    with zipfile.ZipFile(io.BytesIO(bundle["data"])) as archive:
        assert archive.read("README.txt").decode().startswith("openDesign 用户诊断包")


def test_exact_legacy_builtin_default_is_normalized():
    conn = _conn()
    legacy = appearance._default_setting()
    legacy["brandName"] = "OpenDesign"
    _store(conn, legacy)
    try:
        public = appearance.public(conn, "/missing")
    finally:
        conn.close()

    assert public["brandName"] == "openDesign"
    assert public["brandSlug"] == "opendesign"
    assert public["logoUrl"] == "/opendesign-logo-v1.svg"


def test_custom_appearance_is_not_overwritten_by_brand_normalization():
    conn = _conn()
    custom = appearance._default_setting()
    custom["brandName"] = "OpenDesign"
    custom["authHeroTitle"] = "Custom studio hero"
    custom["seoTitle"] = "Custom studio"
    _store(conn, custom)
    try:
        public = appearance.public(conn, "/missing")
    finally:
        conn.close()

    assert public["brandName"] == "OpenDesign"
    assert public["authHeroTitle"] == "Custom studio hero"
    assert public["seoTitle"] == "Custom studio"


def test_diagnostics_export_synchronizes_current_custom_appearance(tmp_path):
    data_dir = str(tmp_path)
    with TestClient(_LazyApp(data_dir), base_url="http://127.0.0.1",
                    client=("127.0.0.1", 12345)) as client:
        assert client.get("/api/workspace/bootstrap").status_code == 200
        conn = sqlite3.connect(tmp_path / "open_ai_canvas.db")
        try:
            _store(conn, {"brandName": "Studio", "brandSlug": "studio"})
        finally:
            conn.close()
        now = datetime.now(timezone.utc)
        response = client.post("/api/diagnostics/export", json={
            "from": (now - timedelta(days=1)).isoformat(),
            "to": now.isoformat(), "clientEvents": [], "runtime": {},
        })

    assert response.status_code == 200, response.text
    assert response.headers["content-disposition"].startswith('attachment; filename="studio-diagnostics-')
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        assert archive.read("README.txt").decode().startswith("Studio 用户诊断包")
