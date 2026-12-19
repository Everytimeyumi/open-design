"""Qoder 对齐交互后端测试：计划模式、AskUser、确认/解释、压缩记账、内置工具沙箱、团队与记忆。"""
import json
import os
import pathlib
import sqlite3
from typing import Any

import pytest
from pydantic import BaseModel, SecretStr

from agentscope.credential import OpenAICredential
from agentscope.formatter import OpenAIChatFormatter
from agentscope.message import TextBlock, ToolCallBlock
from agentscope.model import ChatModelBase, ChatResponse

from opendesign_backend.domains import workspace
from opendesign_backend.domains.assistant import settings as assistant_settings
from opendesign_backend.domains.assistant_engine import (
    agent_registry,
    assistant_admission,
    assistant_chat,
    assistant_memory,
    assistant_workspace,
)
from opendesign_backend.domains.assistant_engine.agentscope_adapter import build_builtin_tools
from opendesign_backend.domains.canvas import projects as canvas_projects

SCHEMA = pathlib.Path(__file__).resolve().parents[2] / "src/opendesign_backend/runtime/schema_v29.sql"


class ScriptedModel(ChatModelBase):
    class Parameters(BaseModel):
        pass

    def __init__(self, responses):
        super().__init__(credential=OpenAICredential(api_key=SecretStr("t")), model="scripted",
                         stream=False, parameters=ScriptedModel.Parameters(), context_size=128000)
        self.formatter = OpenAIChatFormatter()
        self.responses = list(responses)
        self.cnt = 0

    async def _call_api(self, *args: Any, **kwargs: Any):
        if self.cnt >= len(self.responses):
            return ChatResponse(content=[TextBlock(text="完成")], is_last=True, usage=None)
        r = self.responses[self.cnt]
        self.cnt += 1
        return r


@pytest.fixture()
def conn():
    c = sqlite3.connect(":memory:")
    c.executescript(SCHEMA.read_text())
    workspace.ensure_local_workspace(c)
    c.commit()
    yield c
    c.close()


@pytest.fixture()
def uid(conn):
    return conn.execute("SELECT id FROM workspaces ORDER BY created_at ASC LIMIT 1").fetchone()[0]


def _canvas(conn, uid, canvas_id="c1"):
    canvas_projects.upsert_canvas_project(conn, uid, json.dumps(
        {"id": canvas_id, "title": "T", "revision": 0,
         "nodes": [{"id": "n1", "type": "image", "position": {"x": 0, "y": 0}}],
         "connections": []}).encode())


def _provider(monkeypatch, responses):
    monkeypatch.setattr(assistant_chat, "resolve_assistant_provider",
                        lambda data_dir: ({"model": "m", "baseUrl": "http://x", "apiKey": "k",
                                           "protocol": "chat-completion"}, ""))
    model = ScriptedModel(responses)
    monkeypatch.setattr(assistant_chat, "build_model",
                        lambda provider, reserve_request=None: model)
    return model


def test_admission_plan_mode_and_structured_reference_kinds(conn, uid):
    parsed = assistant_admission.parse(json.dumps(
        {"canvasId": "c1", "message": "hi", "permissionMode": "canvas", "planMode": True}).encode())
    assert parsed["planMode"] is True
    default = assistant_admission.parse(json.dumps(
        {"canvasId": "c1", "message": "hi", "permissionMode": "canvas"}).encode())
    assert default["planMode"] is False
    with pytest.raises(assistant_admission.AdmissionError):
        assistant_admission.parse(json.dumps(
            {"canvasId": "c1", "message": "hi", "permissionMode": "canvas", "planMode": "yes"}).encode())
    refs = assistant_admission.normalize_references(conn, uid, [
        {"kind": "file", "id": "notes/plan.md"},
        {"kind": "memory", "id": "prefs/style.md"},
        {"kind": "task", "id": "task-1"},
    ])
    assert [ref["kind"] for ref in refs] == ["file", "memory", "task"]
    for bad in ([{"kind": "file", "id": "../x.md"}],
                [{"kind": "file", "id": "/etc/passwd"}],
                [{"kind": "file", "id": ".env"}],
                [{"kind": "memory", "id": "prefs/style.txt"}]):
        with pytest.raises(assistant_admission.AdmissionError):
            assistant_admission.normalize_references(conn, uid, bad)


