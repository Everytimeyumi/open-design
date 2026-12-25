"""B11 skill.catalog 读 op 比对（空目录/分页参数校验）。"""
import json
import pathlib
import sqlite3

import pytest

from opendesign_backend.domains import workspace
from opendesign_backend.domains.canvas.ops_read import CanvasDomain
from opendesign_backend.domains.operations.identity import Request, manual_caller
from opendesign_backend.domains.ops.factory import build_ops_registry
from opendesign_backend.domains.operations.errors import OperationError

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


def _catalog(conn, uid, params):
    reg = build_ops_registry()
    req = Request(user_id=uid, op="skill.catalog", params=json.dumps(params).encode(), caller=manual_caller())
    return reg.execute(req, conn, lambda c: CanvasDomain(c))


def test_skill_catalog_empty(conn):
    res = _catalog(conn, _uid(conn), {})
    assert res.result["skills"] == [] and res.result["total"] == 0
    assert res.result["offset"] == 0 and res.result["limit"] == 50


def test_skill_catalog_invalid_limit(conn):
    with pytest.raises(OperationError) as ei:
        _catalog(conn, _uid(conn), {"limit": 100})
    assert ei.value.reason == "invalid_skill_catalog_query"


def test_skill_catalog_negative_offset(conn):
    with pytest.raises(OperationError) as ei:
        _catalog(conn, _uid(conn), {"offset": -1})
    assert ei.value.reason == "invalid_skill_catalog_query"


def test_skill_catalog_id_too_long(conn):
    with pytest.raises(OperationError) as ei:
        _catalog(conn, _uid(conn), {"id": "x" * 81})
    assert ei.value.reason == "invalid_skill_catalog_query"


def _get(conn, uid, params):
    reg = build_ops_registry()
    req = Request(user_id=uid, op="skill.get", params=json.dumps(params).encode(), caller=manual_caller())
    return reg.execute(req, conn, lambda c: CanvasDomain(c))


def test_skill_get_requires_id(conn):
    with pytest.raises(OperationError) as ei:
        _get(conn, _uid(conn), {})
    assert ei.value.reason == "invalid_skill_read"


def test_skill_get_missing_skill(conn):
    with pytest.raises(OperationError):
        _get(conn, _uid(conn), {"skillId": "nonexistent-skill"})

def test_pinned_skill_reads_own_package(conn, tmp_path):
    from opendesign_backend.domains import skills
    from opendesign_backend.domains.skill.archive import encode_skill_archive

    uid = _uid(conn)
    req = {"skillName": "测试技能", "description": "简介", "tag": "drama",
           "instruction": "# 测试技能\n\n第一版。\n"}
    first = skills.create_skill(conn, str(tmp_path), uid, req)
    key = first["skillId"]
    version, digest = conn.execute(
        "SELECT current_version_id, content_hash FROM skills WHERE id=?", (key,)).fetchone()
    skills.update_skill(conn, str(tmp_path), uid, key, {**req, "instruction": "# 测试技能\n\n第二版。\n"})
    registry = build_ops_registry(str(tmp_path))

    def read(**extra):
        params = {"skillId": key, "versionId": version, "contentHash": digest, **extra}
        req = Request(user_id=uid, op="skill.get", params=json.dumps(params).encode(), caller=manual_caller())
        return registry.execute(req, conn, lambda c: CanvasDomain(c)).result

    assert "第一版" in read()["instruction"]
    assert read(contentHash="")["contentHash"] == digest
    for changes in [{"versionId": "missing"}, {"contentHash": "wrong"}, {"versionId": ""}]:
        with pytest.raises(OperationError):
            read(**changes)
    path = tmp_path / "skill-packages" / key / (version + ".zip")
    path.write_bytes(encode_skill_archive({"SKILL.md": b"# Altered\n\nBody\n"}))
    with pytest.raises(OperationError):
        read()
    path.rename(path.with_suffix(".missing"))
    with pytest.raises(OperationError):
        read()
