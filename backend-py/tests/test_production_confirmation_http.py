"""Production confirmation HTTP contract using the real endpoint and domain SQL."""
import copy
import importlib.util
import json
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from opendesign_backend.api import app as app_module
from opendesign_backend.config import Config
from opendesign_backend.domains.assistant import turns as assistant_turns
from opendesign_backend.domains.canvas import projects as canvas_projects
from opendesign_backend.domains.generation import order_store as generation_order_store, propose as generation_propose, submit as generation_submit
from opendesign_backend.runtime import credentials, schema


_TESTS_ROOT = Path(__file__).resolve().parent


def _load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


_B9 = _load_module("_production_b9_setup", _TESTS_ROOT / "agentscope" / "test_b9_generation_submit.py")


def _owner_token(data_dir):
    return credentials.ensure_owner_token(str(data_dir))


def _park_submit(conn, session_id, uid, proposal):
    """写入一条停泊中的 canvas.generation.submit 记录。

    真实流程里导演单人回合的 external 提交会停泊等待 owner 确认，只有存在这条停泊
    记录，owner 确认后才有可等的外部结果可武装续跑；仅提出方案（propose）的回合
    不写停泊记录，因此不会产生孤儿 continuation。
    """
    conn.execute(
        "INSERT OR REPLACE INTO assistant_agent_states "
        "(session_id, user_id, state_json, reply_id, parked_tool_calls_json, updated_at) "
        "VALUES (?, ?, ?, ?, ?, datetime('now'))",
        (session_id, uid, "{}", "", json.dumps([{
            "id": "call-parked-submit",
            "name": "canvas.generation.submit",
            "input": json.dumps({"canvasId": proposal.get("canvasId") or "c1",
                                 "proposalId": proposal["proposalId"],
                                 "nodeIds": proposal["nodeIds"]}),
        }])),
    )
    conn.commit()


@pytest.fixture()
def production(monkeypatch, tmp_path):
    # Reuse B9's managed model configuration and proposal setup, but run the HTTP
    # endpoint against an isolated in-memory database and temporary data-dir.
    _B9.managed_environment.__wrapped__(monkeypatch, tmp_path)
    monkeypatch.delenv("OPENDESIGN_AGENT_HOST_TOKEN", raising=False)
    data_dir = str(tmp_path)
    conn = sqlite3.connect(":memory:", check_same_thread=False)
    conn.row_factory = sqlite3.Row
    schema.create_fresh(conn, app_module.DDL_PATH)
    schema.apply_agent_schema(conn, app_module.DDL_PATH)
    monkeypatch.setattr(app_module.schema, "open_workspace_db", lambda *_args: conn)
    try:
        app = app_module.create_app(Config().with_defaults(), data_dir)
        with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 12345),
                        raise_server_exceptions=False) as client:
            owner = _owner_token(data_dir)
            issued = client.post("/api/assistant/ui-session", headers={"X-Opendesign-Owner": owner})
            assert issued.status_code == 200, issued.text
            headers = {"X-Opendesign-Ui-Session": issued.json()["data"]["token"]}

            uid, proposal = _B9._setup(conn)
            created = client.post("/api/assistant/sessions", headers=headers, json={"canvasId": "c1"})
            assert created.status_code == 200, created.text
            session_id = created.json()["data"]["sessionId"]
            assert session_id.startswith("durable:")
            conn.execute(
                "UPDATE assistant_turns SET durable_session_id = ?, state = ? WHERE turn_id = ?",
                (session_id, assistant_turns.STATE_SETTLED, _B9.TURN),
            )
            conn.commit()
            # 真实流程里导演单人回合的 external 提交会停泊等待 owner 确认，
            # owner 确认后才有可等的外部结果可武装续跑；夹具补上同形状的停泊记录。
            _park_submit(conn, session_id, uid, proposal)
            payload = {
                "canvasId": "c1",
                "targets": proposal["targets"],
                "kind": proposal["kind"],
                "nodeIds": proposal["nodeIds"],
                "sessionId": session_id,
                "continuePlan": True,
            }
            yield SimpleNamespace(
                client=client, conn=conn, data_dir=Path(data_dir), headers=headers,
                uid=uid, proposal=proposal, session_id=session_id, payload=payload,
                path=f"/api/assistant/turns/{_B9.TURN}/proposals/{proposal['proposalId']}/production",
            )
    finally:
        conn.close()


def _post(production, *, body=None, turn=None, headers=None):
    return production.client.post(
        production.path if turn is None else
        f"/api/assistant/turns/{turn}/proposals/{production.proposal['proposalId']}/production",
        headers=headers or production.headers,
        json=production.payload if body is None else body,
    )