def test_workspace_roots_and_path_sandbox(conn, uid, tmp_path):
    data_dir = str(tmp_path / "data")
    project = tmp_path / "project"
    project.mkdir()
    default = assistant_workspace.default_root(data_dir, uid)
    default.mkdir(parents=True)
    (default / "inner.txt").write_text("hello", encoding="utf-8")
    saved = assistant_workspace.set_workspace_roots(conn, data_dir, uid, [str(project)])
    assert saved["configured"] == [os.path.realpath(str(project))]
    roots = assistant_workspace.workspace_roots(data_dir, uid, conn)
    assert os.path.realpath(str(default)) == roots[0]
    assert os.path.realpath(str(project)) in roots
    with pytest.raises(assistant_workspace.WorkspaceError):
        assistant_workspace.set_workspace_roots(conn, data_dir, uid, ["relative/path"])
    with pytest.raises(assistant_workspace.WorkspaceError):
        assistant_workspace.set_workspace_roots(conn, data_dir, uid, ["/"])
    with pytest.raises(assistant_workspace.WorkspaceError):
        assistant_workspace.resolve_path(roots, "../escape.txt")
    with pytest.raises(assistant_workspace.WorkspaceError):
        assistant_workspace.resolve_path(roots, ".env")
    with pytest.raises(assistant_workspace.WorkspaceError):
        assistant_workspace.resolve_path(roots, ".git/config", for_write=True)
    outside = tmp_path / "outside.txt"
    outside.write_text("secret", encoding="utf-8")
    link = default / "link.txt"
    link.symlink_to(outside)
    with pytest.raises(assistant_workspace.WorkspaceError):
        assistant_workspace.resolve_path(roots, "link.txt")
    listed = assistant_workspace.list_workspace_files(data_dir, uid, conn)
    assert any(item["path"] == "inner.txt" for item in listed["files"])
    assert all("link.txt" not in item["path"] for item in listed["files"])


@pytest.mark.asyncio
async def test_builtin_tools_sandbox_and_permissions(tmp_path):
    root = tmp_path / "ws"
    root.mkdir()
    (root / "readme.md").write_text("alpha\nbeta\n", encoding="utf-8")
    (root / ".env").write_text("SECRET=1", encoding="utf-8")
    specs = {spec.name: spec for spec in build_builtin_tools(roots=[str(root)])}
    assert {"Read", "Glob", "Grep", "FileWrite", "FileEdit", "Bash", "PowerShell", "AskUser"} <= set(specs)
    assert specs["AskUser"].external and specs["FileWrite"].read_only is False
    assert "alpha" in await specs["Read"].handler(file_path="readme.md")
    await specs["FileWrite"].handler(file_path="sub/out.txt", content="hello world\n")
    assert (root / "sub" / "out.txt").read_text(encoding="utf-8") == "hello world\n"
    await specs["FileEdit"].handler(file_path="sub/out.txt", old_string="world", new_string="there")
    assert "hello there" in (root / "sub" / "out.txt").read_text(encoding="utf-8")
    assert "readme.md" in await specs["Glob"].handler(pattern="**/*.md")
    assert "readme" in await specs["Grep"].handler(pattern="alpha", path=".")
    for name, kwargs in (
            ("Read", {"file_path": "../outside.txt"}),
            ("Read", {"file_path": ".env"}),
            ("FileWrite", {"file_path": "../outside.txt", "content": "x"}),
            ("FileWrite", {"file_path": ".git/config", "content": "x"}),
            ("Bash", {"command": "curl http://example.com"}),
            ("Bash", {"command": "python -c 'import socket; socket.socket()'"})):
        with pytest.raises(RuntimeError):
            await specs[name].handler(**kwargs)
    out = await specs["Bash"].handler(command="printf hi")
    assert "hi" in out
    plan_specs = build_builtin_tools(roots=[str(root)], plan_mode=True)
    assert {spec.name for spec in plan_specs} == {"Read", "Glob", "Grep", "AskUser"}
    with pytest.raises(PermissionError):
        from opendesign_backend.domains.assistant_engine.agentscope_adapter import SandboxBackend
        backend = SandboxBackend([str(root)])
        await backend.delete_path("readme.md")


def test_builtin_tool_catalog_and_plan_mode_filtering(conn, uid, tmp_path):
    assert {"Read", "Glob", "Grep", "FileWrite", "FileEdit", "Bash", "PowerShell", "AskUser"} <= {
        item["name"] for item in agent_registry.BUILTIN_TOOLS}
    read_ids = agent_registry.allowed_builtin_ids("read")
    edit_ids = agent_registry.allowed_builtin_ids("edit")
    assert "builtin:Read" in read_ids and "builtin:Bash" not in read_ids
    assert "builtin:Bash" in edit_ids and "builtin:AskUser" in edit_ids
    agent = agent_registry.Agent(agent_id="a1", name="编辑", tool_mode="edit",
                                 tool_ids=("builtin:Read", "builtin:FileWrite", "builtin:AskUser"))
    edit_specs = assistant_chat._builtin_tool_specs(conn, str(tmp_path), uid, agent)
    assert {spec.name for spec in edit_specs} == {"Read", "FileWrite", "AskUser"}
    plan_specs = assistant_chat._builtin_tool_specs(conn, str(tmp_path), uid, agent, plan_mode=True)
    assert {spec.name for spec in plan_specs} == {"Read", "AskUser"}
    readonly_member = agent_registry.Agent(agent_id="m1", name="只读", tool_mode="read")
    member_specs = assistant_chat._builtin_tool_specs(
        conn, str(tmp_path), uid, readonly_member, allow_ask=False)
    assert {spec.name for spec in member_specs} == {"Read", "Glob", "Grep"}
    from opendesign_backend.domains.assistant_engine.assistant_tools import CanvasScope
    from opendesign_backend.domains.operations.errors import OperationError
    from opendesign_backend.domains.ops.factory import build_ops_registry
    registry = build_ops_registry(str(tmp_path))
    scope = CanvasScope("c1", "canvas", plan_mode=True)
    write_op = next(op for op in registry.ops.values() if not op.read_only and op.scope == "canvas")
    assert scope.visible(write_op) is False
    denied = scope.allows(write_op, json.dumps({"canvasId": "c1"}))
    assert isinstance(denied, OperationError) and denied.code == "permission_denied"
    assert scope.visible(registry.ops["canvas.get"]) is True


