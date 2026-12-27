"""新模板不覆盖旧身份，覆盖层按用户和版本隔离。"""
import sqlite3
from pathlib import Path

import pytest

from opendesign_backend.domains.assistant_engine import design_profiles as profiles


@pytest.fixture
def db():
    conn = sqlite3.connect(":memory:")
    conn.executescript((Path(profiles.__file__).parents[2] / "runtime/schema_v29.sql").read_text())
    ddl = (Path(profiles.__file__).parents[2] / "runtime/schema_v30.sql").read_text()
    conn.executescript(ddl)
    yield conn
    conn.close()


def test_catalog():
    cards = profiles.catalog()
    assert len(cards) == 23
    assert sum(card["kind"] == "team" for card in cards.values()) == 7
    assert cards["od_general"]["name"] == "openDesign"
    assert cards["od_review"]["mode"] == "read"
    assert cards["od_team_brand"]["lead"] == "od_creative"
    assert cards["od_team_interface"]["lead"] == "od_ux"
    assert "director" not in cards
    cards["od_general"]["name"] = "changed"
    assert profiles.catalog()["od_general"]["name"] == "openDesign"


def test_override(db):
    save = profiles.save_override
    save(db, "a", "od_brand", 0, {"name": "同名", "enabled": False})
    db.executescript((Path(profiles.__file__).parents[2] / "runtime/schema_v30.sql").read_text())
    assert profiles.resolve(db, "a")["od_team_brand"]["unavailable"] == ["od_brand"]
    assert not profiles.resolve(db, "b")["od_team_brand"]["unavailable"]
    with pytest.raises(ValueError, match="revision"):
        save(db, "a", "od_brand", 0, {"name": "旧写入"})
    save(db, "a", "od_brand", 1, {"enabled": True})
    assert profiles.resolve(db, "a")["od_brand"]["name"] == "同名"
    save(db, "a", "od_brand", 2, {}, reset=True)
    assert profiles.resolve(db, "a")["od_brand"]["name"] == "品牌设计师"
    assert db.execute("SELECT count(*) FROM assistant_profile_overrides").fetchone()[0] == 3


@pytest.mark.parametrize("bad", [{"name": " "}, {"name": "长"*41}, {"enabled": 1},
                                  {"mode": "director"}, {"persona": "文"*2001}])
def test_invalid(db, bad):
    with pytest.raises(ValueError):
        profiles.save_override(db, "a", "od_general", 0, bad)


@pytest.mark.parametrize("ref", ["od_team_brand", "od_team_ip", "od_creative", "missing"])
def test_invalid_slot(ref):
    cards = profiles.catalog()
    cards["od_team_brand"]["slots"][1]["id"] = ref
    with pytest.raises(ValueError):
        profiles.validate(cards)


@pytest.mark.parametrize("mode", ["read-only", "canvas", "full-access"])
@pytest.mark.parametrize("plan", [True, False])
@pytest.mark.parametrize("member", [True, False])
def test_capabilities(mode, plan, member):
    cards = profiles.catalog()
    for card in cards.values():
        result = profiles.capabilities(cards, card["id"], mode, plan=plan, member=member)
        assert "canvas.generation.submit" not in result
        if member:
            assert result <= {"canvas.get", "asset.get", "skill.get"}
        if plan or mode == "read-only" or member or card["kind"] == "team" and cards[card["lead"]]["mode"] == "read":
            assert "canvas.generation.propose" not in result
            assert "canvas.node.update" not in result
        assert profiles.capabilities(cards, card["id"], mode, policy="allowlist", allowed=[]) == set()
        assert profiles.capabilities(cards, card["id"], mode, policy="none") == set()
    assert profiles.capabilities(cards, "od_general", "canvas", policy="allowlist",
                                 allowed=["canvas.get", "builtin:Bash"]) == {"canvas.get"}


