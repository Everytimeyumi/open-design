"""助手自动继续写路径（Python 权威）：arm/register/cancel/verify/claim 的
状态机与 CAS 语义。

直连内存 sqlite（复用 approve_order harness），绕开 HTTP loopback/host-token fixture；错误以
OperationError.reason 断言（continuation_<reason>），对应 handler skillContextFailure 映射 409/404/400。
"""
import hashlib
import json
import pathlib
import sqlite3

import pytest

from opendesign_backend.domains import workspace
from opendesign_backend.domains.assistant import continuations as cont, turns as assistant_turns
from opendesign_backend.domains.canvas import projects as canvas_projects
from opendesign_backend.domains.modelcatalog import defaults as modelcatalog_defaults
from opendesign_backend.domains.assistant_engine import assistant_sessions
from opendesign_backend.domains.operations.errors import OperationError

SCHEMA = pathlib.Path(__file__).resolve().parents[1] / "src/opendesign_backend/runtime/schema_v29.sql"
TURN = "aabbccdd11223344"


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


def _row(conn, sql, args=()):
    """raw sqlite 行转 dict（域函数用 task_reads._rows，测试里直接读列名）。"""
    cur = conn.execute(sql, args)
    cols = [d[0] for d in cur.description]
    r = cur.fetchone()
    return dict(zip(cols, r)) if r else None


def _setup(conn, session_id="durable:sess-1"):
    """建 canvas(n1 image)→当前会话→begin 源轮次并 settle→返回 (uid, session_id)。"""
    uid = _uid(conn)
    doc = {"id": "c1", "title": "T", "revision": 0,
           "nodes": [{"id": "n1", "type": "image", "metadata": {"prompt": "猫", "model": "opendesign::seedream"}}],
           "connections": []}
    canvas_projects.upsert_canvas_project(conn, uid, json.dumps(doc).encode())
    sid = assistant_sessions.create(conn, uid, "c1", session_id) or session_id
    reader = lambda c, u, cid: json.dumps(canvas_projects.get_canvas_project(c, u, cid)).encode()
    assistant_turns.begin(conn, uid, "c1", TURN, {"permission_mode": "canvas"}, reader)
    # begin 默认 open；arm 要求源轮次 effectiveState==settled，且 durable_session_id 与会话匹配。
    conn.execute("UPDATE assistant_turns SET state = ?, durable_session_id = ? WHERE turn_id = ?",
                 (assistant_turns.STATE_SETTLED, sid, TURN))
    conn.commit()
    return uid, sid


def _input(uid_sid, **over):
    uid, sid = uid_sid
    base = {"nodeIds": ["n1"], "kind": "image", "proposalId": "gp-abc", "canvasId": "c1",
            "sessionId": sid, "sourceTurnId": TURN}
    base.update(over)
    return base


def _cont_id(uid, source_turn_id, proposal_id):
    digest = hashlib.sha256((uid + "\x00" + source_turn_id + "\x00" + proposal_id).encode("utf-8"))
    return digest.hexdigest()[:48]


# ---- arm ----

def test_arm_creates_waiting_row(conn):
    uid, sid = _setup(conn)
    view = cont.arm_continuation(conn, uid, _input((uid, sid)))
    assert view["state"] == "waiting"
    assert view["id"] == _cont_id(uid, TURN, "gp-abc")
    row = _row(conn, "SELECT * FROM assistant_continuations WHERE id = ?", (view["id"],))
    assert row["scope_id"] == sid and row["state"] == "waiting" and row["request_id"] == "generation_" + view["id"]


def test_arm_invalid_reason_rejected(conn):
    uid, sid = _setup(conn)
    for bad in (_input((uid, sid), nodeIds=[]),
                _input((uid, sid), kind="text"),
                _input((uid, sid), proposalId="not-gp"),
                _input((uid, sid), nodeIds=["n%d" % i for i in range(9)])):
        with pytest.raises(OperationError) as ei:
            cont.arm_continuation(conn, uid, bad)
        assert ei.value.reason == "continuation_invalid"
        assert ei.value.http_status() == 409