@pytest.mark.asyncio
async def test_plan_mode_turn_emits_plan_and_filters_tools(conn, uid, monkeypatch, tmp_path):
    _canvas(conn, uid)
    call = ChatResponse(content=[ToolCallBlock(
        id="tc-plan", name="TaskCreate",
        input=json.dumps({"subject": "梳理分镜", "description": "读取现有分镜"}))],
        is_last=True, usage=None)
    final = ChatResponse(content=[TextBlock(text="计划已生成")], is_last=True, usage=None)
    _provider(monkeypatch, [call, final])
    lines = [json.loads(line) async for line in assistant_chat.run_chat(
        conn, str(tmp_path), uid, "c1", "aabbccdd11223344", "先做计划",
        turn_input={"permission_mode": "canvas", "plan_mode": True})]
    kinds = [line["type"] for line in lines]
    assert "plan" in kinds
    end = lines[-1]
    assert end["type"] == "turn_end" and end["planMode"] is True, lines
    assert end.get("plan") and end["plan"]["items"][0]["title"] == "梳理分镜", lines
    assert end["status"] == "done"


@pytest.mark.asyncio
async def test_ask_user_question_park_and_answer_resume(conn, uid, monkeypatch, tmp_path):
    _canvas(conn, uid)
    question = {
        "questions": [{
            "question": "想要哪种风格？", "header": "风格",
            "options": [{"label": "写实", "description": "真实光影"},
                        {"label": "插画", "description": "手绘质感"}],
            "multi_select": False,
        }],
    }
    park = ChatResponse(content=[ToolCallBlock(id="tc-ask", name="AskUser",
                                               input=json.dumps(question, ensure_ascii=False))],
                        is_last=True, usage=None)
    _provider(monkeypatch, [park])
    lines = [json.loads(line) async for line in assistant_chat.run_chat(
        conn, str(tmp_path), uid, "c1", "aabbccdd11223344", "帮我做海报",
        turn_input={"permission_mode": "canvas", "plan_mode": True})]
    questions = [line for line in lines if line["type"] == "question"]
    end = lines[-1]
    assert len(questions) == 1
    assert questions[0]["questions"][0]["question"] == "想要哪种风格？"
    assert end["pendingQuestion"]["toolCallId"] == "tc-ask"
    session_id = end["sessionId"]

    final = ChatResponse(content=[TextBlock(text="按写实风格规划")], is_last=True, usage=None)
    _provider(monkeypatch, [final])
    bad = [json.loads(line) async for line in assistant_chat.run_answer(
        conn, str(tmp_path), uid, "c1", "bbccddee11223344", session_id,
        [{"question": "想要哪种风格？", "selected": ["不存在的选项"]}])]
    assert bad[-1]["type"] == "turn_end" and bad[-1]["status"] == "failed"
    assert bad[-1]["errorReason"] == "answer_mismatch"

    _provider(monkeypatch, [final])
    answered = [json.loads(line) async for line in assistant_chat.run_answer(
        conn, str(tmp_path), uid, "c1", "ccddeeff11223344", session_id,
        [{"question": "想要哪种风格？", "selected": ["写实"]}])]
    assert answered[-1]["type"] == "turn_end" and answered[-1]["status"] == "done"
    assert answered[-1]["reply"] == "按写实风格规划"
    assert "pendingQuestion" not in answered[-1]
    state_row = conn.execute(
        "SELECT parked_tool_calls_json FROM assistant_agent_states WHERE session_id=?",
        (session_id,)).fetchone()
    assert not json.loads(state_row[0] or "[]")