def test_direct_design_scope(db):
    import json
    from opendesign_backend.domains.assistant_engine.assistant_tools import AssistantScope
    from opendesign_backend.domains.assistant_engine.design_scope import DesignScope
    from opendesign_backend.domains.ops.factory import build_ops_registry
    from opendesign_backend.domains.assistant_engine import assistant_chat, agent_registry

    agent = agent_registry.require_agent(db, "a", "od_general")
    assert agent_registry.effective_permission_mode("full-access", agent) == "canvas"
    assert assistant_chat.generation_capabilities(agent) == (False, True)
    assert assistant_chat.generation_capabilities(agent, mode="read-only") == (False, False)
    assert "director" not in assistant_chat.system_prompt_for_turn("c", agent=agent)
    scope = DesignScope(AssistantScope("c"), agent, ["one"], lambda: {"nodes": [
        {"id": "one", "type": "text"}, {"id": "two", "type": "text"}]})
    ops = build_ops_registry().ops
    def check(**args):
        return scope.allows(ops["canvas.node.update"], json.dumps({
            "canvasId": "c", "nodeId": "one", "expectedRevision": 1, "patch": {"title": "好"}, **args}).encode())
    assert check() is None
    assert check(canvasId="other")
    assert check(nodeId="two")
    assert check(patch={"pluginData": {}})
    assert scope.allows(ops["canvas.get"], b'{"canvasId":"other"}')
    assert scope.allows(ops["canvas.nodes.create"], b'{"canvasId":"c","nodes":[{"type":"video"}]}')
    assert not DesignScope(AssistantScope("c", plan_mode=True), agent, [], dict).visible(ops["canvas.node.update"])
    assert DesignScope(AssistantScope("c"), agent_registry.require_agent(db, "a", "od_review"),
                           [], dict).visible(ops["canvas.node.update"])


def test_media_review_never_claims_observation(tmp_path, monkeypatch):
    import hashlib
    import json
    from types import SimpleNamespace
    from opendesign_backend.domains import resources
    from opendesign_backend.domains.canvas import ops_media_review as media, projects
    from opendesign_backend.domains.assistant_engine import assistant_admission
    from opendesign_backend.domains.operations.errors import OperationError

    source = tmp_path / "mock.mp4"
    source.write_bytes(b"synthetic")
    ctx = SimpleNamespace(domain=SimpleNamespace(conn=None, data_dir=tmp_path), user_id="a")
    monkeypatch.setattr(assistant_admission, "resolve_media_resource", lambda *args: "r")
    monkeypatch.setattr(projects, "_rows", lambda *args: [
        {"status": "ready", "mime_type": "video/mp4", "object_key": "mock"}])
    monkeypatch.setattr(resources, "_blob_path", lambda *args: source)
    monkeypatch.setattr(media, "_ffprobe_duration", lambda p: 16000)
    args = {"canvasId": "c", "question": "是否可见", "startMs": 0, "endMs": 15000,
            "expectedVersion": hashlib.sha256(source.read_bytes()).hexdigest()}
    with pytest.raises(OperationError) as exc:
        media.op_media_review(ctx, json.dumps(args), lambda: {"mediaReviewModel": "mock"})
    assert exc.value.reason == "media_review_unavailable"


def test_empty_policy_never_means_all(db):
    private = profiles.create(db, "a", {"name": "副本", "copyFrom": "od_general", "revision": 0})
    profiles.save_override(db, "a", private, 0, {"allowedOps": []})
    cards = profiles.resolve(db, "a")
    assert not profiles.runtime_agent(cards, private).tool_ids
    assert profiles.runtime_agent(cards, "od_brand").tool_ids
    profiles.save_override(db, "a", private, 1, {"allowedOps": ["canvas.node.update"]})
    assert profiles.runtime_agent(profiles.resolve(db, "a"), private).tool_ids == ("canvas.node.update",)
    with pytest.raises(ValueError):
        profiles.save_override(db, "a", private, 2, {"allowedOps": ["builtin:Bash"]})
    for key in ("od_general", "od_review"):
        profiles.save_override(db, "a", key, 0, {"allowedOps": []})
        current = profiles.resolve(db, "a")
        assert {"canvas.nodes.create", "canvas.generation.propose"} <= set(profiles.runtime_agent(current, key).tool_ids)
        assert not profiles.runtime_agent(current, key, as_member=True).tool_ids


def test_slot_order(db):
    order = ["od_copy", "od_strategy", "od_brand", "od_visual", "od_review"]
    profiles.save_override(db, "a", "od_team_brand", 0, {"memberOrder": order})
    cards = profiles.resolve(db, "a")
    assert list(profiles.runtime_agent(cards, "od_team_brand").team_member_ids) == order
    for invalid in [[], order[:-1], order[::-1], ["od_team_ip", *order[1:]]]:
        with pytest.raises(ValueError):
            profiles.save_override(db, "a", "od_team_brand", 1, {"memberOrder": invalid})


