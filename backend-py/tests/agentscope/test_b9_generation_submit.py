"""B9 生成提交花钱闸门比对（grant 仅确认端点创建；未确认拒绝/targets DeepEqual/owner 撤销）。"""
import json
import pathlib
import sqlite3

import pytest

from opendesign_backend.domains import modelconfig, workspace
from opendesign_backend.domains.assistant import turns as assistant_turns
from opendesign_backend.domains.canvas import projects as canvas_projects
from opendesign_backend.domains.generation import propose as generation_propose, submit as generation_submit
from opendesign_backend.domains.modelcatalog import defaults as modelcatalog_defaults
from opendesign_backend.domains.operations.errors import OperationError

SCHEMA = pathlib.Path(__file__).resolve().parents[2] / "src/opendesign_backend/runtime/schema_v29.sql"
TURN = "aabbccdd11223344"


@pytest.fixture(autouse=True)
def managed_environment(monkeypatch, tmp_path):
    monkeypatch.setenv("OPENDESIGN_MEDIA_BASE_URL", "https://example.test")
    modelconfig.ProviderConfig(str(tmp_path)).save(json.dumps({
        "channels": [{"id": "opendesign", "apiKey": "managed-test-key", "baseUrl": "https://example.test"}]
    }).encode())


@pytest.fixture()
def conn():
    c = sqlite3.connect(":memory:")
    c.executescript(SCHEMA.read_text())
    workspace.ensure_local_workspace(c)
    # B2b：Select 系统渠道早期闸门需 opendesign 系统渠道+seedream 模型（builtin 预设 apiKey 空→系统渠道路径）。
    ts = "2026-01-02 03:00:00.000000+00:00"
    c.execute("INSERT INTO model_channels (id, user_id, scope, enabled, name, base_url, api_format, created_at, updated_at) "
              "VALUES ('opendesign', '', 'system', 1, 'openDesign', 'https://example.test', 'openai', ?, ?)", (ts, ts))
    c.execute("INSERT INTO channel_models (id, channel_id, model_key, capability, protocol, enabled, capability_config_json, created_at, updated_at) "
              "VALUES ('cm-seedream', 'opendesign', 'seedream', 'image', 'openai', 1, ?, ?, ?)",
              (json.dumps({"image": modelcatalog_defaults.default_image_capability_config("openai", "seedream")},
                          ensure_ascii=False, separators=(",", ":")), ts, ts))
    c.commit()
    yield c
    c.close()


@pytest.fixture()
def data_dir(tmp_path):
    return str(tmp_path)


def _uid(conn):
    return conn.execute("SELECT id FROM workspaces ORDER BY created_at ASC LIMIT 1").fetchone()[0]


def _setup(conn):
    uid = _uid(conn)
    doc = {"id": "c1", "title": "T", "revision": 0,
           "nodes": [{"id": "n1", "type": "image", "metadata": {"prompt": "猫", "model": "opendesign::seedream"}}],
           "connections": []}
    canvas_projects.upsert_canvas_project(conn, uid, json.dumps(doc).encode())
    reader = lambda c, u, cid: json.dumps(canvas_projects.get_canvas_project(c, u, cid)).encode()
    assistant_turns.begin(conn, uid, "c1", TURN, {"permission_mode": "canvas"}, reader)
    snap = {"imageModel": "opendesign::seedream", "revision": 1,
            "channels": [{"id": "opendesign", "enabled": True, "models": ["seedream"], "modelAliases": {},
                          "modelProfiles": [{"model": "seedream", "capability": "image"}]}]}
    result = generation_propose.propose_generation(conn, uid, "c1", {"kind": "image", "nodeIds": ["n1"]},
                                                   snap, lambda k: None, caller_kind="assistant", turn_id=TURN)
    return uid, result


def test_submit_without_confirm_rejected(conn, data_dir):
    uid, result = _setup(conn)
    with pytest.raises(OperationError) as ei:
        generation_submit.submit_generation(conn, uid, TURN, "c1", result["targets"], data_dir=data_dir)
    assert ei.value.reason == "production_authorization_required"


def test_confirm_then_submit_creates_tasks(conn, data_dir):
    uid, result = _setup(conn)
    generation_submit.confirm_production(conn, uid, TURN, "c1", result["proposalId"])
    outcome = generation_submit.submit_generation(conn, uid, TURN, "c1", result["targets"], data_dir=data_dir)
    assert len(outcome["taskIds"]) == 1
    assert conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == 1
    from opendesign_backend.domains.generation import order_store as gos
    order = gos.lookup_generation_order(conn, uid, result["proposalId"])
    assert order["status"] == "submitted" and order["taskIds"] == outcome["taskIds"]


def test_submit_changed_targets_rejected(conn, data_dir):
    uid, result = _setup(conn)
    generation_submit.confirm_production(conn, uid, TURN, "c1", result["proposalId"])
    changed = json.loads(json.dumps(result["targets"]))
    changed[0]["prompt"] = "改成狗"
    with pytest.raises(OperationError) as ei:
        generation_submit.submit_generation(conn, uid, TURN, "c1", changed, data_dir=data_dir)
    assert ei.value.reason == "production_changed"


def test_submit_owner_undone_revoked(conn, data_dir):
    uid, result = _setup(conn)
    generation_submit.confirm_production(conn, uid, TURN, "c1", result["proposalId"])
    conn.execute("UPDATE assistant_turns SET undone = 1 WHERE turn_id = ?", (TURN,))
    with pytest.raises(OperationError) as ei:
        generation_submit.submit_generation(conn, uid, TURN, "c1", result["targets"], data_dir=data_dir)
    assert ei.value.reason == "production_revoked"


def test_submit_idempotent_tasks(conn, data_dir):
    uid, result = _setup(conn)
    generation_submit.confirm_production(conn, uid, TURN, "c1", result["proposalId"])
    o1 = generation_submit.submit_generation(conn, uid, TURN, "c1", result["targets"], data_dir=data_dir)
    o2 = generation_submit.submit_generation(conn, uid, TURN, "c1", result["targets"], data_dir=data_dir)
    assert o1["taskIds"] == o2["taskIds"]
    assert conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == 1

def _exec_submit(conn, uid, proposal_id, node_ids, op_id, data_dir=None):
    from opendesign_backend.domains.ops.factory import build_ops_registry
    from opendesign_backend.domains.operations.identity import Request, manual_caller
    from opendesign_backend.domains.canvas.ops_read import CanvasDomain
    reg = build_ops_registry(data_dir)
    req = Request(user_id=uid, op="canvas.generation.submit", op_id=op_id,
                  params=json.dumps({"canvasId": "c1", "proposalId": proposal_id,
                                     "nodeIds": node_ids}).encode(), caller=manual_caller())
    return reg.execute(req, conn, lambda c: CanvasDomain(c))


def test_op_submit_without_confirm_rejected(conn, data_dir):
    uid, result = _setup(conn)
    proposal = result["proposalId"]
    with pytest.raises(OperationError) as ei:
        _exec_submit(conn, uid, proposal, ["n1"], "submit-1", data_dir)
    assert ei.value.reason == "generation_approval_required"


def test_op_submit_after_confirm(conn, data_dir):
    uid, result = _setup(conn)
    proposal = result["proposalId"]
    generation_submit.confirm_production(conn, uid, TURN, "c1", proposal)
    r = _exec_submit(conn, uid, proposal, ["n1"], "submit-2", data_dir)
    assert r.result.get("canvasId") == "c1" or r.result.get("orderId")