@pytest.mark.asyncio
async def test_parked_question_visible_in_history_and_blocks_new_chat(conn, uid, monkeypatch, tmp_path):
    from opendesign_backend.domains.assistant_engine import assistant_sessions
    _canvas(conn, uid)
    question = {
        "questions": [{
            "question": "想要哪种风格？", "header": "风格",
            "options": [{"label": "写实", "description": "真实光影"},
                        {"label": "插画", "description": "手绘质感"}],
            "multi_select": False,
        }],
    }
    park = ChatResponse(content=[ToolCallBlock(id="tc-ask", name="AskUser",
                                               input=json.dumps(question, ensure_ascii=False))],
                        is_last=True, usage=None)
    _provider(monkeypatch, [park])
    lines = [json.loads(line) async for line in assistant_chat.run_chat(
        conn, str(tmp_path), uid, "c1", "aabbccdd11223344", "帮我做海报",
        turn_input={"permission_mode": "canvas", "plan_mode": True})]
    end = lines[-1]
    assert end["pendingQuestion"]["toolCallId"] == "tc-ask"
    session_id = end["sessionId"]

    # 刷新后靠 history 顶层 pendingQuestion 把问询卡片恢复出来。
    payload = assistant_sessions.history(conn, uid, "c1")
    pending = payload.get("pendingQuestion")
    assert pending is not None
    assert pending["toolCallId"] == "tc-ask"
    assert pending["requestId"] == end["pendingQuestion"]["requestId"]
    assert pending["agentId"] == "director"
    assert pending["questions"][0]["question"] == "想要哪种风格？"
    # 问询不混进轮次投影。
    assert all("pendingQuestion" not in turn for turn in payload["turns"])

    # 停泊期间新发消息：不调用模型，直接给出可操作的一句话。
    model = _provider(monkeypatch, [ChatResponse(content=[TextBlock(text="不应该被调用")],
                                                 is_last=True, usage=None)])
    blocked = [json.loads(line) async for line in assistant_chat.run_chat(
        conn, str(tmp_path), uid, "c1", "bbccddee11223344", "另起话题",
        turn_input={"permission_mode": "canvas"})]
    assert len(blocked) == 1
    assert blocked[0]["type"] == "turn_end" and blocked[0]["status"] == "failed"
    assert blocked[0]["errorReason"] == "question_pending"
    assert "问询卡片" in blocked[0]["error"]
    assert model.cnt == 0

    # 取消后历史里不再有待回答问询。
    _provider(monkeypatch, [ChatResponse(content=[TextBlock(text="已取消")], is_last=True, usage=None)])
    cancelled = [json.loads(line) async for line in assistant_chat.run_answer(
        conn, str(tmp_path), uid, "c1", "ccddeeff11223344", session_id, [], cancel=True)]
    assert cancelled[-1]["type"] == "turn_end"
    assert assistant_sessions.history(conn, uid, "c1").get("pendingQuestion") is None


@pytest.mark.asyncio
async def test_builtin_write_requires_confirm_and_resume(conn, uid, monkeypatch, tmp_path):
    _canvas(conn, uid)
    assistant_settings.set_confirm_writes(conn, True)
    write_call = ChatResponse(content=[ToolCallBlock(
        id="tc-w", name="FileWrite",
        input=json.dumps({"file_path": "plan.txt", "content": "hello"}))],
        is_last=True, usage=None)
    model = _provider(monkeypatch, [write_call])
    lines = [json.loads(line) async for line in assistant_chat.run_chat(
        conn, str(tmp_path), uid, "c1", "aabbccdd11223344", "写文件",
        turn_input={"permission_mode": "canvas"})]
    confirm = [line for line in lines if line["type"] == "require_confirm"]
    assert len(confirm) == 1 and confirm[0]["toolCalls"][0]["name"] == "FileWrite"
    end = lines[-1]
    assert end["pendingConfirm"]["toolCalls"][0]["id"] == "tc-w"
    session_id = end["sessionId"]
    target = assistant_workspace.default_root(str(tmp_path), uid) / "plan.txt"
    assert not target.exists()

    # 刷新/切回会话后仍能读到停泊的写操作确认，停泊期间新消息被拦下。
    from opendesign_backend.domains.assistant_engine import assistant_sessions
    parked_history = assistant_sessions.history(conn, uid, "c1")
    assert parked_history["pendingConfirm"]["toolCalls"][0]["id"] == "tc-w"

    # 解释接口只调用模型，不执行工具。
    explained = await assistant_chat.explain_confirmation(
        conn, str(tmp_path), uid, "", "c1", [{"name": "FileWrite", "input": confirm[0]["toolCalls"][0]["input"]}])
    assert explained["explanation"] == "完成"
    assert not target.exists()

    final = ChatResponse(content=[TextBlock(text="已写入")], is_last=True, usage=None)
    model = _provider(monkeypatch, [final])
    # 停泊期间新消息不调用模型，直接提示先处理确认卡片。
    blocked = [json.loads(line) async for line in assistant_chat.run_chat(
        conn, str(tmp_path), uid, "c1", "ccddeeff11223344", "另起话题",
        turn_input={"permission_mode": "canvas"})]
    assert blocked[-1]["type"] == "turn_end" and blocked[-1]["errorReason"] == "confirm_pending"
    assert model.cnt == 0
    resumed = [json.loads(line) async for line in assistant_chat.run_confirm(
        conn, str(tmp_path), uid, "c1", "bbccddee11223344", session_id,
        [{"id": "tc-w", "confirmed": True}])]
    assert resumed[-1]["type"] == "turn_end" and resumed[-1]["status"] == "done"
    assert target.read_text(encoding="utf-8") == "hello"
    assert assistant_sessions.history(conn, uid, "c1").get("pendingConfirm") is None