def test_arm_target_changed_when_node_kind_mismatch(conn):
    uid, sid = _setup(conn)
    with pytest.raises(OperationError) as ei:
        cont.arm_continuation(conn, uid, _input((uid, sid), kind="video"))   # n1 是 image
    assert ei.value.reason == "continuation_target_changed"


def test_arm_scope_changed_when_read_only_source(conn):
    uid, sid = _setup(conn)
    conn.execute("UPDATE assistant_turns SET permission_mode = ? WHERE turn_id = ?", ("read-only", TURN))
    with pytest.raises(OperationError) as ei:
        cont.arm_continuation(conn, uid, _input((uid, sid)))
    assert ei.value.reason == "continuation_scope_changed"


def test_arm_intent_changed_when_source_invalidated(conn):
    uid, sid = _setup(conn)
    conn.execute("UPDATE assistant_turns SET continuation_invalidated = 1 WHERE turn_id = ?", (TURN,))
    with pytest.raises(OperationError) as ei:
        cont.arm_continuation(conn, uid, _input((uid, sid)))
    assert ei.value.reason == "continuation_intent_changed"


def test_arm_idempotent_replay_and_conflict(conn):
    uid, sid = _setup(conn)
    first = cont.arm_continuation(conn, uid, _input((uid, sid)))
    replay = cont.arm_continuation(conn, uid, _input((uid, sid)))   # 同参回放
    assert replay["id"] == first["id"]
    with pytest.raises(OperationError) as ei:                        # 不同节点集 → conflict
        cont.arm_continuation(conn, uid, _input((uid, sid), nodeIds=["n1", "ghost"]))


def test_arm_scope_changed_when_session_not_current(conn):
    uid, sid = _setup(conn)
    other = assistant_sessions.create(conn, uid, "c1", "durable:sess-2") or "durable:sess-2"
    conn.execute("UPDATE assistant_sessions SET current = 0 WHERE session_id = ?", (sid,))
    with pytest.raises(OperationError) as ei:
        cont.arm_continuation(conn, uid, _input((uid, sid)))
    assert ei.value.reason == "continuation_scope_changed"


# ---- register_manifest ----

def _armed(conn, uid, sid):
    return cont.arm_continuation(conn, uid, _input((uid, sid)))


def test_register_manifest_waits_on_empty_submissions(conn):
    uid, sid = _setup(conn)
    v = _armed(conn, uid, sid)
    with pytest.raises(OperationError) as ei:
        cont.register_manifest(conn, uid, v["id"], {"sourceNodeId": "n1", "submissions": []})
    assert ei.value.reason == "continuation_invalid"


def test_register_manifest_operation_id_shape(conn):
    uid, sid = _setup(conn)
    v = _armed(conn, uid, sid)
    manifest = {"sourceNodeId": "n1", "submissions": [{"operationId": "wrong", "outputNodeIds": ["out1"]}]}
    with pytest.raises(OperationError) as ei:
        cont.register_manifest(conn, uid, v["id"], manifest)
    assert ei.value.reason == "continuation_invalid"


def test_register_manifest_success_and_replay(conn):
    uid, sid = _setup(conn)
    v = _armed(conn, uid, sid)
    prefix = "proposal:gp-abc:n1"
    manifest = {"sourceNodeId": "n1", "submissions": [{"operationId": prefix, "outputNodeIds": ["out1"]}]}
    cont.register_manifest(conn, uid, v["id"], manifest)          # 首次写入
    cont.register_manifest(conn, uid, v["id"], manifest)          # DeepEqual 幂等回放不报错
    row = _row(conn, "SELECT manifest_json FROM assistant_continuations WHERE id = ?", (v["id"],))
    assert json.loads(row["manifest_json"])["n1"]["submissions"][0]["operationId"] == prefix


def test_register_manifest_divergent_replay_conflicts(conn):
    uid, sid = _setup(conn)
    v = _armed(conn, uid, sid)
    prefix = "proposal:gp-abc:n1"
    cont.register_manifest(conn, uid, v["id"], {"sourceNodeId": "n1",
                                                "submissions": [{"operationId": prefix, "outputNodeIds": ["out1"]}]})
    with pytest.raises(OperationError) as ei:                     # 同 source 不同输出 → conflict
        cont.register_manifest(conn, uid, v["id"], {"sourceNodeId": "n1",
                                                    "submissions": [{"operationId": prefix, "outputNodeIds": ["out2"]}]})
    assert ei.value.reason == "continuation_conflict"


