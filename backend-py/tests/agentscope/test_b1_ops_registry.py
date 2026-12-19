"""B1 ops 注册表/存储行为合同比对。

行为断言（非源码文本）：幂等 replay/冲突/调用方门禁/effect-identity/List 过滤/turn 上下文落库。
具体 op 的 NDJSON/落库比对在 B3+ 注册真实 op 后补。
"""
import json
import sqlite3

import pytest

from opendesign_backend.domains.operations.identity import (
    Request, assistant_caller, external_caller, manual_caller)
from opendesign_backend.domains.operations.registry import Op, Registry

DDL = ("CREATE TABLE agent_op_records (user_id text, op_id text, op text, payload_hash text, "
       "status text, result_json text, turn_id text, caller_kind text, client_id text, "
       "client_label text, created_at datetime, updated_at datetime, PRIMARY KEY (user_id, op_id))")


class _Domain:
    pass


def _binder(conn):
    return _Domain()


@pytest.fixture()
def conn():
    c = sqlite3.connect(":memory:")
    c.execute(DDL)
    yield c
    c.close()


def _registry():
    reg = Registry()
    reg.register(Op(id="test.read", summary="read", read_only=True, scope="workspace_read",
                    handler=lambda ctx, params: {"ok": True}))
    reg.register(Op(id="test.write", summary="write", scope="canvas",
                    params=b'{"type":"object","properties":{"value":{"type":"string"}}}',
                    handler=lambda ctx, params: {"revision": 1, "value": json.loads(params).get("value")}))
    reg.register(Op(id="canvas.task.bind", summary="bind", scope="canvas", assistant_canvas=True,
                    handler=lambda ctx, params: {"bound": True}))
    return reg


def _exec(reg, conn, op, op_id="", params=b"{}", caller=None, turn_id="", turn_guard=None):
    req = Request(user_id="u1", op=op, op_id=op_id, params=params,
                  caller=caller or manual_caller(), turn_id=turn_id)
    return reg.execute(req, conn, _binder, turn_guard=turn_guard)


def test_write_then_replay(conn):
    reg = _registry()
    r1 = _exec(reg, conn, "test.write", "op1", b'{"value":"a"}')
    assert r1.replayed is False and r1.result == {"revision": 1, "value": "a"} and r1.revision == 1
    r2 = _exec(reg, conn, "test.write", "op1", b'{"value":"a"}')
    assert r2.replayed is True and r2.result == r1.result


def test_reuse_different_payload_conflict(conn):
    reg = _registry()
    _exec(reg, conn, "test.write", "op1", b'{"value":"a"}')
    with pytest.raises(Exception) as ei:
        _exec(reg, conn, "test.write", "op1", b'{"value":"b"}')
    assert ei.value.reason == "operation_id_reused_with_different_payload"


def test_write_requires_op_id(conn):
    reg = _registry()
    with pytest.raises(Exception) as ei:
        _exec(reg, conn, "test.write", "", b'{"value":"a"}')
    assert ei.value.reason == "missing_op_id"


def test_read_rejects_op_id(conn):
    reg = _registry()
    with pytest.raises(Exception) as ei:
        _exec(reg, conn, "test.read", "op1")
    assert ei.value.reason == "unexpected_op_id"


def test_unknown_operation(conn):
    reg = _registry()
    with pytest.raises(Exception) as ei:
        _exec(reg, conn, "nope")
    assert ei.value.reason == "unknown_operation"


def test_read_only_caller_cannot_write(conn):
    reg = _registry()
    with pytest.raises(Exception) as ei:
        _exec(reg, conn, "test.write", "op1", b'{"value":"a"}', caller=manual_caller(read_only=True))
    assert ei.value.reason == "read_only_client"


def test_assistant_without_scope_denied(conn):
    reg = _registry()
    with pytest.raises(Exception) as ei:
        _exec(reg, conn, "test.read", caller=assistant_caller(None))
    assert ei.value.reason == "missing_assistant_scope"


def test_bind_effect_identity(conn):
    reg = _registry()
    params = b'{"taskId":"t","nodeId":"n","outputIndex":2}'
    with pytest.raises(Exception) as ei:
        _exec(reg, conn, "canvas.task.bind", "wrong-key", params)
    assert ei.value.reason == "effect_identity_mismatch"
    r = _exec(reg, conn, "canvas.task.bind", "attach-node:t:n:2", params)
    assert r.result == {"bound": True}


def test_turn_context_persisted(conn):
    reg = _registry()
    _exec(reg, conn, "test.write", "op1", b'{"value":"a","canvasId":"c1"}',
          caller=external_caller(), turn_id="turn-9", turn_guard=lambda c, u, t, canvas: None)
    row = conn.execute("SELECT caller_kind, turn_id FROM agent_op_records WHERE op_id='op1'").fetchone()
    assert row[0] == "external" and row[1] == "turn-9"


def test_turn_guard_unavailable(conn):
    reg = _registry()
    with pytest.raises(Exception) as ei:
        _exec(reg, conn, "test.write", "op1", b'{"value":"a","canvasId":"c1"}', turn_id="turn-9")
    assert ei.value.reason == "turn_guard_unavailable"


def test_turn_write_requires_canvas(conn):
    reg = _registry()
    with pytest.raises(Exception) as ei:
        _exec(reg, conn, "test.write", "op1", b'{"value":"a"}', turn_id="turn-9")
    assert ei.value.reason == "missing_turn_canvas"


def test_list_filtering(conn):
    reg = _registry()
    manual = {d["id"] for d in reg.list(manual_caller())}
    assert manual == {"test.read", "test.write", "canvas.task.bind"}
    ro = {d["id"] for d in reg.list(manual_caller(read_only=True))}
    assert ro == {"test.read"}
    assert reg.list(assistant_caller(None)) == []


def test_write_aware_params_adds_operation_id(conn):
    reg = _registry()
    desc = reg.ops["test.write"].descriptor()
    assert "operationId" in desc["params"]["properties"]
    assert "operationId" in desc["params"]["required"]
    assert reg.ops["test.read"].descriptor()["replay"] == "safe"
    assert reg.ops["test.write"].descriptor()["replay"] == "unsafe"