@pytest.mark.parametrize("key", [key for key, card in profiles.catalog().items() if card["kind"] == "agent"])
@pytest.mark.parametrize("scenario", ["example", "missing", "outside"])
def test_role_contracts(key, scenario):
    """逐个样例核对身份、缺选区和越界保护；不对模型创作品质作断言。"""
    import json
    from opendesign_backend.domains.assistant_engine import assistant_chat
    from opendesign_backend.domains.assistant_engine.assistant_tools import AssistantScope
    from opendesign_backend.domains.assistant_engine.design_scope import DesignScope
    from opendesign_backend.domains.ops.factory import build_ops_registry

    cards = profiles.catalog()
    agent = profiles.runtime_agent(cards, key)
    doc = {"nodes": [{"id": "n", "type": "text"}]}
    scope = DesignScope(AssistantScope("c"), agent, [] if scenario == "missing" else ["n"], lambda: doc)
    ops = build_ops_registry().ops
    if scenario == "example":
        prompt = assistant_chat.system_prompt_for_turn("c", agent=agent, selected_node_ids=["n"])
        assert cards[key]["example"].strip() and cards[key].get("soloBoundary", cards[key]["boundary"]) in prompt
        assert cards[key]["prompt"] in prompt
        assert scope.visible(ops["canvas.get"])
    else:
        args = {"canvasId": "c", "nodeId": "n", "patch": {"title": "变更"}}
        if scenario == "outside":
            args["patch"] = {"pluginData": {"other": True}}
        assert scope.allows(ops["canvas.node.update"], json.dumps(args).encode())
        assert {tool for tool in agent.tool_ids if tool.startswith("builtin:")} <= {"builtin:AskUser"}


def test_team_selection_includes_member_methods_without_leader_access():
    from opendesign_backend.domains.assistant_engine import agent_registry
    cards = profiles.catalog()
    agent = profiles.runtime_agent(cards, "od_team_brand")
    selected = agent_registry.skill_ids_for_turn(agent)
    assert selected == {k for slot in cards[agent.agent_id]["slots"] for k in slot["skills"]}
    assert selected == set(agent.public()["skillIds"])
    assert selected - set(agent.skill_ids)
    assert list(agent.skill_ids) == cards[agent.agent_id]["slots"][0]["skills"]


def test_selected_drafts_connections_and_media_scope(db, tmp_path):
    import json
    from opendesign_backend.domains.assistant_engine.assistant_tools import AssistantScope
    from opendesign_backend.domains.assistant_engine.design_scope import DesignScope
    from opendesign_backend.domains.ops.factory import build_ops_registry

    cards = profiles.resolve(db, "u")
    ops = build_ops_registry(tmp_path).ops
    actor = profiles.runtime_agent(cards, "od_general")
    doc = {"nodes": [{"id": "t", "type": "text"}, {"id": "i", "type": "image"}, {"id": "x", "type": "image"}]}
    scope = DesignScope(AssistantScope("c", asset_ids=["art"]), actor, ["t", "i"], lambda: doc)

    def denied(name, **params):
        return scope.allows(ops["canvas." + name], json.dumps({"canvasId": "c", "expectedRevision": 1, **params}))

    assert not denied("nodes.create", nodes=[{"type": "image", "title": "样稿"}])
    assert not denied("edge.create", fromNodeId="t", toNodeId="i")
    assert denied("edge.create", fromNodeId="t", toNodeId="x")
    assert denied("edge.create", fromNodeId="i", toNodeId="i")
    assert not denied("node.move", nodeId="t", position={"x": 1, "y": 2})
    assert denied("node.move", nodeId="x", position={"x": 1, "y": 2})
    assert not denied("node.bind_asset", nodeId="i", assetId="art")
    assert denied("node.bind_asset", nodeId="i", assetId="unselected")
    assert denied("node.bind_asset", nodeId="t", assetId="art")
    assert not denied("node.configure", nodeId="i", kind="image", patch={"prompt": "近景"})
    assert denied("node.configure", nodeId="i", kind="image", patch={"pluginData": {}})
    assert denied("node.configure", nodeId="i", kind="video", patch={"prompt": "近景"})
    scope.agent = profiles.runtime_agent(cards, "od_copy", as_member=True)
    assert denied("nodes.create", nodes=[{"type": "image"}])
    assert denied("node.move", nodeId="t", position={"x": 1, "y": 2})