@pytest.mark.asyncio
async def test_compression_event_and_memory_tree_reveal(conn, uid, monkeypatch, tmp_path):
    _canvas(conn, uid)
    final = ChatResponse(content=[TextBlock(text="收到")], is_last=True, usage=None)
    _provider(monkeypatch, [final])
    lines = [json.loads(line) async for line in assistant_chat.run_chat(
        conn, str(tmp_path), uid, "c1", "aabbccdd11223344", "你好",
        turn_input={"permission_mode": "canvas"})]
    assert lines[-1]["status"] == "done"

    root = assistant_memory.long_term_dir(str(tmp_path), uid, "director")
    (root / "prefs").mkdir(parents=True, exist_ok=True)
    (root / "MEMORY.md").write_text("# 索引\n", encoding="utf-8")
    (root / "prefs" / "style.md").write_text(
        "---\nname: 风格\ndescription: 偏好\n---\n喜欢冷色调\n", encoding="utf-8")
    status = assistant_memory.long_term_status(str(tmp_path), uid, "director")
    assert status["rootPath"] == str(root.resolve())
    kinds = {node["kind"] for node in status["tree"]}
    assert "folder" in kinds and "file" in kinds, status["tree"]
    folder = next(node for node in status["tree"] if node["kind"] == "folder")
    assert folder["name"] == "prefs" and folder["children"][0]["path"] == "prefs/style.md"
    revealed = assistant_memory.long_term_reveal(
        str(tmp_path), uid, "director", "prefs/style.md")
    assert revealed["kind"] == "file" and revealed["path"].endswith("style.md")
    for bad in ("../outside.md", "/etc/passwd"):
        with pytest.raises(assistant_memory.MemoryError):
            assistant_memory.long_term_reveal(str(tmp_path), uid, "director", bad)

@pytest.mark.asyncio
async def test_team_edit_member_write_confirm_parks_and_resumes(tmp_path):
    from opendesign_backend.domains.assistant_engine.agent_registry import participant_name
    from opendesign_backend.domains.assistant_engine.agentscope_adapter import AgentScopeTeamEngine
    from opendesign_backend.domains.assistant_engine.engine_port import ParticipantSpec, ToolSpec

    written = []

    async def write_handler(**kwargs):
        written.append(kwargs)
        return "ok"

    write_tool = ToolSpec(
        name="FileWrite", description="write", read_only=False,
        input_schema={"type": "object", "properties": {
            "file_path": {"type": "string"}, "content": {"type": "string"}},
            "required": ["file_path", "content"]},
        handler=write_handler)
    member_name = participant_name("writer", "member")
    leader = ParticipantSpec(
        agent_id="leader", asc_name="leader_director", display_name="组长",
        system_prompt="你是组长", tools=(), model=ScriptedModel([
            ChatResponse(content=[ToolCallBlock(
                id="assign-1", name="TeamAssign",
                input=json.dumps({"member": member_name, "prompt": "写文件"}))],
                is_last=True, usage=None),
            ChatResponse(content=[TextBlock(text="成员已写入")], is_last=True, usage=None),
        ]))
    member = ParticipantSpec(
        agent_id="writer", asc_name=member_name, display_name="写入成员",
        system_prompt="你是成员", tools=(write_tool,), model=ScriptedModel([
            ChatResponse(content=[ToolCallBlock(
                id="write-1", name="FileWrite",
                input=json.dumps({"file_path": "a.txt", "content": "hi"}))],
                is_last=True, usage=None),
            ChatResponse(content=[TextBlock(text="写好了")], is_last=True, usage=None),
        ]))
    engine = AgentScopeTeamEngine(leader, [member], confirm_writes=True, snapshot_hash="team-h")
    events = [event async for event in engine.reply_stream("写文件")]
    confirms = [event for event in events if event.kind == "require_confirm"]
    assert len(confirms) == 1
    assert confirms[0].data["participant"] == "member"
    assert confirms[0].data["agent_id"] == "writer"
    assert confirms[0].data["agent_name"] == "写入成员"
    assert confirms[0].data["tool_calls"][0]["name"] == "FileWrite"
    assert written == []
    parked = engine.parked_tool_calls()
    assert any(call["id"] == "write-1" and call["participant"] == "member" for call in parked)
    reply_id = confirms[0].data["reply_id"]

    resumed = [event async for event in engine.resume_confirm(
        reply_id, [{"id": "write-1", "confirmed": True}])]
    assert written == [{"file_path": "a.txt", "content": "hi"}]
    assert any(event.kind == "delegate" and event.data.get("phase") == "end"
               and event.data.get("status") == "completed" for event in resumed)


