"""approve_order 花钱闸门：submitted 不重复扣费、assistant 来源
走 confirm+submit、外部来源设 approved、not-found/undone/invalidated 门。"""
import json
import pathlib
import sqlite3
from types import SimpleNamespace

import pytest

from opendesign_backend.domains import model_catalog_ops, modelconfig, workspace
from opendesign_backend.domains.assistant import provider as assistant_provider, turns as assistant_turns
from opendesign_backend.domains.canvas import projects as canvas_projects
from opendesign_backend.domains.generation import order_store as generation_order_store, propose as generation_propose, submit as generation_submit
from opendesign_backend.domains.ops import factory as ops_factory
from opendesign_backend.domains.modelcatalog import defaults as modelcatalog_defaults
from opendesign_backend.domains.operations.errors import OperationError

SCHEMA = pathlib.Path(__file__).resolve().parents[1] / "src/opendesign_backend/runtime/schema_v29.sql"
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
    ts = "2026-01-02 03:00:00.000000+00:00"
    c.execute("INSERT INTO model_channels (id, user_id, scope, enabled, name, base_url, api_format, created_at, updated_at) "
              "VALUES ('opendesign', '', 'system', 1, 'OpenDesign', 'https://example.test', 'openai', ?, ?)", (ts, ts))
    c.execute("INSERT INTO channel_models (id, channel_id, model_key, capability, protocol, enabled, capability_config_json, created_at, updated_at) "
              "VALUES ('cm-seedream', 'opendesign', 'seedream', 'image', 'openai', 1, ?, ?, ?)",
              (json.dumps({"image": modelcatalog_defaults.default_image_capability_config("openai", "seedream")},
                          ensure_ascii=False, separators=(",", ":")), ts, ts))
    c.commit()
    yield c
    c.close()


def _uid(conn):
    return conn.execute("SELECT id FROM workspaces ORDER BY created_at ASC LIMIT 1").fetchone()[0]


def _setup(conn, tmp_path):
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
    return uid, result, str(tmp_path)


def test_registered_generation_proposal_resolves_model_pricing(conn, tmp_path, monkeypatch):
    uid = _uid(conn)
    doc = {"id": "c1", "title": "T", "revision": 0,
           "nodes": [{"id": "n1", "type": "image", "metadata": {"prompt": "猫", "model": "opendesign::seedream"}}],
           "connections": []}
    canvas_projects.upsert_canvas_project(conn, uid, json.dumps(doc).encode())
    snapshot = {"imageModel": "opendesign::seedream", "revision": 1,
                "channels": [{"id": "opendesign", "enabled": True, "models": ["seedream"], "modelAliases": {},
                              "modelProfiles": [{"model": "seedream", "capability": "image"}]}]}
    monkeypatch.setattr(assistant_provider, "assistant_config", lambda data_dir: snapshot)
    monkeypatch.setattr(model_catalog_ops, "model_price_table", lambda config, model_key: None)
    registry = ops_factory.build_ops_registry(str(tmp_path))
    ctx = SimpleNamespace(domain=SimpleNamespace(conn=conn), user_id=uid,
                          caller=SimpleNamespace(kind="assistant", read_only=False), turn_id=TURN)
    result = registry.ops["canvas.generation.propose"].handler(ctx, json.dumps({
        "canvasId": "c1", "kind": "image", "nodeIds": ["n1"]}).encode())
    assert result["proposalId"]
    assert generation_order_store.lookup_generation_order(conn, uid, result["proposalId"])["status"] == "pending"


def test_approve_assistant_sourced_submits(conn, tmp_path):
    uid, result, data_dir = _setup(conn, tmp_path)
    outcome = generation_submit.approve_order(conn, uid, result["proposalId"], "ui", data_dir)
    assert len(outcome["taskIds"]) == 1
    order = generation_order_store.lookup_generation_order(conn, uid, result["proposalId"])
    assert order["status"] == "submitted" and order["taskIds"] == outcome["taskIds"]


def test_approve_submitted_returns_receipt_no_recharge(conn, tmp_path):
    uid, result, data_dir = _setup(conn, tmp_path)
    first = generation_submit.approve_order(conn, uid, result["proposalId"], "ui", data_dir)
    before = conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0]
    again = generation_submit.approve_order(conn, uid, result["proposalId"], "ui", data_dir)
    assert again["taskIds"] == first["taskIds"]
    assert again["status"] == "submitted"
    assert conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == before


def test_approve_external_sets_approved(conn):
    uid = _uid(conn)
    generation_order_store.upsert_generation_order(conn, uid, {
        "orderId": "ext-1", "proposalId": "ext-1", "canvasId": "c1", "status": "pending",
        "kind": "image", "model": "m", "modelKey": "m", "nodeIds": ["n1"], "targets": []})
    out = generation_submit.approve_order(conn, uid, "ext-1", "owner-cli")
    assert out["status"] == "approved"
    assert out["order"]["approvedBy"] == "owner-cli"


def test_approve_not_found(conn):
    uid = _uid(conn)
    with pytest.raises(OperationError) as ei:
        generation_submit.approve_order(conn, uid, "ghost", "ui")
    assert ei.value.reason == "generation_order_not_found"


def test_approve_undone_turn_rejected(conn, tmp_path):
    uid, result, data_dir = _setup(conn, tmp_path)
    conn.execute("UPDATE assistant_turns SET undone = 1 WHERE turn_id = ?", (TURN,))
    with pytest.raises(OperationError) as ei:
        generation_submit.approve_order(conn, uid, result["proposalId"], "ui", data_dir)
    assert ei.value.reason == "turn_undone"


def test_approve_invalidated_turn_rejected(conn, tmp_path):
    uid, result, data_dir = _setup(conn, tmp_path)
    conn.execute("UPDATE assistant_turns SET continuation_invalidated = 1 WHERE turn_id = ?", (TURN,))
    with pytest.raises(OperationError) as ei:
        generation_submit.approve_order(conn, uid, result["proposalId"], "ui", data_dir)
    assert ei.value.reason == "continuation_intent_changed"