"""B5 生成提案比对（冻结 targets+estimate+pending 订单；kind 冲突/混模/批量/只读不记录）。"""
import json
import pathlib
import sqlite3

import pytest

from opendesign_backend.domains.generation import order_store as gos
from opendesign_backend.domains.generation import propose as gp
from opendesign_backend.domains import workspace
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


def _seed(conn, uid):
    from opendesign_backend.domains.canvas import projects as canvas_projects
    doc = {"id": "c1", "title": "T", "revision": 0,
           "nodes": [{"id": "n1", "type": "image", "metadata": {"prompt": "一只猫", "model": "opendesign::seedream", "size": "1K"}},
                     {"id": "n2", "type": "image", "metadata": {"prompt": "一只狗", "model": "opendesign::seedream"}}],
           "connections": [{"id": "e1", "fromNodeId": "n2", "toNodeId": "n1"}]}
    canvas_projects.upsert_canvas_project(conn, uid, json.dumps(doc).encode())


def _snapshot():
    return {"imageModel": "opendesign::seedream", "revision": 3,
            "channels": [{"id": "opendesign", "enabled": True, "models": ["seedream"], "modelAliases": {},
                          "modelProfiles": [{"model": "seedream", "capability": "image"}]}]}


def _resolver(key):
    return {"image_price_table": {"output": {"standard": {"1K": 0.5}}, "default_size": "1K", "default_quality": "standard"}}


def test_propose_freezes_targets_and_order(conn):
    uid = _uid(conn)
    _seed(conn, uid)
    result = gp.propose_generation(conn, uid, "c1", {"kind": "image", "nodeIds": ["n1", "n2"]},
                                   _snapshot(), _resolver, caller_kind="assistant", turn_id="turn-1")
    assert result["status"] == "pending" and result["modelKey"] == "opendesign::seedream"
    assert len(result["targets"]) == 2 and result["targets"][0]["prompt"] == "一只猫"
    assert result["targets"][0]["referenceNodeIds"] == ["n2"]
    assert result["estimate"]["priced"] == 2
    assert result["source"]["modelConfigRevision"] == 3
    order = gos.lookup_generation_order(conn, uid, result["proposalId"])
    assert order["status"] == "pending" and order["sourceTurnId"] == "turn-1"


def test_propose_readonly_no_order(conn):
    uid = _uid(conn)
    _seed(conn, uid)
    result = gp.propose_generation(conn, uid, "c1", {"kind": "image", "nodeIds": ["n1"]},
                                   _snapshot(), _resolver, caller_read_only=True)
    assert "order" not in result
    assert gos.lookup_generation_order(conn, uid, result["proposalId"]) is None


def test_propose_node_not_in_canvas(conn):
    uid = _uid(conn)
    _seed(conn, uid)
    with pytest.raises(OperationError) as ei:
        gp.propose_generation(conn, uid, "c1", {"kind": "image", "nodeIds": ["ghost"]}, _snapshot(), _resolver)
    assert ei.value.reason == "node_not_in_canvas"


def test_propose_batch_limit(conn):
    uid = _uid(conn)
    _seed(conn, uid)
    with pytest.raises(OperationError) as ei:
        gp.propose_generation(conn, uid, "c1", {"kind": "image", "nodeIds": ["n1"] * 9}, _snapshot(), _resolver)
    assert ei.value.reason == "invalid_batch"


def test_propose_kind_mismatch(conn):
    uid = _uid(conn)
    _seed(conn, uid)
    with pytest.raises(OperationError) as ei:
        gp.propose_generation(conn, uid, "c1", {"kind": "video", "nodeIds": ["n1"]}, _snapshot(), _resolver)
    assert ei.value.reason == "generation_model_kind_mismatch"


def test_propose_no_default_model(conn):
    uid = _uid(conn)
    _seed(conn, uid)
    snap = _snapshot()
    snap["imageModel"] = ""
    # 节点显式模型仍可解析
    result = gp.propose_generation(conn, uid, "c1", {"kind": "image", "nodeIds": ["n1"]}, snap, _resolver)
    assert result["modelKey"] == "opendesign::seedream"

def test_model_price_table_from_saved_catalog():
    from opendesign_backend.domains import model_catalog_ops
    snap = {"channels": [{"id": "opendesign", "enabled": True, "modelProfiles": [
        {"model": "seedream", "capability": "image",
         "pricing": {"image_price_table": {"output": {"standard": {"1K": 0.5}}, "default_size": "1K", "default_quality": "standard"}}}]}]}
    table = model_catalog_ops.model_price_table(snap, "opendesign::seedream")
    assert table and table["image_price_table"]["output"]["standard"]["1K"] == 0.5
    assert model_catalog_ops.model_price_table(snap, "opendesign::missing") is None
    est = gp.pricing.quote(table, {"kind": "image", "modelKey": "opendesign::seedream", "count": 1,
                                   "parameters": {"size": "1K", "quality": "standard"}, "referenceImages": 0, "size": "1K", "quality": "standard"})
    assert est.get("amount") is not None


def test_model_price_table_absent_unknown():
    from opendesign_backend.domains import model_catalog_ops
    snap = {"channels": [{"id": "custom", "enabled": True, "modelProfiles": [
        {"model": "m", "capability": "image"}]}]}
    assert model_catalog_ops.model_price_table(snap, "custom::m") is None
    est = gp.pricing.quote(None, {"kind": "image", "modelKey": "custom::m", "count": 1})
    assert est["amount"] is None
