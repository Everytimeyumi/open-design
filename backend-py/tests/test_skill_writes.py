"""Batch C 技能写路径功能验证（Python 权威，mock skillhub 上游，合成 token）。

canonical ZIP 由 Python 编码、ArchiveSHA256 域内自洽，
压缩字节随压缩实现而变、不做跨实现逐字节比对。验证功能正确性 + 自洽哈希 + mock 上游行为 + 扣费/幂等/权限闸门。
"""
import base64
import hashlib
import io
import json
import os
import sqlite3
import threading
import zipfile
from email.parser import BytesParser
from email.policy import default as email_policy
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from opendesign_backend.api.app import create_app
from opendesign_backend.config import Config
from opendesign_backend.domains.skill import archive as skill_archive
from opendesign_backend.domains import skillmarket, skills


def _make_zip(files):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as writer:
        for path in sorted(files):
            info = zipfile.ZipInfo(path, date_time=(1980, 1, 1, 0, 0, 0))
            info.external_attr = 0o600 << 16
            writer.writestr(info, files[path])
    return buf.getvalue()


def _content_hash(files):
    hasher = hashlib.sha256()
    for path in sorted(files):
        hasher.update(path.encode())
        hasher.update(b"\0")
        hasher.update(files[path])
        hasher.update(b"\0")
    return hasher.hexdigest()


_REMOTE_FILES = {"SKILL.md": "---\nname: remote-skill\ndescription: 远程技能\nversion: 2.0.0\n---\n\n# 远程技能\n\n正文。\n".encode()}
_REMOTE_ZIP = _make_zip(_REMOTE_FILES)