@pytest.mark.asyncio
async def test_team_leader_ask_user_external_park_and_resume():
    from opendesign_backend.domains.assistant_engine.agentscope_adapter import AgentScopeTeamEngine
    from opendesign_backend.domains.assistant_engine.engine_port import ParticipantSpec, ToolSpec

    q = {"questions": [{"question": "方向？", "header": "方向",
                        "options": [{"label": "A", "description": "a"},
                                    {"label": "B", "description": "b"}],
                        "multi_select": False}]}
    ask = ToolSpec(name="AskUser", description="ask", read_only=True, external=True,
                   input_schema={}, handler=None)
    leader = ParticipantSpec(
        agent_id="leader", asc_name="leader_director", display_name="组长",
        system_prompt="你是组长", tools=(ask,), model=ScriptedModel([
            ChatResponse(content=[ToolCallBlock(id="ask-1", name="AskUser",
                                               input=json.dumps(q, ensure_ascii=False))],
                         is_last=True, usage=None),
            ChatResponse(content=[TextBlock(text="收到方向")], is_last=True, usage=None),
        ]))
    member = ParticipantSpec(
        agent_id="m1", asc_name="member_m1", display_name="成员",
        system_prompt="你是成员", tools=(), model=ScriptedModel([[TextBlock(text="ok")]]))
    engine = AgentScopeTeamEngine(leader, [member], snapshot_hash="team-h2")
    events = [event async for event in engine.reply_stream("先问我")]
    asks = [event for event in events if event.kind == "require_external"]
    assert len(asks) == 1 and asks[0].data["tool_calls"][0]["name"] == "AskUser"
    assert asks[0].data["participant"] == "leader"
    parked = engine.parked_tool_calls()
    assert parked and parked[0]["name"] == "AskUser" and parked[0]["participant"] == "leader"
    resumed = [event async for event in engine.resume_external(
        asks[0].data["reply_id"],
        [{"id": "ask-1", "name": "AskUser", "state": "success",
          "answers": [{"question": "方向？", "selected": ["A"], "other": None}]}])]
    assert any(event.kind == "text_delta" and "收到方向" in event.data["delta"] for event in resumed)


def test_team_per_member_tool_configuration(conn, uid, tmp_path):
    _canvas(conn, uid)
    member_edit = agent_registry.create_agent(
        conn, uid, {"name": "写入成员", "toolMode": "edit",
                    "toolIds": ["builtin:FileWrite", "canvas.node.update"]}, data_dir=str(tmp_path))
    member_read = agent_registry.create_agent(
        conn, uid, {"name": "只读成员", "toolMode": "read"}, data_dir=str(tmp_path))
    leader = agent_registry.create_agent(
        conn, uid, {"name": "组长", "toolMode": "edit",
                    "teamMemberIds": [member_edit.agent_id, member_read.agent_id]},
        data_dir=str(tmp_path))
    members = agent_registry.resolve_team(conn, uid, leader)
    assert [member.agent_id for member in members] == [member_edit.agent_id, member_read.agent_id]
    provider = {"model": "m", "baseUrl": "http://x", "apiKey": "k", "protocol": "chat-completion"}
    monkeypatch_model = ScriptedModel([[TextBlock(text="ok")]])
    import opendesign_backend.domains.assistant_engine.assistant_chat as chat
    original = chat.build_model
    chat.build_model = lambda provider, reserve_request=None: ScriptedModel([[TextBlock(text="ok")]])
    try:
        engine, _budget, _reserve = chat._construct_engine(
            conn, str(tmp_path), uid, "c1", "s1", "t1", leader, members,
            "canvas", False, None, None, provider, lambda *args: None,
            confirm_writes=True, allow_generation=False, allow_proposals=True)
        leader_names = {spec.name for spec in engine._translator.leader_spec.tools}
        member_specs = engine._translator.member_specs
        edit_names = {spec.name for spec in member_specs[agent_registry.participant_name(member_edit.agent_id, "member")].tools}
        read_names = {spec.name for spec in member_specs[agent_registry.participant_name(member_read.agent_id, "member")].tools}
        assert "FileWrite" in edit_names and "canvas.node.update" in edit_names
        assert "Bash" not in edit_names and "AskUser" not in edit_names
        assert not ({"FileWrite", "Bash", "FileEdit", "canvas.node.update"} & read_names)
        assert {"Read", "Glob", "Grep"} <= read_names
        assert "AskUser" in leader_names and "FileWrite" in leader_names
    finally:
        chat.build_model = original