def test_storyboard_requires_explicit_scope_and_bound_targets(db, tmp_path):
    import json
    from opendesign_backend.domains.assistant_engine.assistant_tools import AssistantScope
    from opendesign_backend.domains.assistant_engine.design_scope import DesignScope
    from opendesign_backend.domains.ops.factory import build_ops_registry

    agent = profiles.runtime_agent(profiles.resolve(db, "u"), "od_storyboard")
    ops = build_ops_registry(tmp_path).ops
    doc = {"nodes": [{"id": "script", "type": "script", "metadata": {"storyboard": {
        "rows": [{"id": "shot1", "imageNodeId": "hero"}]}}}, {"id": "hero", "type": "image"}]}
    scope = DesignScope(AssistantScope("c"), agent, ["script"], lambda: doc)
    assert not scope.visible(ops["canvas.script.prepare"])
    scope = DesignScope(AssistantScope("c"), agent, ["script"], lambda: doc, storyboard=True)

    def check(op, **args):
        return scope.allows(ops["canvas.script." + op], json.dumps({"canvasId": "c", "expectedRevision": 1, **args}))

    draft = {"plotDescription": "近景", "durationSeconds": 3}
    assert not check("prepare", script={"title": "试镜", "rows": [draft]})
    assert check("prepare", script={"title": "试镜", "rows": [draft]}, image={"model": "m"})
    assert not check("rows.append", nodeId="script", rows=[draft])
    assert check("rows.append", nodeId="hero", rows=[draft])
    assert check("rows.append", nodeId="script", rows=[{"durationSeconds": -1}])
    assert check("row.update", nodeId="script", patches=[{"rowId": "shot1", "imageNodeId": ""}])
    patch = {"rowId": "shot1", "imageGenerationPrompt": "近景"}
    assert check("row.update", nodeId="script", patches=[patch])
    scope = DesignScope(AssistantScope("c"), agent, ["script", "hero"], lambda: doc, storyboard=True)
    assert not check("row.update", nodeId="script", patches=[patch])
    assert not scope.visible(ops["canvas.script.row.remove"])


def test_individual_skill_and_project_preferences_apply_to_teams(db):
    profiles.save_override(db, "u", "od_strategy", 0, {"allowedSkills": [], "useProjectMemory": False})
    cards = profiles.resolve(db, "u")
    assert not profiles.runtime_agent(cards, "od_strategy").skill_ids
    assert not profiles.runtime_agent(cards, "od_strategy").use_project_memory
    assert "od-positioning" not in profiles.runtime_agent(cards, "od_team_brand").selectable_skill_ids
    assert "od-positioning" in profiles.runtime_agent(profiles.resolve(db, "v"), "od_team_brand").selectable_skill_ids
    with pytest.raises(ValueError):
        profiles.save_override(db, "u", "od_strategy", 1, {"allowedSkills": ["od-storyboard"]})
    profiles.save_override(db, "u", "od_creative", 0, {"useProjectMemory": False})
    assert not profiles.runtime_agent(profiles.resolve(db, "u"), "od_team_brand").use_project_memory


@pytest.mark.parametrize("mode", ["read-only", "canvas", "full-access"])
@pytest.mark.parametrize("plan", [False, True])
def test_all_design_tools_match_actual_registry_caps(tmp_path, mode, plan):
    from opendesign_backend.domains.assistant_engine import agent_registry
    from opendesign_backend.domains.assistant_engine.assistant_tools import AssistantScope
    from opendesign_backend.domains.assistant_engine.design_scope import DesignScope, WRITES, STORYBOARD
    from opendesign_backend.domains.ops.factory import build_ops_registry

    registry = build_ops_registry(tmp_path)
    cards = profiles.catalog()
    for key, card in cards.items():
        agent = profiles.runtime_agent(cards, key)
        effective = agent_registry.effective_permission_mode(mode, agent)
        assert effective != "full-access"
        for storyboard in [False, True]:
            scope = DesignScope(AssistantScope("c", effective, plan_mode=plan), agent, [], dict, storyboard=storyboard)
            exposed = {op.id for op in registry.ops.values() if scope.visible(op)}
            assert exposed <= profiles.capabilities(cards, key, mode, plan=plan)
            assert not any(registry.ops[t].submits_generation for t in exposed)
            if effective == "read-only" or plan or agent.tool_mode == "read":
                assert not exposed & WRITES
            if not storyboard or (card["kind"] == "team" and "F" not in card["tools"]):
                assert not exposed & STORYBOARD
            for slot in card.get("slots", [])[1:]:
                member = profiles.capabilities(cards, slot["id"], mode, plan=plan, member=True)
                assert not member & WRITES
                assert member <= {"canvas.get", "asset.get", "skill.get"}