class _HubHandler(BaseHTTPRequestHandler):
    state = {}

    def log_message(self, *args):
        pass

    def _send(self, payload, status=200, raw=None, content_type="application/json"):
        body = raw if raw is not None else json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _hub(self, data, status=200):
        self._send({"success": True, "data": data}, status)

    def _err(self, reason, message, status=400):
        self._send({"success": False, "reason": reason, "message": message}, status)

    def _body(self):
        length = int(self.headers.get("Content-Length", 0))
        return self.rfile.read(length) if length else b""

    def _json(self):
        body = self._body()
        return json.loads(body) if body else {}

    def do_GET(self):
        path = self.path.split("?")[0]
        st = _HubHandler.state
        if path == "/skillhub/v1/submissions":
            return self._hub({"items": [self._draft_view(s) for s in st["subs"].values()]})
        if path.startswith("/skillhub/v1/submissions/"):
            parts = path[len("/skillhub/v1/submissions/"):].split("/")
            sid = parts[0]
            sub = st["subs"].get(sid)
            if sub is None:
                return self._err("not_found", "草稿不存在", 404)
            if len(parts) == 1:
                return self._hub(self._draft_view(sub))
            if parts[1] == "preview":
                digest = hashlib.sha256(f"{sid}:{sub['revision']}:{sub['contentHash']}".encode()).hexdigest()
                return self._hub({"author": "mock", "submissionId": sid, "revision": sub["revision"],
                                  "previewDigest": digest, "files": sub["files"], "metadata": sub["metadata"], "warnings": []})
            if parts[1] == "archive":
                return self._send(None, raw=sub["zip"], content_type="application/zip")
        if path.startswith("/skillhub/v1/skills/") and path.endswith("/file"):
            return self._send(None, raw=b"# remote\n\nfile body for reading.\n", content_type="application/octet-stream")
        if path == "/skillhub/v1/remote.zip":
            return self._send(None, raw=_REMOTE_ZIP, content_type="application/zip")
        if path.startswith("/skillhub/v1/skills/") and "/releases/" in path:
            parts = path[len("/skillhub/v1/skills/"):].split("/")
            if parts[0] == "remote-skill" and parts[2] == "r1":
                return self._hub(self._remote_release())
            return self._err("not_found", "技能版本不存在", 404)
        return self._err("not_found", "未知路径", 404)

    def _remote_release(self):
        files = [{"path": p, "sha256": hashlib.sha256(c).hexdigest(), "size": len(c), "mimeType": "text/markdown"}
                 for p, c in sorted(_REMOTE_FILES.items())]
        return {"skillId": "remote-skill", "name": "远程技能", "description": "远程技能", "license": "MIT",
                "sourceUrl": "https://example.com/remote-skill", "versionLabel": "2.0.0",
                "requirements": ["opendesign.canvas"], "showcase": [], "releaseId": "r1", "author": "mock",
                "contentHash": _content_hash(_REMOTE_FILES), "archiveSha256": hashlib.sha256(_REMOTE_ZIP).hexdigest(),
                "archiveBytes": len(_REMOTE_ZIP), "files": files,
                "downloadUrl": "https://example.test/skillhub/v1/remote.zip",
                "publishedAt": "2026-01-02T03:04:05Z"}

    def _draft_view(self, sub):
        return {k: v for k, v in sub.items() if k != "zip"}

    def do_POST(self):
        path = self.path.split("?")[0]
        st = _HubHandler.state
        if path == "/skillhub/v1/authorizations":
            self._json()
            st["polls"] = 0
            return self._hub({"deviceCode": "dev-1", "userCode": "ABCD-EFGH",
                              "verificationUrl": "https://example.test/activate", "expiresIn": 600, "interval": 5})
        if path == "/skillhub/v1/authorizations/token":
            body = self._json()
            if body.get("deviceCode") == "slow":
                return self._err("slow_down", "放慢", 400)
            st["polls"] = st.get("polls", 0) + 1
            if st["polls"] < 2:
                return self._err("authorization_pending", "等待确认", 400)
            return self._hub({"accessToken": "mock-token", "expiresIn": 3600})
        if path == "/skillhub/v1/authorizations/revoke":
            self._json()
            return self._hub({})
        if path == "/skillhub/v1/submissions":
            metadata = self._json()
            st["seq"] = st.get("seq", 0) + 1
            sid = f"sub-{st['seq']}"
            st["subs"][sid] = {"submissionId": sid, "revision": 1, "status": "draft", "metadata": metadata,
                               "files": [], "contentHash": "", "archiveSha256": "", "archiveBytes": 0, "zip": b""}
            st["idem"][self.headers.get("Idempotency-Key", "")] = sid
            return self._hub(self._draft_view(st["subs"][sid]))
        if path.startswith("/skillhub/v1/submissions/"):
            parts = path[len("/skillhub/v1/submissions/"):].split("/")
            sid = parts[0]
            sub = st["subs"].get(sid)
            if sub is None:
                return self._err("not_found", "草稿不存在", 404)
            action = parts[1] if len(parts) > 1 else ""
            if action == "uploads":
                raw = self._body()
                ctype = self.headers.get("Content-Type", "")
                msg = BytesParser(policy=email_policy).parsebytes(
                    b"Content-Type: " + ctype.encode() + b"\r\n\r\n" + raw)
                data = b""
                for part in msg.iter_parts():
                    if part.get_param("name", header="content-disposition") == "file":
                        data = part.get_payload(decode=True)
                sub["zip"] = data
                entries = {}
                with zipfile.ZipFile(io.BytesIO(data)) as reader:
                    for entry in reader.infolist():
                        if not entry.is_dir():
                            entries[entry.filename] = reader.read(entry)
                sub["files"] = [{"path": p, "sha256": hashlib.sha256(c).hexdigest(), "size": len(c),
                                 "mimeType": "text/markdown"} for p, c in sorted(entries.items())]
                sub["contentHash"] = _content_hash(entries)
                sub["archiveSha256"] = hashlib.sha256(data).hexdigest()
                sub["archiveBytes"] = len(data)
                sub["revision"] += 1
                return self._hub(self._draft_view(sub))
            if action == "validate":
                self._json()
                sub["status"] = "ready_to_submit"
                return self._hub(self._draft_view(sub))
            if action == "submit":
                self._json()
                sub["status"] = "submitted"
                sub["revision"] += 1
                return self._hub(self._draft_view(sub))
        return self._err("not_found", "未知路径", 404)