@pytest.mark.asyncio
async def test_memory_compress_instructions_and_budget(conn, uid, tmp_path, monkeypatch):
    from opendesign_backend.domains.assistant_engine import assistant_agent_state, turn_budget as tb
    _canvas(conn, uid)
    final = ChatResponse(content=[TextBlock(text="收到")], is_last=True, usage=None)
    _provider(monkeypatch, [final])
    lines = [json.loads(line) async for line in assistant_chat.run_chat(
        conn, str(tmp_path), uid, "c1", "aabbccdd11223344", "你好",
        turn_input={"permission_mode": "canvas"})]
    session_id = lines[-1]["sessionId"]
    captured = {}
    from opendesign_backend.domains.assistant import provider as provider_mod
    provider = {"model": "m", "baseUrl": "http://x", "apiKey": "k", "protocol": "chat-completion"}
    monkeypatch.setattr(provider_mod, "resolve_assistant_provider", lambda data_dir: (provider, ""))

    async def fake_compress(model, prompt, blob, *, instructions="", force=True):
        captured["instructions"] = instructions
        return {"blob": blob, "before": {"messageCount": 3, "estimatedTokens": 30},
                "after": {"messageCount": 1, "estimatedTokens": 10}, "compressed": True}

    from opendesign_backend.domains.assistant_engine import agentscope_adapter
    original_compress = agentscope_adapter.compress_memory
    monkeypatch.setattr(agentscope_adapter, "compress_memory", fake_compress)
    result = await assistant_memory.compress(
        conn, str(tmp_path), uid, "c1", session_id, "director", instructions="保留分镜计划")
    assert result["compressed"] is True and captured["instructions"] == "保留分镜计划"

    (tmp_path / tb.TOTAL_FILENAME).write_text(json.dumps({"limit": 1, "used": 1}), encoding="utf-8")
    monkeypatch.setenv(tb.TOTAL_ENV, "1")
    monkeypatch.setattr(agentscope_adapter, "compress_memory", original_compress)
    from opendesign_backend.domains.assistant_engine import agentscope_adapter as adapter
    monkeypatch.setattr(assistant_chat, "build_model",
                        lambda p, reserve_request=None: adapter.BudgetedChatModel(
                            ScriptedModel([final]), reserve_request))
    with pytest.raises(assistant_memory.MemoryError) as err:
        await assistant_memory.compress(
            conn, str(tmp_path), uid, "c1", session_id, "director", instructions="再压一次")
    assert err.value.reason == "budget_exceeded" and err.value.status == 429


@pytest.mark.asyncio
async def test_confirm_reject_does_not_execute(conn, uid, monkeypatch, tmp_path):
    _canvas(conn, uid)
    assistant_settings.set_confirm_writes(conn, True)
    write_call = ChatResponse(content=[ToolCallBlock(
        id="tc-w2", name="FileWrite",
        input=json.dumps({"file_path": "denied.txt", "content": "no"}))],
        is_last=True, usage=None)
    _provider(monkeypatch, [write_call])
    lines = [json.loads(line) async for line in assistant_chat.run_chat(
        conn, str(tmp_path), uid, "c1", "aabbccdd11223344", "写文件",
        turn_input={"permission_mode": "canvas"})]
    session_id = lines[-1]["sessionId"]
    final = ChatResponse(content=[TextBlock(text="已拒绝")], is_last=True, usage=None)
    _provider(monkeypatch, [final])
    resumed = [json.loads(line) async for line in assistant_chat.run_confirm(
        conn, str(tmp_path), uid, "c1", "bbccddee11223344", session_id,
        [{"id": "tc-w2", "confirmed": False}])]
    assert resumed[-1]["type"] == "turn_end" and resumed[-1]["status"] == "done"
    assert not (assistant_workspace.default_root(str(tmp_path), uid) / "denied.txt").exists()
    # 重复确认没有待确认调用 → confirm_not_parked
    again = [json.loads(line) async for line in assistant_chat.run_confirm(
        conn, str(tmp_path), uid, "c1", "ccddeeff11223344", session_id,
        [{"id": "tc-w2", "confirmed": True}])]
    assert again[-1]["errorReason"] == "confirm_not_parked"


def test_context_compressed_event_projection():
    from opendesign_backend.domains.assistant_engine.assistant_chat import _Projector
    from opendesign_backend.domains.assistant_engine.engine_port import EngineEvent
    proj = _Projector("s1", "t1")
    payloads = list(proj.project(EngineEvent("context_compressed", {
        "before": {"messageCount": 8, "estimatedTokens": 8000, "hasSummary": False, "summaryLength": 0},
        "after": {"messageCount": 3, "estimatedTokens": 2500, "hasSummary": True, "summaryLength": 600},
    })))
    assert payloads == [{"type": "context_compressed",
                         "before": {"messageCount": 8, "estimatedTokens": 8000, "hasSummary": False, "summaryLength": 0},
                         "after": {"messageCount": 3, "estimatedTokens": 2500, "hasSummary": True, "summaryLength": 600}}]
    assert proj.turn_end()["contextCompressions"] == payloads


