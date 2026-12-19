"""附件 mime 交叉核对：
node/asset 目标解析授权资源、mime 与 kind 一致放行、不一致拒绝、陌生资源拒绝、双目标/无目标拒绝。"""
import json
import pathlib
import sqlite3

import pytest

from opendesign_backend.domains import workspace
from opendesign_backend.domains.assistant_engine import assistant_admission as admission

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


def _seed(conn, uid):
    conn.execute("INSERT INTO canvas_projects (id,user_id,project_id,library_folder_id,title,payload_json,revision,created_at,updated_at) "
                 "VALUES (?,?,?,?,?,?,?,?,?)",
                 ("c1", uid, "", "", "t", json.dumps({"nodes": [{"id": "n1", "type": "image",
                   "metadata": {"storageKey": "resource:r1"}}], "connections": []}), 1, "2026-01-01", "2026-01-01"))
    conn.execute("INSERT INTO assets (id,user_id,kind,status,payload_json,created_at,updated_at) VALUES (?,?,?,?,?,?,?)",
                 ("a1", uid, "image", "ready", json.dumps({"data": {"storageKey": "resource:r1"}}), "2026-01-01", "2026-01-01"))
    conn.execute("INSERT INTO resources (id,user_id,kind,status,provider,mime_type,size,created_at,updated_at) "
                 "VALUES (?,?,?,?,?,?,?,?,?)", ("r1", uid, "image", "ready", "local", "image/png", 10, "2026-01-01", "2026-01-01"))
    conn.commit()


def _att(**kw):
    base = {"resourceId": "r1", "kind": "image", "name": "n", "purpose": "analysis"}
    base.update(kw)
    return base


def test_node_target_mime_ok(conn):
    uid = _uid(conn)
    _seed(conn, uid)
    admission.validate_attachment_media(conn, uid, "c1", [_att(nodeId="n1")])


def test_asset_target_mime_ok(conn):
    uid = _uid(conn)
    _seed(conn, uid)
    admission.validate_attachment_media(conn, uid, "c1", [_att(assetId="a1")])


def test_mime_mismatch_denied(conn):
    uid = _uid(conn)
    _seed(conn, uid)
    with pytest.raises(admission.AdmissionError) as ei:
        admission.validate_attachment_media(conn, uid, "c1", [_att(nodeId="n1", kind="video")])
    assert ei.value.message == "素材类型与实际文件不一致"


def test_foreign_resource_denied(conn):
    uid = _uid(conn)
    _seed(conn, uid)
    with pytest.raises(admission.AdmissionError):
        admission.validate_attachment_media(conn, uid, "c1", [_att(nodeId="n1", resourceId="foreign")])


def test_target_exclusivity(conn):
    uid = _uid(conn)
    _seed(conn, uid)
    with pytest.raises(admission.AdmissionError):
        admission.validate_attachment_media(conn, uid, "c1", [_att(nodeId="n1", assetId="a1")])
    with pytest.raises(admission.AdmissionError):
        admission.validate_attachment_media(conn, uid, "c1", [_att()])


def _seed_skill(conn, uid, requirements=None):
    conn.execute("INSERT INTO skills (id,owner_id,name,current_version_id,content_hash,status,created_at,updated_at) "
                 "VALUES (?,?,?,?,?,?,?,?)",
                 ("s1", uid, "技能", "v1", "h1", 1, "2026-01-01", "2026-01-01"))
    conn.execute("INSERT INTO skill_versions (id,skill_id,version_label,content_hash,market_release_json,created_at) "
                 "VALUES (?,?,?,?,?,?)",
                 ("v1", "s1", "1", "h1", json.dumps({"requirements": requirements or ["opendesign.canvas"]}), "2026-01-01"))
    conn.execute("INSERT INTO user_skill_states (id,user_id,skill_id,installed_version_id,added,created_at,updated_at) "
                 "VALUES (?,?,?,?,?,?,?)", ("st1", uid, "s1", "v1", 1, "2026-01-01", "2026-01-01"))
    conn.commit()


def _pin(**kw):
    base = {"skillId": "s1", "versionId": "v1", "contentHash": "h1"}
    base.update(kw)
    return base


def test_skill_pin_installed_ok(conn):
    uid = _uid(conn)
    _seed_skill(conn, uid)
    assert admission.validate_agent_skills(conn, uid, [_pin()]) == [_pin()]


def test_skill_pin_dedup(conn):
    uid = _uid(conn)
    _seed_skill(conn, uid)
    with pytest.raises(admission.AdmissionError) as ei:
        admission.validate_agent_skills(conn, uid, [_pin(), _pin()])
    assert ei.value.message == "同一轮不能选择同一技能的多个版本"


def test_skill_pin_not_installed(conn):
    uid = _uid(conn)
    _seed_skill(conn, uid)
    conn.execute("DELETE FROM user_skill_states")
    conn.commit()
    with pytest.raises(admission.AdmissionError):
        admission.validate_agent_skills(conn, uid, [_pin()])


def test_skill_pin_hash_mismatch(conn):
    uid = _uid(conn)
    _seed_skill(conn, uid)
    with pytest.raises(admission.AdmissionError):
        admission.validate_agent_skills(conn, uid, [_pin(contentHash="other")])


def test_skill_pin_image_capability_denied(conn):
    uid = _uid(conn)
    _seed_skill(conn, uid, requirements=["model.image"])
    with pytest.raises(admission.AdmissionError) as ei:
        admission.validate_agent_skills(conn, uid, [_pin()])
    assert ei.value.status == 409