@pytest.fixture()
def hub(monkeypatch):
    server = HTTPServer(("127.0.0.1", 0), _HubHandler)
    port = server.server_address[1]
    _HubHandler.state = {"subs": {}, "idem": {}, "polls": 0, "seq": 0, "port": port}
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    real_client = httpx.Client

    def forward(request):
        target = request.url.copy_with(scheme="http", host="127.0.0.1", port=port)
        with real_client(timeout=45, trust_env=False, follow_redirects=False) as client:
            return client.request(request.method, target, headers=request.headers, content=request.content)

    class HubClient(real_client):
        def __init__(self, *args, **kwargs):
            kwargs["transport"] = httpx.MockTransport(forward)
            super().__init__(*args, **kwargs)

    # Keep the product contract HTTPS-only while the fixture transports mocked HTTPS requests locally.
    monkeypatch.setattr(skillmarket, "httpx", SimpleNamespace(Client=HubClient, HTTPError=httpx.HTTPError))
    base = "https://example.test/skillhub/v1"
    monkeypatch.setenv("OPENDESIGN_SKILLHUB_URL", base)
    yield base
    server.shutdown()


@pytest.mark.parametrize("configured", ["", "http://example.test/skillhub/v1", "https://user@example.test/skillhub/v1"])
def test_market_requires_explicit_https_environment(monkeypatch, configured):
    if configured:
        monkeypatch.setenv("OPENDESIGN_SKILLHUB_URL", configured)
    else:
        monkeypatch.delenv("OPENDESIGN_SKILLHUB_URL", raising=False)
    with pytest.raises(skillmarket.AppError) as exc:
        skillmarket._hub_base()
    assert exc.value.reason == "market_not_configured"


class _LazyApp:
    def __init__(self, data_dir):
        self.data_dir = data_dir
        self._app = None

    async def __call__(self, scope, receive, send):
        if self._app is None:
            self._app = create_app(Config().with_defaults(), self.data_dir)
        await self._app(scope, receive, send)


@pytest.fixture()
def client(tmp_path, hub):
    with TestClient(_LazyApp(str(tmp_path)), base_url="http://127.0.0.1",
                    client=("127.0.0.1", 12345)) as c:
        yield c, str(tmp_path)


def _create_skill(client, name="测试技能", instruction="# 测试技能\n\n这是正文指令。\n"):
    c, _ = client
    res = c.post("/api/skills", json={"skillName": name, "description": "简介", "instruction": instruction,
                                      "tag": "drama", "isPrivate": False})
    assert res.status_code == 200, res.text
    return res.json()["data"]["skill"]


# ---- skill_archive 自洽 ----

def test_archive_zip_self_consistent():
    files = {"SKILL.md": b"# T\n\ndesc\n", "a.txt": b"hello"}
    archive = skill_archive.finalize_skill_archive(files, skill_archive.parse_skill_markdown(files["SKILL.md"]))
    data1 = skill_archive.encode_skill_archive(archive["files"])
    data2 = skill_archive.encode_skill_archive(archive["files"])
    assert data1 == data2
    assert hashlib.sha256(data1).hexdigest() == hashlib.sha256(data2).hexdigest()
    assert archive["content_hash"] == skill_archive.content_digest(files)


def test_archive_content_hash_reproducible():
    files = {"SKILL.md": b"---\nname: x\ndescription: y\n---\n# x\n", "z.txt": b"abc"}
    assert skill_archive.content_digest(files) == _content_hash(files)


def test_data_file_path_rejects_secrets():
    assert skill_archive.data_file_path("SKILL.md")
    assert not skill_archive.data_file_path("node_modules/x.js")
    assert not skill_archive.data_file_path(".env")
    assert not skill_archive.data_file_path("secrets.json")
    assert not skill_archive.data_file_path("../escape")
    assert skill_archive.contains_private_data(b"btvpub_" + b"a" * 24)
    assert skill_archive.contains_private_data(b'{"market":1,"deviceCode":"x"}')
    assert not skill_archive.contains_private_data(b"normal text")


def test_parse_markdown_frontmatter():
    meta = skill_archive.parse_skill_markdown("---\nname: 我的技能\ndescription: 描述\nversion: 1.2.3\n---\n# 标题\n")
    assert meta["name"] == "我的技能" and meta["description"] == "描述" and meta["version"] == "1.2.3"


# ---- startup defaults ----