def test_workspace_and_reveal_routes(tmp_path):
    from fastapi.testclient import TestClient
    from opendesign_backend.api.app import create_app
    from opendesign_backend.config import Config
    from opendesign_backend.runtime.credentials import ensure_owner_token

    class _LazyApp:
        def __init__(self, data_dir):
            self.data_dir = data_dir
            self._app = None

        async def __call__(self, scope, receive, send):
            if self._app is None:
                self._app = create_app(Config().with_defaults(), self.data_dir)
            await self._app(scope, receive, send)

    with TestClient(_LazyApp(str(tmp_path)), base_url="http://127.0.0.1",
                    client=("127.0.0.1", 12345)) as client:
        owner = ensure_owner_token(str(tmp_path))
        issued = client.post("/api/assistant/ui-session", headers={"X-Opendesign-Owner": owner})
        assert issued.status_code == 200, issued.text
        client.headers["X-Opendesign-Ui-Session"] = issued.json()["data"]["token"]
        project = tmp_path / "project"
        project.mkdir()
        saved = client.put("/api/assistant/workspace", json={"roots": [str(project)]})
        assert saved.status_code == 200, saved.text
        assert saved.json()["data"]["configured"] == [str(project.resolve())]
        roots = client.get("/api/assistant/workspace")
        assert roots.status_code == 200 and str(project.resolve()) in roots.json()["data"]["roots"]
        bad = client.put("/api/assistant/workspace", json={"roots": ["relative"]})
        assert bad.status_code == 400
        # 默认工作区文件可被 @ 引用列出
        default = assistant_workspace.default_root(str(tmp_path), saved.json()["data"]["roots"][0].split("/")[-1])
        files = client.get("/api/assistant/workspace/files")
        assert files.status_code == 200 and "files" in files.json()["data"]
        created = client.post("/api/assistant/memory/long-term/clear", json={"agentId": "director"})
        assert created.status_code == 200, created.text
        status = client.get("/api/assistant/memory/long-term", params={"agentId": "director"})
        assert status.status_code == 200 and status.json()["data"]["rootPath"]
        reveal = client.post("/api/assistant/memory/long-term/reveal",
                             json={"agentId": "director", "path": ""})
        assert reveal.status_code == 200, reveal.text
        assert reveal.json()["data"]["kind"] == "directory"
        escape = client.post("/api/assistant/memory/long-term/reveal",
                             json={"agentId": "director", "path": "../../etc"})
        assert escape.status_code == 400


@pytest.mark.asyncio
async def test_ask_user_cancel_resolves_parked_state(conn, uid, monkeypatch, tmp_path):
    _canvas(conn, uid)
    q = {"questions": [{"question": "要哪个？", "header": "选择",
                        "options": [{"label": "A", "description": "a"},
                                    {"label": "B", "description": "b"}],
                        "multi_select": False}]}
    park = ChatResponse(content=[ToolCallBlock(id="tc-cancel", name="AskUser",
                                               input=json.dumps(q, ensure_ascii=False))],
                        is_last=True, usage=None)
    _provider(monkeypatch, [park])
    lines = [json.loads(line) async for line in assistant_chat.run_chat(
        conn, str(tmp_path), uid, "c1", "aabbccdd11223344", "先问我",
        turn_input={"permission_mode": "canvas"})]
    session_id = lines[-1]["sessionId"]
    final = ChatResponse(content=[TextBlock(text="已取消，当前未做修改")], is_last=True, usage=None)
    _provider(monkeypatch, [final])
    cancelled = [json.loads(line) async for line in assistant_chat.run_answer(
        conn, str(tmp_path), uid, "c1", "bbccddee11223344", session_id, [], cancel=True)]
    assert cancelled[-1]["type"] == "turn_end" and cancelled[-1]["status"] == "done"
    assert "pendingQuestion" not in cancelled[-1]
    row = conn.execute("SELECT parked_tool_calls_json FROM assistant_agent_states WHERE session_id=?",
                       (session_id,)).fetchone()
    assert not json.loads(row[0] or "[]")


@pytest.mark.asyncio
async def test_team_compression_compresses_members_and_keeps_plan():
    from types import SimpleNamespace
    from agentscope.credential import OpenAICredential
    from agentscope.message import UserMsg
    from agentscope.model import ChatModelBase, FinishedReason
    from agentscope.state import AgentState, Task
    from pydantic import SecretStr
    from opendesign_backend.domains.assistant_engine.agentscope_adapter import compress_memory

    class StubModel(ChatModelBase):
        def __init__(self):
            super().__init__(credential=OpenAICredential(api_key=SecretStr("t")), model="stub",
                             parameters=ChatModelBase.Parameters(), stream=False, context_size=1000)

        async def count_tokens(self, messages, tools=None):
            return 10 ** 6

        async def generate_structured_output(self, messages=None, structured_model=None, **kwargs):
            return SimpleNamespace(finished_reason=FinishedReason.COMPLETED, usage=None, content={
                "task_overview": "团队任务", "current_state": "已压缩",
                "important_discoveries": "无", "next_steps": "继续",
                "context_to_preserve": "计划步骤",
            })

    def state_with(messages, task_title=""):
        state = AgentState()
        state.context = [UserMsg(name="user", content=f"{messages}") for _ in range(3)]
        if task_title:
            state.tasks_context.tasks.append(Task(id="1", subject=task_title, description="保持", metadata={}))
        return state

    leader_state = state_with("领导消息", "保持计划")
    member_state = state_with("成员消息")
    blob = {
        "engine": "agentscope-team", "engine_version": "test",
        "state": leader_state.model_dump(mode="json"),
        "team": {"snapshotHash": "h", "members": {"member_m1": member_state.model_dump(mode="json")}},
    }
    result = await compress_memory(StubModel(), "系统提示", blob)
    assert result["compressed"] is True
    assert result["after"]["messageCount"] < result["before"]["messageCount"]
    leader_after = AgentState.model_validate(result["blob"]["state"])
    member_after = AgentState.model_validate(result["blob"]["team"]["members"]["member_m1"])
    assert leader_after.summary and member_after.summary
    assert len(member_after.context) < 3
    assert leader_after.tasks_context.tasks[0].subject == "保持计划"
