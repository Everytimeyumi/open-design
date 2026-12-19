"""Batch 0 收尾离线行为比对：跨进程幂等重放（durable 回执）+ external.write.undo 注册 op 闸门。

非源码文本断言：文件 DB + 全新 Registry/连接模拟进程重启，验证回执 durable 重放不重复执行；
external.undo 注册 op 的 caller/opId 闸门与域撤销负例（归属/已撤销/未知字段）。
"""
import json
import sqlite3
from types import SimpleNamespace

import pytest

from opendesign_backend.domains.operations.identity import (
    APPROVAL_CALLER, CALLER_EXTERNAL, Caller, Request, external_caller, manual_caller)
from opendesign_backend.domains.operations.registry import Op, Registry
from opendesign_backend.domains.ops.external_undo import register_external_write_undo_op

DDL = ("CREATE TABLE agent_op_records (user_id text, op_id text, op text, payload_hash text, "
       "status text, result_json text, turn_id text, caller_kind text, client_id text, "
       "client_label text, created_at datetime, updated_at datetime, PRIMARY KEY (user_id, op_id))")

TS = "2026-01-01T00:00:00Z"


@pytest.fixture()
def conn():
    c = sqlite3.connect(":memory:")
    c.execute(DDL)
    yield c
    c.close()


def _write_registry():
    reg = Registry()
    reg.register(Op(id="test.write", summary="write", scope="canvas",
                    params=b'{"type":"object","properties":{"value":{"type":"string"}}}',
                    handler=lambda ctx, params: {"revision": 1, "value": json.loads(params).get("value")}))
    return reg


def _exec_write(reg, conn, op_id, params):
    req = Request(user_id="u1", op="test.write", op_id=op_id, params=params, caller=manual_caller())
    return reg.execute(req, conn, lambda c: SimpleNamespace())


def test_cross_process_replay_durable_receipt(tmp_path):
    # 进程重启后行为一致：全新 Registry + 全新连接读同一 durable DB → 回执重放，不重复执行业务。
    db = str(tmp_path / "ops.db")
    c1 = sqlite3.connect(db)
    c1.execute(DDL)
    r1 = _exec_write(_write_registry(), c1, "op-x", b'{"value":"a"}')
    assert r1.replayed is False and r1.result == {"revision": 1, "value": "a"}
    c1.close()

    c2 = sqlite3.connect(db)
    r2 = _exec_write(_write_registry(), c2, "op-x", b'{"value":"a"}')
    assert r2.replayed is True and r2.result == r1.result
    with pytest.raises(Exception) as ei:
        _exec_write(_write_registry(), c2, "op-x", b'{"value":"b"}')
    assert ei.value.reason == "operation_id_reused_with_different_payload"
    c2.close()


def _undo_registry():
    reg = Registry()
    register_external_write_undo_op(reg)
    return reg


def _ext(client_id, read_only=False):
    return Caller(kind=CALLER_EXTERNAL, read_only=read_only, client_id=client_id,
                  approval_mode=APPROVAL_CALLER)


def _exec_undo(reg, conn, params, caller, op_id=""):
    req = Request(user_id="u1", op="canvas.external.write.undo", op_id=op_id, params=params, caller=caller)
    return reg.execute(req, conn, lambda c: SimpleNamespace(conn=c))


def _seed_write(conn, client_id="extops-seed", undone=False):
    write = {"opId": "ew-live", "canvasId": "cv-1", "op": "canvas.node.create",
             "callerKind": "external", "clientId": client_id, "clientLabel": "种子客户端",
             "revisionBefore": 0, "revisionAfter": 1, "undone": undone,
             "beforeDocument": {"nodes": [], "connections": []},
             "afterDocument": {"nodes": [{"id": "n1", "type": "image"}], "connections": []},
             "changedNodeIds": ["n1"], "createdNodeIds": ["n1"], "createdAt": TS, "updatedAt": TS}
    conn.execute("INSERT INTO agent_op_records (user_id,op_id,op,payload_hash,status,result_json,"
                 "turn_id,caller_kind,client_id,client_label,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                 ("u1", "external-write:ew-live", "canvas.external.write", "cv-1",
                  "write:undone" if undone else "write:active", json.dumps(write, ensure_ascii=False),
                  "", "external", client_id, "种子客户端", TS, TS))


def test_undo_write_requires_op_id(conn):
    # 注册表写 op 幂等门先于 op handler（manual/external 同）。
    with pytest.raises(Exception) as ei:
        _exec_undo(_undo_registry(), conn, b'{"writeOpId":"ew-live"}', manual_caller())
    assert ei.value.reason == "missing_op_id"


def test_undo_readonly_forbidden(conn):
    # 只读客户端写拦截先于 opId 门。
    with pytest.raises(Exception) as ei:
        _exec_undo(_undo_registry(), conn, b'{"writeOpId":"ew-live"}', external_caller(read_only=True))
    assert ei.value.reason == "read_only_client"


def test_undo_foreign_client_denied(conn):
    # 记录归属 extops-seed，本次 ext-rw 外部客户端 → 只能撤自己的改动。
    _seed_write(conn, client_id="extops-seed")
    with pytest.raises(Exception) as ei:
        _exec_undo(_undo_registry(), conn, b'{"writeOpId":"ew-live"}', _ext("ext-rw"), op_id="undo-1")
    assert ei.value.reason == "permission_denied"


def test_undo_already_undone(conn):
    _seed_write(conn, client_id="ext-rw", undone=True)
    with pytest.raises(Exception) as ei:
        _exec_undo(_undo_registry(), conn, b'{"writeOpId":"ew-live"}', _ext("ext-rw"), op_id="undo-2")
    assert ei.value.reason == "already_undone"


def test_undo_unknown_field(conn):
    with pytest.raises(Exception) as ei:
        _exec_undo(_undo_registry(), conn, b'{"writeOpId":"ew-live","bogus":1}', _ext("ext-rw"), op_id="undo-3")
    assert ei.value.reason == "unknown_field" and ei.value.details == {"field": "bogus"}


def test_undo_missing_write_op_id(conn):
    with pytest.raises(Exception) as ei:
        _exec_undo(_undo_registry(), conn, b'{}', _ext("ext-rw"), op_id="undo-4")
    assert ei.value.reason == "invalid_params"