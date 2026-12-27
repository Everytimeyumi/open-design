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
    assert agents["visual-analyst"]["kind"] == "preset" and agents["visual-analyst"]["toolMode"] == "edit"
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


def test_design_profiles_opt_in_and_revision(client):
    url = "/api/assistant/agents/od_general"
    def read():
        return client.get("/api/assistant/agents/options").json()["data"]["designProfiles"]

    assert len(read()) == 23
    payload = {"schemaVersion": 1, "revision": 0, "changes": {"name": "导演"}}
    assert client.put(url, json=payload).status_code == 200
    assert read()[0]["name"] == "导演"
    assert _agents(client)["director"]["name"] == "导演"
    assert client.put(url, json=payload).status_code == 409
    assert client.put(url, json={"name": "旧请求"}).status_code == 404
    assert client.put(url, json={**payload, "revision": 1, "changes": {"mode": "director"}}).status_code == 400
    assert client.put(url, json={"schemaVersion": 1, "revision": 1, "reset": True}).status_code == 200
    assert read()[0]["name"] == "openDesign"


def test_design_canvas_list_does_not_change_legacy(client):
    items = client.get("/api/assistant/agents?schemaVersion=1").json()["data"]["agents"]
    assert items[0]["agentId"] == "od_general"
    assert items[0]["designInfo"]["example"]
    assert all("designInfo" not in item for item in _agents(client).values())
    assert sum(item["agentId"].startswith("od_") and item["kind"] == "preset" for item in items) == 16
    assert sum(item["kind"] == "team" for item in items) == 7
    assert len(_agents(client)) == 4
    assert all(item["toolMode"] != "director" for item in items if item["agentId"].startswith("od_"))


def test_copy_profile_and_build_private_team(client):
    route = "/api/assistant/agents"

    def profiles():
        return {p["id"]: p for p in client.get(route + "/options").json()["data"]["designProfiles"]}

    clone = client.post(route, json={"schemaVersion": 1, "copyFrom": "od_space",
                                     "name": "展厅研究", "revision": 0})
    assert clone.status_code == 200
    role = clone.json()["data"]["profileId"]
    assert profiles()[role]["origin"] == "od_space"
    assert client.put(f"{route}/{role}", json={"schemaVersion": 1, "revision": 0,
                                               "changes": {"persona": "只研究展厅"}}).status_code == 200
    assert "persona" not in profiles()["od_space"]
    candidates = [role, "od_graphic", "od_review"]
    new = {"schemaVersion": 1, "name": "展览组", "lead": "od_creative", "members": candidates}
    created = client.post(route, json=new)
    assert created.status_code == 200
    key = created.json()["data"]["profileId"]
    team = profiles()[key]
    assert [s["id"] for s in team["slots"]] == [new["lead"], *candidates]
    assert client.put(route + "/" + key, json={"schemaVersion": 1, "revision": 0,
                                               "changes": {"members": ["od_space"]}}).status_code == 200
    assert [s["id"] for s in profiles()[key]["slots"]] == ["od_creative", "od_space"]
    assert len(_agents(client)) == 4
    for bad in [[], ["od_creative"], [role, role], ["director"], [key], ["od_team_ip"], ["x"] * 9]:
        assert client.post(route, json={**new, "members": bad}).status_code == 400
    assert client.post(route, json={**new, "tools": ["builtin:Bash"]}).status_code == 400
    assert client.post(route, json={"schemaVersion": 1, "copyFrom": role, "revision": 0,
                                    "name": "基于过期版本"}).status_code == 409


def test_design_switches_keep_legacy_and_overrides(client, monkeypatch):
    route = "/api/assistant/agents"
    def items():
        return {r["agentId"]: r for r in client.get(route + "?schemaVersion=1").json()["data"]["agents"]}

    edit = {"schemaVersion": 1, "revision": 0, "changes": {"name": "保留名称"}}
    assert client.put(route + "/od_team_brand", json=edit).status_code == 200
    legacy = _agents(client)
    monkeypatch.setenv("OPENDESIGN_DESIGN_TEAMS", "0")
    assert "od_team_brand" not in items() and "od_general" in items()
    stopped = client.put(route + "/od_team_brand", json={**edit, "revision": 1})
    assert stopped.status_code == 409 and "agent_disabled" in stopped.text
    monkeypatch.setenv("OPENDESIGN_DESIGN_PROFILES", "0")
    assert items() == legacy
    assert client.get(route + "/options").json()["data"]["designProfiles"] == []
    monkeypatch.delenv("OPENDESIGN_DESIGN_PROFILES")
    monkeypatch.delenv("OPENDESIGN_DESIGN_TEAMS")
    assert items()["od_team_brand"]["name"] == "保留名称"
    assert _agents(client) == legacy