# ---- cancel ----

def test_cancel_fences_source_and_cancels_waiting(conn):
    uid, sid = _setup(conn)
    v = _armed(conn, uid, sid)
    cont.cancel_continuations(conn, uid, "c1", sid, False)
    assert conn.execute("SELECT state FROM assistant_continuations WHERE id = ?", (v["id"],)).fetchone()[0] == "cancelled"
    # 源轮次被围栏：延迟 arm 复活旧计划会 intent_changed。
    with pytest.raises(OperationError) as ei:
        cont.arm_continuation(conn, uid, _input((uid, sid), proposalId="gp-new"))
    assert ei.value.reason == "continuation_intent_changed"


def test_cancel_requires_ids(conn):
    uid, sid = _setup(conn)
    with pytest.raises(OperationError) as ei:
        cont.cancel_continuations(conn, uid, "", sid, False)
    assert ei.value.http_status() == 400


def test_cancel_then_arm_same_id_returns_cancelled(conn):
    uid, sid = _setup(conn)
    v = _armed(conn, uid, sid)
    cont.cancel_continuations(conn, uid, "c1", sid, False)
    # 复位围栏让 arm 走到已存在行分支（模拟 cancel 后同 id 再 arm）。
    conn.execute("UPDATE assistant_turns SET continuation_invalidated = 0 WHERE turn_id = ?", (TURN,))
    with pytest.raises(OperationError) as ei:
        cont.arm_continuation(conn, uid, _input((uid, sid)))
    assert ei.value.reason == "continuation_cancelled"


# ---- check_proposal_runnable ----

def test_check_proposal_runnable_gates(conn):
    uid, sid = _setup(conn)
    _armed(conn, uid, sid)
    cont.check_proposal_runnable(conn, uid, TURN, "c1")          # 正常通过无异常
    conn.execute("UPDATE assistant_turns SET undone = 1 WHERE turn_id = ?", (TURN,))
    with pytest.raises(OperationError) as ei:
        cont.check_proposal_runnable(conn, uid, TURN, "c1")
    assert ei.value.reason == "turn_undone"


# ---- verify ----

def test_verify_wrong_state_cancelled(conn):
    uid, sid = _setup(conn)
    v = _armed(conn, uid, sid)                                    # waiting，非 claimed/running
    with pytest.raises(OperationError) as ei:
        cont.verify_continuation(conn, uid, v["id"], v["id"], sid)
    assert ei.value.reason == "continuation_cancelled"


def test_verify_not_found(conn):
    uid, sid = _setup(conn)
    _armed(conn, uid, sid)
    with pytest.raises(OperationError) as ei:
        cont.verify_continuation(conn, uid, "nope-id", "nope-turn", sid)
    assert ei.value.reason == "not_found"


# ---- claim ----

def test_claim_waiting_raises_waiting(conn):
    uid, sid = _setup(conn)
    v = _armed(conn, uid, sid)                                    # 无 manifest → results waiting
    with pytest.raises(OperationError) as ei:
        cont.claim_continuation(conn, uid, v["id"])
    assert ei.value.reason == "continuation_waiting"


