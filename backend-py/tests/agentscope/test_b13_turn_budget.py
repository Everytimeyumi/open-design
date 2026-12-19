"""B13 单轮/总预算比对。

计数按 turnId 落盘、先记账再发请求：崩溃或重启都不给这一轮重新灌满额度；
拒绝的原因字符串逐字冻结（前端与历史投影都按 reason 分支）。
"""
import hashlib
import json
import pathlib
import sqlite3
from typing import Any

import pytest
from pydantic import BaseModel, SecretStr

from agentscope.credential import OpenAICredential
from agentscope.formatter import OpenAIChatFormatter
from agentscope.message import TextBlock, ToolCallBlock
from agentscope.model import ChatModelBase, ChatResponse

from opendesign_backend.domains.canvas import projects as canvas_projects
from opendesign_backend.domains import workspace
from opendesign_backend.domains.assistant_engine import assistant_chat
from opendesign_backend.domains.assistant_engine import turn_budget as tb
from opendesign_backend.domains.assistant_engine.agentscope_adapter import BudgetedChatModel

SCHEMA = pathlib.Path(__file__).resolve().parents[2] / "src/opendesign_backend/runtime/schema_v29.sql"


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for key in (tb.REQUESTS_ENV, tb.TOOL_STEPS_ENV, tb.TOTAL_ENV):
        monkeypatch.delenv(key, raising=False)


def test_default_limits():
    # 文本/视觉模型调用不计量，只有工具步保留 40 的安全阀。
    assert tb.turn_limits() == (0, 40)


def test_env_limits(monkeypatch):
    monkeypatch.setenv(tb.REQUESTS_ENV, "3")
    monkeypatch.setenv(tb.TOOL_STEPS_ENV, "5")
    assert tb.turn_limits() == (3, 5)


def test_zero_and_invalid_mean_unlimited(monkeypatch):
    monkeypatch.setenv(tb.REQUESTS_ENV, "0")
    monkeypatch.setenv(tb.TOOL_STEPS_ENV, "abc")
    assert tb.turn_limits() == (0, 0)


def test_turn_budget_persists_by_turn_id(tmp_path):
    budget = tb.TurnBudget(tmp_path / "b", "durable:s1", "turn-a", max_requests=2, max_tool_steps=2)
    budget.spend_request()
    budget.spend_tool_step()
    file = tmp_path / "b" / (hashlib.sha256(b"turn-a").hexdigest() + ".json")
    assert json.loads(file.read_text()) == {"version": 1, "sessionId": "durable:s1", "turnId": "turn-a",
                                            "requests": 1, "toolSteps": 1}


def test_turn_budget_exhaustion_reason_and_message(tmp_path):
    budget = tb.TurnBudget(tmp_path / "b", "s", "t", max_requests=1)
    budget.spend_request()
    with pytest.raises(tb.BudgetError) as err:
        budget.spend_request()
    assert err.value.reason == "turn_request_budget_exhausted"
    assert err.value.message == "这一轮的模型请求达到上限（1），已停止继续调用；下一轮会重新计数"


def test_exhaustion_survives_reopen(tmp_path):
    first = tb.TurnBudget(tmp_path / "b", "s", "t", max_requests=1)
    first.spend_request()
    reopened = tb.TurnBudget(tmp_path / "b", "s", "t", max_requests=1)
    assert reopened.requests == 1
    with pytest.raises(tb.BudgetError) as err:
        reopened.spend_request()
    assert err.value.reason == "turn_request_budget_exhausted"


def test_tool_step_budget_reason(tmp_path):
    budget = tb.TurnBudget(tmp_path / "b", "s", "t", max_tool_steps=1)
    budget.spend_tool_step()
    with pytest.raises(tb.BudgetError) as err:
        budget.spend_tool_step()
    assert err.value.reason == "turn_tool_step_budget_exhausted"


def test_foreign_session_is_corrupt(tmp_path):
    tb.TurnBudget(tmp_path / "b", "s1", "t", max_requests=1).spend_request()
    with pytest.raises(tb.BudgetError) as err:
        tb.TurnBudget(tmp_path / "b", "s2", "t")
    assert err.value.reason == "durable_budget_corrupt"


