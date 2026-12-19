"""B15 助手注册表 API（/api/assistant/agents）：预设种子、CRUD、内置锁定与团队约束。

错误契约：unknown_agent 404；内置锁定/占用 409；其余校验 400；reason 用注册表机器码。
"""
import pytest
from fastapi.testclient import TestClient

from opendesign_backend.api.app import create_app
from opendesign_backend.config import Config
from opendesign_backend.domains.assistant_engine import agent_registry


class _LazyApp:
    def __init__(self, data_dir):
        self.data_dir = data_dir
        self._app = None

    async def __call__(self, scope, receive, send):
        if self._app is None:
            self._app = create_app(Config().with_defaults(), self.data_dir)
        await self._app(scope, receive, send)


@pytest.fixture()
def client(tmp_path):
    with TestClient(_LazyApp(str(tmp_path)), base_url="http://127.0.0.1",
                    client=("127.0.0.1", 12345)) as c:
        from opendesign_backend.runtime import credentials
        owner = credentials.ensure_owner_token(str(tmp_path))
        issued = c.post("/api/assistant/ui-session", headers={"X-Opendesign-Owner": owner})
        assert issued.status_code == 200, issued.text
        c.headers["X-Opendesign-Ui-Session"] = issued.json()["data"]["token"]
        yield c


def _agents(client):
    response = client.get("/api/assistant/agents")
    assert response.status_code == 200, response.text
    return {a["agentId"]: a for a in response.json()["data"]["agents"]}


def _create(client, **body):
    body.setdefault("name", "测试助手")
    return client.post("/api/assistant/agents", json=body)


def test_seeds_four_builtins(client):
    agents = _agents(client)
    assert set(agents) == {"director", "visual-analyst", "storyboard-planner", "prompt-engineer"}
    assert agents["director"]["kind"] == "director" and agents["director"]["builtin"] is True
    assert agents["director"]["toolMode"] == "director"
    assert agents["visual-analyst"]["kind"] == "preset" and agents["visual-analyst"]["toolMode"] == "read"
    assert agents["visual-analyst"]["skillIds"] == "*"
    assert agents["director"]["sortOrder"] < agents["visual-analyst"]["sortOrder"]


def test_options_include_propose_but_exclude_submit(client):
    response = client.get("/api/assistant/agents/options")
    assert response.status_code == 200
    data = response.json()["data"]
    assert [m["id"] for m in data["toolModes"]] == ["read", "edit", "director"]
    ids = {tool["id"] for tool in data["tools"]}
    assert "canvas.get" in ids and "canvas.node.update" in ids
    assert "canvas.generation.submit" not in ids
    propose = next(tool for tool in data["tools"] if tool["id"] == "canvas.generation.propose")
    assert propose["readOnly"] is True and "canvas" in propose["modes"] and "read-only" not in propose["modes"]
    assert data["maxTeamMembers"] == 8
    assert all(isinstance(tool["readOnly"], bool) and tool["modes"] for tool in data["tools"])


def test_create_custom_agent(client):
    response = _create(client, name="色彩顾问", description="看色彩", toolMode="read")
    assert response.status_code == 200, response.text
    agent = response.json()["data"]["agent"]
    assert agent["kind"] == "custom" and agent["builtin"] is False
    assert agent_registry.AGENT_ID_PATTERN.match(agent["agentId"])
    assert agent["toolMode"] == "read" and agent["skillIds"] == "*"
    assert _agents(client)[agent["agentId"]]["name"] == "色彩顾问"


def test_create_rejects_duplicate_name_and_bad_mode(client):
    duplicate = _create(client, name="导演")
    assert duplicate.status_code == 400 and duplicate.json()["reason"] == "name_taken"
    bad_mode = _create(client, name="越权助手", toolMode="director")
    assert bad_mode.status_code == 400 and bad_mode.json()["reason"] == "invalid_agent"
    not_json = client.post("/api/assistant/agents", content=b"{oops",
                           headers={"Content-Type": "application/json"})
    assert not_json.status_code == 400 and not_json.json()["reason"] == "invalid_agent"