def test_startup_seeds_prompt_templates_and_allows_customization(client):
    c, _ = client
    res = c.get("/api/settings/prompt-templates")
    assert res.status_code == 200, res.text
    preferences = res.json()["data"]["preferences"]
    assert len(preferences) == 9
    assert all(item["template"] and item["template"]["enabled"] for item in preferences)
    assert all("defaultContent" not in item["definition"] for item in preferences)
    res = c.patch("/api/settings/prompt-templates/chapter_assets_extract",
                  json={"mode": "append", "content": "要求：{{项目名称}}"})
    assert res.status_code == 200, res.text
    assert res.json()["data"]["customization"]["mode"] == "append"


def test_default_added_builtin_skills_preserve_user_state(client):
    _, data_dir = client
    conn = sqlite3.connect(data_dir + "/open_ai_canvas.db")
    skill_id = "novel-to-manju-agent"
    seeded = conn.execute("SELECT current_version_id FROM skills WHERE id = ?", (skill_id,)).fetchone()[0]
    assert seeded, "启动种子必须已给内置技能建版本"
    assert conn.execute(
        "SELECT added, installed_version_id FROM user_skill_states WHERE skill_id = ?", (skill_id,)
    ).fetchone() == (1, seeded)
    conn.execute("UPDATE skills SET current_version_id = 'version-2' WHERE id = ?", (skill_id,))
    skills.ensure_default_added_builtin_skills(conn)
    assert conn.execute(
        "SELECT added, installed_version_id FROM user_skill_states WHERE skill_id = ?", (skill_id,)
    ).fetchone() == (1, "version-2")
    conn.execute("UPDATE user_skill_states SET added = 0 WHERE skill_id = ?", (skill_id,))
    skills.ensure_default_added_builtin_skills(conn)
    conn.commit()
    assert conn.execute(
        "SELECT added, installed_version_id FROM user_skill_states WHERE skill_id = ?", (skill_id,)
    ).fetchone() == (0, "version-2")
    conn.close()


# ---- skills CRUD ----

def test_create_update_delete_skill(client):
    c, _ = client
    skill = _create_skill(client)
    assert skill["skillName"] == "测试技能" and skill["sourceType"] == "markdown"
    sid = skill["skillId"]
    res = c.put(f"/api/skills/{sid}", json={"skillName": "改名", "description": "新简介",
                                           "instruction": "# 改名\n\n新正文。\n", "tag": "creative"})
    assert res.status_code == 200, res.text
    assert res.json()["data"]["skill"]["skillName"] == "改名"
    res = c.delete(f"/api/skills/{sid}")
    assert res.json()["data"]["deleted"] is True
    assert c.get(f"/api/skills/{sid}").status_code == 400


def test_create_skill_validation(client):
    c, _ = client
    res = c.post("/api/skills", json={"skillName": "", "description": "d", "instruction": "i", "tag": "drama"})
    assert res.status_code == 400 and "1-80" in res.json()["msg"]
    res = c.post("/api/skills", json={"skillName": "n", "description": "d", "instruction": "i", "tag": "invalid"})
    assert res.status_code == 400 and "分类" in res.json()["msg"]


def test_install_upload_markdown_and_zip(client):
    c, _ = client
    md = "---\nname: 上传技能\ndescription: 上传简介\n---\n# 上传技能\n".encode()
    res = c.post("/api/skills/install", files={"file": ("skill.md", md, "text/markdown")},
                 data={"tag": "drama"})
    assert res.status_code == 200, res.text
    assert res.json()["data"]["skill"]["skillName"] == "上传技能"
    zip_data = _make_zip({"SKILL.md": "---\nname: zip技能\ndescription: zip简介\n---\n# zip技能\n".encode()})
    res = c.post("/api/skills/install", files={"file": ("skill.zip", zip_data, "application/zip")})
    assert res.status_code == 200, res.text
    assert res.json()["data"]["skill"]["skillName"] == "zip技能"


# ---- auth device flow ----

def test_authorization_device_flow(client):
    c, _ = client
    res = c.post("/api/skills/market/authorization/start")
    assert res.status_code == 200, res.text
    assert res.json()["data"]["userCode"] == "ABCD-EFGH"
    res = c.get("/api/skills/market/authorization")
    assert res.json()["data"]["pending"] is True and res.json()["data"]["reason"] == "authorization_pending"
    res = c.get("/api/skills/market/authorization")
    assert res.json()["data"]["connected"] is True
    res = c.delete("/api/skills/market/authorization")
    assert res.json()["data"]["connected"] is False