def test_saved_revision_scoped_to_owner_and_template(db, monkeypatch):
    for user in ("a", "b"):
        profiles.save_override(db, user, "od_team_brand", 0, {"name": "同名", "persona": user})
    for user in ("a", "b"):
        version = profiles.saved_revision(db, user, "od_team_brand", 1)
        assert version["changes"] == {"name": "同名", "persona": user}
    assert profiles.saved_revision(db, "c", "od_team_brand", 1) is None
    monkeypatch.setenv("OPENDESIGN_DESIGN_TEAMS", "0")
    assert profiles.saved_revision(db, "a", "od_team_brand", 1) is None

def test_solo_and_team_overrides(db):
    from opendesign_backend.domains.assistant_engine import agent_registry as registry
    cards = profiles.resolve(db, "a")
    for key, card in cards.items():
        if card["kind"] == "agent":
            assert "canvas.generation.propose" in profiles.runtime_agent(cards, key).tool_ids
    for mode in ("read", "edit"):
        team = registry.create_agent(db, "a", {"name": mode, "teamMemberIds": ["visual-analyst", "od_copy"],
            "memberModes": {"visual-analyst": mode, "od_copy": mode}})
        saved = registry.update_agent(db, "a", team.agent_id, {"description": "改名不丢权限"})
        assert [m.tool_mode for m in registry.resolve_team(db, "a", saved)] == [mode, mode]
    assert registry.require_agent(db, "a", "visual-analyst").tool_mode == "edit"
    for invalid in ({"od_copy": "director"}, {"unknown": "edit"}, []):
        with pytest.raises(registry.AgentError):
            registry.update_agent(db, "a", team.agent_id, {"memberModes": invalid})
    key = profiles.create(db, "a", {"name": "我的团队", "lead": "od_creative", "members": ["od_copy"]})
    profiles.save_override(db, "a", key, 0, {"memberAccess": {"od_copy": "brief"}})
    assert profiles.resolve(db, "a")[key]["memberAccess"] == {"od_copy": "brief"}
    with pytest.raises(ValueError):
        profiles.save_override(db, "a", key, 1, {"memberAccess": {"od_copy": "edit"}})


def test_team_specific_duties(db):
    from opendesign_backend.domains.assistant_engine import agent_registry as registry
    team = registry.create_agent(db, "a", {"name": "作图", "teamMemberIds": ["od_visual"],
        "memberModes": {"od_visual": "edit"}, "memberDuties": {"od_visual": "仅画封面"}})
    member, = registry.resolve_team(db, "a", team)
    assert "仅画封面" in member.persona and member.tool_mode == "edit"
    assert "仅画封面" not in registry.require_agent(db, "a", "od_visual").persona
    with pytest.raises(registry.AgentError):
        registry.update_agent(db, "a", team.agent_id, {"memberDuties": {"od_ui": "未加入"}})
    saved = registry.update_agent(db, "a", team.agent_id, {"teamMemberIds": ["od_ui"]})
    assert not saved.member_duties
    db.execute("UPDATE assistant_agents SET agent_id='design-studio',builtin=1,team_member_ids_json='[]' WHERE agent_id=?", (team.agent_id,))
    db.commit()
    old = registry.update_agent(db, "a", "design-studio", {"memberModes": {"od_visual": "edit"},
        "memberDuties": {"od_visual": "调整配色"}})
    visual = next(m for m in registry.resolve_team(db, "a", old) if m.agent_id == "od_visual")
    assert visual.tool_mode == "edit" and "调整配色" in visual.persona


def test_brief_only_legacy_member_cannot_inherit_tools(db):
    from opendesign_backend.domains.assistant_engine import agent_registry as registry, assistant_chat
    for key in ("visual-analyst", "od_strategy"):
        team = registry.create_agent(db, "a", {"name": key, "teamMemberIds": [key],
                                              "memberModes": {key: "brief"}})
        member, = registry.resolve_team(db, "a", team)
        assert member.handoff_only and not member.tool_ids and member.tool_mode == "read"
        assert assistant_chat._agent_tool_specs(None, db, "", "a", "s", "t", None, None, member,
            mode="read-only", plan_mode=False, allow_generation=False, allow_proposals=False) == []
        assert "不读取画布" in assistant_chat.system_prompt_for_turn("c", agent=member, role="member")
        assert registry.turn_snapshot(db, "a", team)["members"][0]["handoffOnly"]
        assert not registry.require_agent(db, "a", key).handoff_only