def test_stage_editor_preserves_required_edges_and_rejects_cycles(client):
    route = "/api/assistant/agents"
    url = route + "/od_team_interface"

    def read():
        cards = client.get(route + "/options").json()["data"]["designProfiles"]
        return next(c for c in cards if c["id"] == "od_team_interface")

    def save(stages, revision=0):
        return client.put(url, json={"schemaVersion": 1, "revision": revision, "changes": {"stageEdits": stages}})

    graph = read()["stagePreview"]
    assert set(graph["page"]["required"]) == {"copy", "od_ui", "od_visual"}
    for bad in ({"unknown": {}}, {"copy": {"after": ["missing"]}}, {"copy": {"after": ["page"]}},
                {"copy": {"owner": "director"}}, {"copy": {"after": ["copy"]}},
                {"copy": {"after": ["od_ui"]}, "od_ui": {"after": ["copy"]}}):
        assert save(bad).status_code == 400
    assert save({"copy": {"check": "错误后有返回入口", "after": ["od_visual"]}}).status_code == 200
    updated = read()["stagePreview"]
    assert updated["copy"]["depends"] == ["direction", "od_visual"]
    assert "错误后有返回入口" in updated["copy"]["task"]
    assert save({}, 1).status_code == 200
    assert read()["stagePreview"] == graph


def test_local_design_preview_uses_actual_permissions(client):
    def read():
        data = client.get("/api/assistant/agents/options").json()["data"]
        return {card["id"]: card for card in data["designProfiles"]}

    cards = read()
    for card in cards.values():
        preview = card["modePreview"]
        assert set(preview["plan"]) <= set(preview["canvas"])
        assert set(preview["read"]) <= set(preview["canvas"])
        assert "builtin:AskUser" in preview["plan"]
        assert not {"canvas.node.update", "canvas.nodes.create", "canvas.generation.propose"} & set(preview["plan"])
        assert not any(op.startswith("canvas.script.") for op in preview["canvas"])
    assert "canvas.script.prepare" in cards["od_film"]["modePreview"]["storyboard"]
    assert "canvas.script.prepare" in cards["od_general"]["modePreview"]["storyboard"]
    payload = {"schemaVersion": 1, "revision": 0, "changes": {"allowedOps": ["canvas.get"]}}
    assert client.put("/api/assistant/agents/od_creative", json=payload).status_code == 200
    updated = read()
    assert updated["od_team_brand"]["modePreview"]["canvas"] == ["canvas.get"]
    assert updated["od_team_brand"]["revision"] == 0
    assert updated["od_creative"]["effectiveOps"] == cards["od_creative"]["candidateOps"]
    assert "canvas.generation.propose" in updated["od_creative"]["effectiveOps"]
    assert "builtin:AskUser" in updated["od_creative"]["modePreview"]["canvas"]


def test_read_only_design_revision_after_reset(client, monkeypatch):
    options = "/api/assistant/agents/options"
    url = "/api/assistant/agents/od_general"
    query = options + "?profileId=od_general&profileRevision="
    for revision, changes in enumerate([{"name": "旧名称"}, {"enabled": False}]):
        assert client.put(url, json={"schemaVersion": 1, "revision": revision, "changes": changes}).status_code == 200
    assert client.put(url, json={"schemaVersion": 1, "revision": 2, "reset": True}).status_code == 200
    assert client.get(query + "1").json()["data"] == {
        "revision": 1, "baseVersion": 1, "changes": {"name": "旧名称"}}
    assert client.get(query + "2").json()["data"]["changes"] == {"name": "旧名称", "enabled": False}
    assert client.get(query + "3").json()["data"]["changes"] == {}
    for bad in ("0", "-1", "4", "1.25", "9" * 19):
        assert client.get(query + bad).status_code == 404
    assert client.get(query.replace("od_general", "od_copy") + "1").status_code == 404
    current = client.get(options).json()["data"]["designProfiles"][0]
    assert current["revision"] == 3 and current["enabled"] and current["name"] == "openDesign"
    monkeypatch.setenv("OPENDESIGN_DESIGN_PROFILES", "0")
    assert client.get(query + "1").status_code == 404


def test_team_personal_settings_round_trip_without_changing_solo(client):
    def read():
        data = client.get("/api/assistant/agents/options").json()["data"]
        return {card["id"]: card for card in data["designProfiles"]}

    initial = read()
    key = "od_team_ip"
    url = "/api/assistant/agents/" + key
    fields = {"memberDuties": {"od_illustration": "负责画面中的植物"}, "leadAccess": "edit",
              "memberAccess": {"od_illustration": "brief"}}
    body = {"schemaVersion": 1, "revision": 0, "changes": fields}
    assert client.put(url, json=body).status_code == 200
    saved = read()
    assert saved[key]["memberDuties"] == fields["memberDuties"]
    assert saved[key]["memberAccess"]["od_illustration"] == "brief"
    assert saved[key]["memberAccess"]["od_copy"] == "reference"
    assert "canvas.generation.propose" not in saved[key]["effectiveOps"]
    assert "canvas.nodes.create" in saved[key]["effectiveOps"]
    assert saved["od_illustration"] == initial["od_illustration"]
    assert "canvas.generation.propose" in saved["od_illustration"]["effectiveOps"]
    assert saved["od_copy"]["skillLabels"]["od-copy-hierarchy"] == "文案层级"
    assert client.put(url, json=body).status_code == 409
    assert client.put(url, json={"schemaVersion": 1, "revision": 1, "reset": True}).status_code == 200
    assert read()[key]["memberAccess"] == initial[key]["memberAccess"]