def test_director_is_locked_but_can_rename(client):
    locked = client.put("/api/assistant/agents/director", json={"toolMode": "edit"})
    assert locked.status_code == 409 and locked.json()["reason"] == "agent_builtin_locked_field"
    disabled = client.put("/api/assistant/agents/director", json={"enabled": False})
    assert disabled.status_code == 409 and disabled.json()["reason"] == "agent_builtin_locked_field"
    renamed = client.put("/api/assistant/agents/director",
                         json={"name": "总导演", "persona": "统筹全局"})
    assert renamed.status_code == 200, renamed.text
    agent = renamed.json()["data"]["agent"]
    assert agent["name"] == "总导演" and agent["toolMode"] == "director"
    assert agent["kind"] == "director"


def test_preset_cannot_form_team(client):
    response = client.put("/api/assistant/agents/visual-analyst",
                          json={"teamMemberIds": ["prompt-engineer"]})
    assert response.status_code == 409 and response.json()["reason"] == "agent_builtin_locked_field"


def test_team_rejects_director_self_and_nesting(client):
    custom = _create(client, name="组长", toolMode="read").json()["data"]["agent"]
    director_member = client.put(f"/api/assistant/agents/{custom['agentId']}",
                                 json={"teamMemberIds": ["director"]})
    assert director_member.status_code == 400
    assert director_member.json()["reason"] == "invalid_team_member"
    self_member = client.put(f"/api/assistant/agents/{custom['agentId']}",
                             json={"teamMemberIds": [custom["agentId"]]})
    assert self_member.status_code == 400 and self_member.json()["reason"] == "invalid_team_member"
    nested = client.put(f"/api/assistant/agents/{custom['agentId']}",
                        json={"teamMemberIds": ["visual-analyst", custom["agentId"]]})
    assert nested.status_code == 400


def test_team_assembly_and_member_in_use(client):
    custom = _create(client, name="组长", toolMode="read").json()["data"]["agent"]
    team = client.put(f"/api/assistant/agents/{custom['agentId']}",
                      json={"teamMemberIds": ["visual-analyst", "prompt-engineer"]})
    assert team.status_code == 200, team.text
    agent = team.json()["data"]["agent"]
    assert agent["kind"] == "team"
    assert agent["teamMemberIds"] == ["visual-analyst", "prompt-engineer"]
    blocked = client.delete("/api/assistant/agents/visual-analyst")
    assert blocked.status_code == 409 and blocked.json()["reason"] == "agent_builtin_readonly"
    # 把自定义成员放进团队后删除它要提示先移出团队。
    member = _create(client, name="成员", toolMode="read").json()["data"]["agent"]
    client.put(f"/api/assistant/agents/{custom['agentId']}",
               json={"teamMemberIds": [member["agentId"]]})
    in_use = client.delete(f"/api/assistant/agents/{member['agentId']}")
    assert in_use.status_code == 409 and in_use.json()["reason"] == "agent_in_use"
    client.put(f"/api/assistant/agents/{custom['agentId']}", json={"teamMemberIds": []})
    deleted = client.delete(f"/api/assistant/agents/{member['agentId']}")
    assert deleted.status_code == 200 and deleted.json()["data"]["deleted"] is True


def test_builtin_not_deletable_and_unknown_404(client):
    for agent_id in ("director", "visual-analyst", "storyboard-planner", "prompt-engineer"):
        response = client.delete(f"/api/assistant/agents/{agent_id}")
        assert response.status_code == 409 and response.json()["reason"] == "agent_builtin_readonly"
    missing = client.put("/api/assistant/agents/nope", json={"name": "x"})
    assert missing.status_code == 404 and missing.json()["reason"] == "unknown_agent"
    missing_delete = client.delete("/api/assistant/agents/nope")
    assert missing_delete.status_code == 404 and missing_delete.json()["reason"] == "unknown_agent"


def test_disabled_agent_can_be_toggled_back(client):
    agent = _create(client, name="临时助手", toolMode="read").json()["data"]["agent"]
    off = client.put(f"/api/assistant/agents/{agent['agentId']}", json={"enabled": False})
    assert off.status_code == 200 and off.json()["data"]["agent"]["enabled"] is False
    on = client.put(f"/api/assistant/agents/{agent['agentId']}", json={"enabled": True})
    assert on.status_code == 200 and on.json()["data"]["agent"]["enabled"] is True


def test_list_requires_ui_session(tmp_path):
    with TestClient(_LazyApp(str(tmp_path)), base_url="http://127.0.0.1",
                    client=("127.0.0.1", 12345)) as bare:
        response = bare.get("/api/assistant/agents")
        assert response.status_code == 403
        create = bare.post("/api/assistant/agents", json={"name": "x"})
        assert create.status_code == 403