def _task_count(production):
    return production.conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0]


def _order(production):
    return generation_order_store.lookup_generation_order(
        production.conn, production.uid, production.proposal["proposalId"])


@pytest.mark.parametrize("credential", ["client", "host_token"])
def test_agent_credentials_cannot_approve(production, credential):
    headers = dict(production.headers)
    if credential == "client":
        headers["X-Opendesign-Client"] = "some-client"
    else:
        (production.data_dir / "agent_host_token").write_text("host-secret")
        headers["X-Opendesign-Agent-Token"] = "host-secret"

    response = _post(production, headers=headers)

    assert response.status_code == 403, response.text
    expected_reason = "external_business_forbidden" if credential == "client" else "agent_token_cannot_approve"
    assert response.json()["reason"] == expected_reason
    assert _task_count(production) == 0
    assert _order(production)["status"] == generation_order_store.STATUS_PENDING


def test_continue_plan_requires_session_id(production):
    body = copy.deepcopy(production.payload)
    body.pop("sessionId")

    response = _post(production, body=body)

    assert response.status_code in (400, 422), response.text
    assert _task_count(production) == 0
    assert _order(production)["status"] == generation_order_store.STATUS_PENDING


@pytest.mark.parametrize(("field", "value"), [
    ("continuePlan", "false"),
    ("nodeIds", "n1"),
    ("targets", {}),
    ("kind", 1),
    ("sessionId", False),
])
def test_production_rejects_non_boolean_and_non_list_fields(production, field, value):
    body = copy.deepcopy(production.payload)
    body[field] = value

    response = _post(production, body=body)

    assert response.status_code == 400, response.text
    assert _task_count(production) == 0
    assert _order(production)["status"] == generation_order_store.STATUS_PENDING


@pytest.mark.parametrize("mutation", ["canvas", "turn", "kind", "node_subset", "targets"])
def test_changed_production_scope_is_rejected(production, mutation):
    body = copy.deepcopy(production.payload)
    turn = None
    expected_status = 412
    if mutation == "canvas":
        canvas_projects.upsert_canvas_project(
            production.conn, production.uid,
            json.dumps({"id": "c2", "title": "other", "revision": 0, "nodes": [], "connections": []}).encode(),
        )
        body["canvasId"] = "c2"
        expected_status = 404
    elif mutation == "turn":
        turn = "ffffffffffffffff"
        expected_status = 404
    elif mutation == "kind":
        body["kind"] = "video"
    elif mutation == "node_subset":
        body["nodeIds"] = []
    else:
        body["targets"][0]["prompt"] = "tampered prompt"

    response = _post(production, body=body, turn=turn)

    assert response.status_code == expected_status, response.text
    assert _task_count(production) == 0
    assert _order(production)["status"] == generation_order_store.STATUS_PENDING


def test_wrong_durable_session_is_rejected(production):
    created = production.client.post(
        "/api/assistant/sessions", headers=production.headers, json={"canvasId": "c1"})
    assert created.status_code == 200, created.text
    body = copy.deepcopy(production.payload)
    body["sessionId"] = created.json()["data"]["sessionId"]
    assert body["sessionId"] != production.session_id

    response = _post(production, body=body)

    assert response.status_code == 412, response.text
    assert response.json()["reason"] == "production_changed"
    assert _task_count(production) == 0
    assert _order(production)["status"] == generation_order_store.STATUS_PENDING


def test_correct_request_submits_task_and_continuation(production):
    response = _post(production)

    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert len(data["taskIds"]) == 1
    assert data["continuationId"]
    assert data["order"]["status"] == generation_order_store.STATUS_SUBMITTED
    assert data["order"]["taskIds"] == data["taskIds"]
    assert data["order"]["continuationId"] == data["continuationId"]
    assert _task_count(production) == 1

    task_id = data["taskIds"][0]
    row = production.conn.execute(
        "SELECT project_id, client_operation_id, input_json FROM tasks WHERE id = ?", (task_id,)).fetchone()
    assert row is not None
    operation_id = f"proposal:{production.proposal['proposalId']}:n1"
    assert row["project_id"] == "c1"
    assert row["client_operation_id"] == operation_id
    metadata = json.loads(row["input_json"])["metadata"]
    assert metadata["clientOperationId"] == operation_id
    assert metadata["source"] == "assistant-production"

    continuation = production.conn.execute(
        "SELECT session_id, source_turn_id, proposal_id, task_ids_json, manifest_json, state "
        "FROM assistant_continuations WHERE id = ?", (data["continuationId"],)).fetchone()
    assert continuation is not None
    assert continuation["session_id"] == production.session_id
    assert continuation["source_turn_id"] == _B9.TURN
    assert continuation["proposal_id"] == production.proposal["proposalId"]
    assert json.loads(continuation["task_ids_json"]) == data["taskIds"]
    assert json.loads(continuation["manifest_json"])["n1"]["submissions"] == [
        {"operationId": operation_id, "outputNodeIds": ["n1"]}]
    assert continuation["state"] == "waiting"