def _resume_fixture(conn, *, second_state="failed"):
    uid, sid = _setup(conn)
    conn.execute("INSERT INTO resources (id,user_id,kind,status,provider,mime_type,size,created_at,updated_at) "
                 "VALUES (?,?,?,?,?,?,?,?,?)", ("r1", uid, "image", "ready", "local", "image/png", 10, "now", "now"))
    nodes = []
    for node_id, task_id in (("n1", "task-ready"), ("n2", "task-other")):
        nodes.append({"id": node_id, "type": "image", "metadata": {
            "prompt": "private prompt", "taskId": task_id, "status": "success",
            "storageKey": "resource:r1" if node_id == "n1" else "",
            "resourceReloadAvailable": False,
        }})
    conn.execute("UPDATE canvas_projects SET payload_json=?, revision=revision+1 WHERE id='c1' AND user_id=?",
                 (json.dumps({"id": "c1", "title": "resume", "revision": 0,
                              "nodes": nodes, "connections": []}), uid))
    view = cont.arm_continuation(conn, uid, _input(
        (uid, sid), proposalId="prop-resume", nodeIds=["n1", "n2"]))
    for node_id, task_id, state in (("n1", "task-ready", "succeeded"),
                                    ("n2", "task-other", second_state)):
        operation_id = f"proposal:prop-resume:{node_id}"
        metadata = {"nodeId": node_id, "sourceNodeId": node_id,
                    "outputNodeIds": [node_id], "clientOperationId": operation_id,
                    "privateCredential": "must-not-leak"}
        conn.execute(
            "INSERT INTO tasks (id,user_id,project_id,client_operation_id,type,status,stage,prompt,"
            "input_json,error,recovery_outcome,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (task_id, uid, "c1", operation_id, "canvas_image", state, "done", "private prompt",
             json.dumps({"metadata": metadata}), "failed" if state == "failed" else "",
             "no_result" if state == "failed" else "", "now", "now"))
        cont.register_manifest(conn, uid, view["id"], {
            "sourceNodeId": node_id,
            "submissions": [{"operationId": operation_id, "outputNodeIds": [node_id]}],
        })
    conn.execute("INSERT INTO results (id,user_id,task_id,kind,payload,created_at) VALUES (?,?,?,?,?,?)",
                 ("result-ready", uid, "task-ready", "generation_output", json.dumps({
                     "outputIndex": 0, "resourceId": "r1", "mediaType": "image",
                     "targetBinding": {"nodeId": "n1"},
                 }), "now"))
    if second_state == "succeeded":
        conn.execute("INSERT INTO resources (id,user_id,kind,status,provider,mime_type,size,created_at,updated_at) "
                     "VALUES (?,?,?,?,?,?,?,?,?)", ("r2", uid, "image", "ready", "local", "image/png", 10, "now", "now"))
        conn.execute("INSERT INTO results (id,user_id,task_id,kind,payload,created_at) VALUES (?,?,?,?,?,?)",
                     ("result-other", uid, "task-other", "generation_output", json.dumps({
                         "outputIndex": 0, "resourceId": "r2", "mediaType": "image",
                         "targetBinding": {"nodeId": "n2"},
                     }), "now"))
        conn.execute("UPDATE canvas_projects SET payload_json=? WHERE id='c1' AND user_id=?",
                     (json.dumps({"id": "c1", "revision": 0, "nodes": [
                         {"id": "n1", "type": "image", "metadata": {
                             "taskId": "task-ready", "status": "success", "storageKey": "resource:r1",
                             "resourceReloadAvailable": False}},
                         {"id": "n2", "type": "image", "metadata": {
                             "taskId": "task-other", "status": "success", "storageKey": "resource:r2",
                             "resourceReloadAvailable": False}},
                     ], "connections": []}), uid))
    conn.commit()
    call = {"id": "tool-call-original", "name": "canvas.generation.submit",
            "input": json.dumps({"proposalId": "prop-resume", "canvasId": "c1", "nodeIds": ["n1", "n2"]})}
    return uid, sid, view, call


def test_resume_success_contains_only_whitelisted_ready_resource_facts(conn):
    uid, sid, _view, call = _resume_fixture(conn, second_state="succeeded")

    results, reason = cont.build_resume_results(conn, uid, [call], "c1", sid)

    assert reason is None
    assert results[0]["id"] == "tool-call-original" and results[0]["state"] == "success"
    payload = json.loads(results[0]["output"])
    assert payload["status"] == "succeeded"
    assert payload["taskIds"] == ["task-other", "task-ready"]
    assert payload["submissions"] == [
        {"taskId": "task-ready", "nodeIds": ["n1"], "state": "ready", "nodeId": "n1",
         "resources": [{"nodeId": "n1", "resourceId": "r1", "mediaType": "image"}]},
        {"taskId": "task-other", "nodeIds": ["n2"], "state": "ready", "nodeId": "n2",
         "resources": [{"nodeId": "n2", "resourceId": "r2", "mediaType": "image"}]},
    ]
    assert "privateCredential" not in results[0]["output"]
    assert "private prompt" not in results[0]["output"]