def test_publish_requires_authorization(client):
    c, _ = client
    skill = _create_skill(client)
    res = c.post("/api/skills/market/publish-plans",
                 json={"skillId": skill["skillId"], "metadata": {"license": "MIT"}, "publicationTarget": "new"})
    assert res.status_code == 200, res.text
    plan = res.json()["data"]
    res = c.post(f"/api/skills/market/publish-plans/{plan['planId']}/upload",
                 json={"confirmed": True, "archiveSha256": plan["archiveSha256"]})
    assert res.status_code == 401 and res.json()["reason"] == "publishing_authorization_required"


# ---- publishing lifecycle ----

def _authorize(client):
    c, _ = client
    c.post("/api/skills/market/authorization/start")
    c.get("/api/skills/market/authorization")
    c.get("/api/skills/market/authorization")


def test_publish_full_lifecycle(client):
    c, _ = client
    _authorize(client)
    skill = _create_skill(client)
    res = c.post("/api/skills/market/publish-plans",
                 json={"skillId": skill["skillId"], "metadata": {"license": "MIT"}, "publicationTarget": "new"})
    plan = res.json()["data"]
    assert plan["status"] == "awaiting_upload_confirmation"
    assert plan["archiveSha256"] == hashlib.sha256(
        skill_archive.encode_skill_archive(skill_archive.archive_from_markdown(
            skill["instruction"], skill["skillName"], skill["description"])["files"])).hexdigest()
    res = c.post(f"/api/skills/market/publish-plans/{plan['planId']}/upload",
                 json={"confirmed": True, "archiveSha256": plan["archiveSha256"]})
    assert res.status_code == 200, res.text
    plan = res.json()["data"]
    assert plan["status"] == "awaiting_submit_confirmation" and plan["preview"]
    digest = plan["preview"]["previewDigest"]
    revision = plan["preview"]["revision"]
    res = c.post(f"/api/skills/market/publish-plans/{plan['planId']}/submit",
                 json={"confirmed": True, "revision": revision, "previewDigest": digest})
    assert res.status_code == 200, res.text
    assert res.json()["data"]["status"] == "submitted"


def test_publish_upload_hash_gate(client):
    c, _ = client
    _authorize(client)
    skill = _create_skill(client)
    plan = c.post("/api/skills/market/publish-plans",
                  json={"skillId": skill["skillId"], "metadata": {"license": "MIT"}}).json()["data"]
    res = c.post(f"/api/skills/market/publish-plans/{plan['planId']}/upload",
                 json={"confirmed": True, "archiveSha256": "wrong"})
    assert res.status_code == 409 and "待上传文件已变化" in res.json()["msg"]
    res = c.post(f"/api/skills/market/publish-plans/{plan['planId']}/upload", json={"confirmed": False})
    assert res.status_code == 400


def test_publish_submit_digest_gate(client):
    c, _ = client
    _authorize(client)
    skill = _create_skill(client)
    plan = c.post("/api/skills/market/publish-plans",
                  json={"skillId": skill["skillId"], "metadata": {"license": "MIT"}}).json()["data"]
    plan = c.post(f"/api/skills/market/publish-plans/{plan['planId']}/upload",
                  json={"confirmed": True, "archiveSha256": plan["archiveSha256"]}).json()["data"]
    res = c.post(f"/api/skills/market/publish-plans/{plan['planId']}/submit",
                 json={"confirmed": True, "revision": plan["preview"]["revision"], "previewDigest": "stale"})
    assert res.status_code == 409 and "预览已变化" in res.json()["msg"]


def test_publish_target_validation(client):
    c, _ = client
    skill = _create_skill(client)
    res = c.post("/api/skills/market/publish-plans",
                 json={"skillId": skill["skillId"], "metadata": {"license": "MIT", "skillId": "x"}})
    assert res.status_code == 400 and res.json()["reason"] == "invalid_publication_target"
    res = c.post("/api/skills/market/publish-plans",
                 json={"skillId": skill["skillId"], "metadata": {"license": "MIT"},
                       "publicationTarget": "existing", "marketSkillId": skill["skillId"]})
    assert res.status_code == 400 and res.json()["reason"] == "invalid_publication_target"
    res = c.post("/api/skills/market/publish-plans",
                 json={"skillId": skill["skillId"], "metadata": {}})
    assert res.status_code == 400 and "许可证" in res.json()["msg"]