def test_propose_only_confirmation_does_not_arm_continuation(production):
    """仅提出方案（没有停泊的 external 提交）时，owner 确认不得武装续跑。

    自定义助手/团队领导只会提出方案，没有可等的外部提交结果；
    若仍武装 continuation 就会出现没有结果可等的孤儿续跑。
    """
    production.conn.execute(
        "UPDATE assistant_agent_states SET parked_tool_calls_json = ? WHERE session_id = ?",
        (json.dumps([]), production.session_id),
    )
    production.conn.commit()

    response = _post(production)

    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert len(data["taskIds"]) == 1
    assert data["continuationId"] == ""
    assert production.conn.execute("SELECT COUNT(*) FROM assistant_continuations").fetchone()[0] == 0


def test_reordered_targets_keep_task_ids_in_approved_node_order(production):
    current = canvas_projects.get_canvas_project(production.conn, production.uid, "c1")
    doc = {"id": "c1", "title": "T", "revision": current["revision"],
           "nodes": [
               {"id": "n1", "type": "image", "metadata": {"prompt": "猫", "model": "opendesign::seedream"}},
               {"id": "n2", "type": "image", "metadata": {"prompt": "狗", "model": "opendesign::seedream"}},
           ], "connections": []}
    canvas_projects.upsert_canvas_project(production.conn, production.uid, json.dumps(doc).encode())
    snapshot = {"imageModel": "opendesign::seedream", "revision": 1,
                "channels": [{"id": "opendesign", "enabled": True, "models": ["seedream"], "modelAliases": {},
                              "modelProfiles": [{"model": "seedream", "capability": "image"}]}]}
    proposal = generation_propose.propose_generation(
        production.conn, production.uid, "c1", {"kind": "image", "nodeIds": ["n1", "n2"]},
        snapshot, lambda _key: None, caller_kind="assistant", turn_id=_B9.TURN)
    # 这张单同样来自停泊等待确认的 external 提交，节点顺序被用户调换后确认。
    _park_submit(production.conn, production.session_id, production.uid, proposal)
    body = {
        "canvasId": "c1",
        "targets": list(reversed(proposal["targets"])),
        "kind": proposal["kind"],
        "nodeIds": list(reversed(proposal["nodeIds"])),
        "sessionId": production.session_id,
        "continuePlan": True,
    }
    path = f"/api/assistant/turns/{_B9.TURN}/proposals/{proposal['proposalId']}/production"

    response = production.client.post(path, headers=production.headers, json=body)

    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert len(data["taskIds"]) == 2
    task_nodes = []
    for task_id in data["taskIds"]:
        row = production.conn.execute("SELECT input_json FROM tasks WHERE id=?", (task_id,)).fetchone()
        task_nodes.append(json.loads(row["input_json"])["metadata"]["nodeId"])
    assert task_nodes == ["n1", "n2"]
    assert data["order"]["taskIds"] == data["taskIds"]
    continuation = production.conn.execute(
        "SELECT task_ids_json FROM assistant_continuations WHERE id=?", (data["continuationId"],)).fetchone()
    assert set(json.loads(continuation["task_ids_json"])) == set(data["taskIds"])

    retry = production.client.post(path, headers=production.headers, json=body)
    assert retry.status_code == 200, retry.text
    assert retry.json()["data"]["taskIds"] == data["taskIds"]
    assert _task_count(production) == 2


def test_submitted_retry_is_idempotent(production):
    first = _post(production)
    assert first.status_code == 200, first.text
    first_data = first.json()["data"]
    task_count = _task_count(production)

    second = _post(production)

    assert second.status_code == 200, second.text
    second_data = second.json()["data"]
    assert second_data["taskIds"] == first_data["taskIds"]
    assert second_data["continuationId"] == first_data["continuationId"]
    assert _task_count(production) == task_count == 1