def test_corrupt_file_is_not_reset(tmp_path):
    directory = tmp_path / "b"
    directory.mkdir()
    (directory / (hashlib.sha256(b"t").hexdigest() + ".json")).write_text("{not json")
    with pytest.raises(tb.BudgetError) as err:
        tb.TurnBudget(directory, "s", "t")
    assert err.value.reason == "durable_budget_corrupt"


def test_unlimited_turn_budget_never_denies(tmp_path):
    budget = tb.TurnBudget(tmp_path / "b", "s", "t")
    for _ in range(50):
        budget.spend_request()
        budget.spend_tool_step()
    # 两层 limit=0：全部放行且完全不记账、不落盘（默认策略：文本调用不计量）。
    assert budget.requests == 0 and budget.tool_steps == 0
    assert not budget.file.exists()


def test_lifetime_budget_disabled_by_default(tmp_path):
    file = tmp_path / "total.json"
    total = tb.LifetimeBudget(file, 0)
    total.reserve()
    assert not file.exists()


def test_lifetime_budget_exhaustion(tmp_path):
    file = tmp_path / "total.json"
    total = tb.LifetimeBudget(file, 2)
    total.reserve()
    total.reserve()
    with pytest.raises(tb.BudgetError) as err:
        total.reserve()
    assert err.value.reason == "request_budget_exhausted"
    assert json.loads(file.read_text())["used"] == 2
    assert tb.LifetimeBudget(file, 2).used == 2


def test_lifetime_budget_corrupt_file(tmp_path):
    file = tmp_path / "total.json"
    file.write_text(json.dumps({"used": -1}))
    with pytest.raises(tb.BudgetError) as err:
        tb.LifetimeBudget(file, 2).reserve()
    assert err.value.reason == "request_budget_storage_unavailable"


class LoopModel(ChatModelBase):
    """永远返回工具调用：让单轮请求预算先于框架迭代上限触发。"""

    class Parameters(BaseModel):
        pass

    def __init__(self):
        super().__init__(credential=OpenAICredential(api_key=SecretStr("t")), model="loop",
                         stream=False, parameters=LoopModel.Parameters(), context_size=8000)
        self.formatter = OpenAIChatFormatter()
        self.cnt = 0

    async def _call_api(self, *args: Any, **kwargs: Any):
        self.cnt += 1
        return ChatResponse(content=[ToolCallBlock(id=f"tc{self.cnt}", name="canvas.get",
                                                   input=json.dumps({"canvasId": "c1"}))],
                            is_last=True, usage=None)


@pytest.fixture()
def conn():
    c = sqlite3.connect(":memory:")
    c.executescript(SCHEMA.read_text())
    workspace.ensure_local_workspace(c)
    c.commit()
    yield c
    c.close()


@pytest.mark.asyncio
async def test_run_chat_stops_on_request_budget(conn, monkeypatch, tmp_path):
    monkeypatch.setenv(tb.REQUESTS_ENV, "2")
    uid = conn.execute("SELECT id FROM workspaces ORDER BY created_at ASC LIMIT 1").fetchone()[0]
    canvas_projects.upsert_canvas_project(conn, uid, json.dumps(
        {"id": "c1", "title": "T", "revision": 0, "nodes": [], "connections": []}).encode())
    monkeypatch.setattr(assistant_chat, "resolve_assistant_provider",
                        lambda d: ({"model": "m", "baseUrl": "http://x", "apiKey": "k",
                                    "protocol": "chat-completion"}, ""))
    monkeypatch.setattr(assistant_chat, "build_model",
                        lambda provider, reserve_request=None: BudgetedChatModel(LoopModel(), reserve_request))
    lines = []
    async for line in assistant_chat.run_chat(conn, str(tmp_path), uid, "c1", "aabbccdd11223344", "读画布"):
        lines.append(json.loads(line))
    end = lines[-1]
    assert end["type"] == "turn_end" and end["status"] == "failed"
    assert end["errorReason"] == "turn_request_budget_exhausted"
    assert end["error"] == "这一轮的模型请求达到上限（2），已停止继续调用；下一轮会重新计数"
    assert end["reply"] == "" and end["cancelled"] is False
    stored = json.loads((tmp_path / tb.BUDGET_DIRNAME /
                         (hashlib.sha256(b"aabbccdd11223344").hexdigest() + ".json")).read_text())
    assert stored["requests"] == 2