def test_publish_plans_list_and_get(client):
    c, _ = client
    skill = _create_skill(client)
    plan = c.post("/api/skills/market/publish-plans",
                  json={"skillId": skill["skillId"], "metadata": {"license": "MIT"}}).json()["data"]
    res = c.get("/api/skills/market/publish-plans")
    assert res.json()["data"]["items"][0]["planId"] == plan["planId"]
    res = c.get(f"/api/skills/market/publish-plans/{plan['planId']}")
    assert res.json()["data"]["planId"] == plan["planId"]
    assert c.get("/api/skills/market/publish-plans/nonexistent").status_code == 400


# ---- market install / fork / rollback ----

def test_market_install_and_fork(client):
    c, _ = client
    res = c.post("/api/skills/market/install", json={"skillId": "remote-skill", "releaseId": "r1"})
    assert res.status_code == 200, res.text
    skill = res.json()["data"]["skill"]
    assert skill["sourceType"] == "market" and skill["skillName"] == "远程技能"
    res = c.post("/api/skills/market/fork", json={"skillId": skill["skillId"]})
    assert res.status_code == 200, res.text
    fork = res.json()["data"]["skill"]
    assert fork["skillName"].endswith(" · 我的改写") and fork["isPrivate"] is True


def test_market_rollback(client):
    c, _ = client
    skill = _create_skill(client)
    sid = skill["skillId"]
    c.put(f"/api/skills/{sid}", json={"skillName": "测试技能", "description": "简介",
                                     "instruction": "# 第二版\n\n新正文。\n", "tag": "drama"})
    versions = c.get(f"/api/skills/market/versions/{sid}").json()["data"]["versions"]
    assert len(versions) >= 2
    first_version = versions[-1]["id"]
    res = c.post("/api/skills/market/rollback", json={"skillId": sid, "versionId": first_version})
    assert res.status_code == 200, res.text
    assert res.json()["data"]["skill"]["versionId"] == first_version


def test_market_install_verify_failure(client):
    c, _ = client
    res = c.post("/api/skills/market/install", json={"skillId": "remote-skill", "releaseId": "missing"})
    assert res.status_code == 404


# ---- github install / sync ----

@pytest.fixture()
def github_hub(monkeypatch, tmp_path):
    commit = "a" * 40
    files = {"SKILL.md": "---\nname: gh技能\ndescription: gh简介\n---\n# gh技能\n".encode()}
    zip_data = _make_zip({f"repo-{commit}/{p}": c for p, c in files.items()})
    # ZIP comment must equal commit SHA
    buf = io.BytesIO(zip_data)
    with zipfile.ZipFile(buf, "a") as writer:
        writer.comment = commit.encode()
    zip_data = buf.getvalue()

    class GHHandler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            if "/commits/" in self.path:
                body = json.dumps({"sha": commit, "commit": {"tree": {"sha": "b" * 40}}}).encode()
            elif "/repos/" in self.path:
                body = json.dumps({"default_branch": "main"}).encode()
            elif "/zip/" in self.path:
                body = zip_data
            else:
                body = b"{}"
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = HTTPServer(("127.0.0.1", 0), GHHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    monkeypatch.setenv("OPENDESIGN_GITHUB_API_URL", base)
    monkeypatch.setenv("OPENDESIGN_GITHUB_CODELOAD_URL", base)
    yield base, commit
    server.shutdown()


def test_github_install_and_sync(client, github_hub):
    c, _ = client
    base, commit = github_hub
    res = c.post("/api/skills/install/github", json={"url": "https://github.com/owner/repo", "tag": "drama"})
    assert res.status_code == 200, res.text
    skill = res.json()["data"]["skill"]
    assert skill["sourceType"] == "github" and skill["skillName"] == "gh技能"
    assert skill["sourceCommit"] == commit
    res = c.post(f"/api/skills/{skill['skillId']}/sync")
    assert res.status_code == 200, res.text
    assert res.json()["data"]["skill"]["syncStatus"] == "synced"


def test_github_url_validation(client):
    c, _ = client
    res = c.post("/api/skills/install/github", json={"url": "https://gitlab.com/owner/repo"})
    assert res.status_code == 400