def test_submitted_retry_rejects_other_session_without_new_task(production):
    first = _post(production)
    assert first.status_code == 200, first.text
    task_ids = first.json()["data"]["taskIds"]
    created = production.client.post(
        "/api/assistant/sessions", headers=production.headers, json={"canvasId": "c1"})
    assert created.status_code == 200, created.text
    body = copy.deepcopy(production.payload)
    body["sessionId"] = created.json()["data"]["sessionId"]

    response = _post(production, body=body)

    assert response.status_code == 412, response.text
    assert response.json()["reason"] == "production_changed"
    assert _task_count(production) == 1
    assert _order(production)["taskIds"] == task_ids


def test_submitted_retry_repairs_missing_continuation_without_new_task(production):
    # A submitted order without continuationId models a crash after task commit
    # but before continuation arming. The retry must repair only the continuation.
    initial_body = copy.deepcopy(production.payload)
    initial_body["continuePlan"] = False
    first = _post(production, body=initial_body)
    assert first.status_code == 200, first.text
    first_data = first.json()["data"]
    assert first_data["order"]["status"] == generation_order_store.STATUS_SUBMITTED
    assert first_data["continuationId"] == ""
    assert _task_count(production) == 1

    repaired = _post(production)

    assert repaired.status_code == 200, repaired.text
    repaired_data = repaired.json()["data"]
    assert repaired_data["taskIds"] == first_data["taskIds"]
    assert repaired_data["continuationId"]
    assert repaired_data["order"]["continuationId"] == repaired_data["continuationId"]
    assert _task_count(production) == 1
    continuation = production.conn.execute(
        "SELECT task_ids_json FROM assistant_continuations WHERE id = ?",
        (repaired_data["continuationId"],)).fetchone()
    assert continuation is not None
    assert json.loads(continuation["task_ids_json"]) == first_data["taskIds"]


def test_submitted_retry_repairs_existing_continuation_id_with_missing_row(production):
    first = _post(production)
    assert first.status_code == 200, first.text
    first_data = first.json()["data"]
    production.conn.execute("DELETE FROM assistant_continuations WHERE id=?",
                            (first_data["continuationId"],))
    production.conn.commit()

    repaired = _post(production)

    assert repaired.status_code == 200, repaired.text
    repaired_data = repaired.json()["data"]
    assert repaired_data["taskIds"] == first_data["taskIds"]
    assert repaired_data["continuationId"] == first_data["continuationId"]
    assert _task_count(production) == 1
    row = production.conn.execute(
        "SELECT state, task_ids_json, manifest_json FROM assistant_continuations WHERE id=?",
        (first_data["continuationId"],)).fetchone()
    assert row is not None and row["state"] == "waiting"
    assert json.loads(row["task_ids_json"]) == first_data["taskIds"]
    assert json.loads(row["manifest_json"])["n1"]["submissions"][0]["outputNodeIds"] == ["n1"]


def test_continuation_failure_rolls_back_task_order_and_authorization(production, monkeypatch):
    before_authorization = production.conn.execute(
        "SELECT generation_authorization_json FROM assistant_turns WHERE turn_id=?", (_B9.TURN,)).fetchone()[0]

    def fail_continuation(*_args):
        raise RuntimeError("injected continuation failure")

    monkeypatch.setattr(generation_submit, "_ensure_production_continuation", fail_continuation)

    response = _post(production)

    assert response.status_code == 500, response.text
    assert _task_count(production) == 0
    assert _order(production)["status"] == generation_order_store.STATUS_PENDING
    assert production.conn.execute("SELECT COUNT(*) FROM assistant_continuations").fetchone()[0] == 0
    after_authorization = production.conn.execute(
        "SELECT generation_authorization_json FROM assistant_turns WHERE turn_id=?", (_B9.TURN,)).fetchone()[0]
    assert after_authorization == before_authorization


def test_lost_http_response_retry_does_not_repurchase(production, monkeypatch):
    real = generation_submit.confirm_and_submit_production
    calls = []

    def commit_then_drop_response(*args, **kwargs):
        calls.append(True)
        outcome = real(*args, **kwargs)
        if len(calls) == 1:
            raise RuntimeError("injected lost response")
        return outcome

    monkeypatch.setattr(generation_submit, "confirm_and_submit_production", commit_then_drop_response)

    lost = _post(production)

    assert lost.status_code == 500, lost.text
    assert _task_count(production) == 1
    assert _order(production)["status"] == generation_order_store.STATUS_SUBMITTED
    retry = _post(production)
    assert retry.status_code == 200, retry.text
    assert len(calls) == 2
    assert _task_count(production) == 1
    assert retry.json()["data"]["taskIds"] == _order(production)["taskIds"]
    assert retry.json()["data"]["continuationId"]