def test_resume_error_keeps_success_and_failure_without_rebuying(conn):
    uid, sid, view, call = _resume_fixture(conn)
    before = _row(conn, "SELECT task_ids_json FROM assistant_continuations WHERE id=?", (view["id"],))

    results, reason = cont.build_resume_results(conn, uid, [call], "c1", sid)

    assert reason is None
    assert results[0]["state"] == "error"
    payload = json.loads(results[0]["output"])
    assert payload["status"] == "failed"
    assert [item["state"] for item in payload["submissions"]] == ["ready", "failed"]
    assert payload["submissions"][0]["resources"][0]["resourceId"] == "r1"
    assert "resources" not in payload["submissions"][1]
    assert conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == 2
    assert _row(conn, "SELECT task_ids_json FROM assistant_continuations WHERE id=?",
                (view["id"],)) == before


def test_resume_target_change_returns_error_and_preserves_success(conn):
    uid, sid, view, call = _resume_fixture(conn, second_state="succeeded")
    document = canvas_projects.get_canvas_project(conn, uid, "c1")
    document["nodes"][1]["metadata"]["taskId"] = "replacement-task"
    conn.execute("UPDATE canvas_projects SET payload_json=?, revision=revision+1 WHERE id='c1' AND user_id=?",
                 (json.dumps(document), uid))

    results, reason = cont.build_resume_results(conn, uid, [call], "c1", sid)

    assert reason is None
    assert results[0]["state"] == "error"
    payload = json.loads(results[0]["output"])
    assert [item["state"] for item in payload["submissions"]] == ["ready", "target_changed"]
    assert payload["submissions"][0]["resources"][0]["resourceId"] == "r1"
    assert "resources" not in payload["submissions"][1]
    assert conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == 2
    assert _row(conn, "SELECT state FROM assistant_continuations WHERE id=?", (view["id"],))["state"] == "waiting"


def test_resume_waits_for_ui_to_persist_new_task_bindings(conn):
    from datetime import datetime, timezone, timedelta

    uid, sid, _, call = _resume_fixture(conn, second_state="succeeded")
    canvas = canvas_projects.get_canvas_project(conn, uid, "c1")
    original = json.dumps(canvas)
    now = datetime.now(timezone.utc)
    conn.execute("UPDATE tasks SET created_at=? WHERE user_id=?", (now.isoformat(), uid))

    def save():
        conn.execute("UPDATE canvas_projects SET payload_json=? WHERE id='c1' AND user_id=?",
                     (json.dumps(canvas), uid))

    for node in canvas["nodes"]:
        node["metadata"] = {}
    save()
    assert cont.build_resume_results(conn, uid, [call], "c1", sid) == ([], "waiting")
    canvas["nodes"][0] = json.loads(original)["nodes"][0]
    save()
    assert cont.build_resume_results(conn, uid, [call], "c1", sid) == ([], "waiting")
    conn.execute("UPDATE tasks SET created_at=? WHERE user_id=?", ((now - timedelta(minutes=2)).isoformat(), uid))
    assert cont.build_resume_results(conn, uid, [call], "c1", sid)[0][0]["state"] == "error"
    conn.execute("UPDATE tasks SET created_at=? WHERE user_id=?", (now.isoformat(), uid))
    canvas["nodes"][1]["metadata"]["taskId"] = "different"
    save()
    assert cont.build_resume_results(conn, uid, [call], "c1", sid)[0][0]["state"] == "error"
    canvas["nodes"].pop()
    save()
    assert cont.build_resume_results(conn, uid, [call], "c1", sid)[0][0]["state"] == "error"
    conn.execute("UPDATE canvas_projects SET payload_json=? WHERE id='c1' AND user_id=?", (original, uid))
    assert cont.build_resume_results(conn, uid, [call], "c1", sid)[0][0]["state"] == "success"
