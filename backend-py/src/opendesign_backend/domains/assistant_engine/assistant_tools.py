"""AgentScope 工具 ← ops 注册表（进程内直调，不经 HTTP 桥）。

本模块不 import agentscope（ACL 合同）：opId 注入写成普通异步钩子 ops_acting_hook，
由 agentscope_adapter.OpsActingMiddleware 包成 AgentScope middleware。
opId = session_id:tool_call_id。
"""
import contextvars
import json
import time

from ..operations.identity import Request as OpsRequest, assistant_caller
from ..operations.registry import Registry
from . import assistant_generation_proposals
from .engine_port import ToolSpec

_current_tool_call = contextvars.ContextVar("opendesign_tool_call_id", default="")

# 每 turn 的工具执行日志：turn_end.toolCalls 的来源。
_TOOL_LOGS: dict = {}

# 提案工具（propose）不经过外部停泊，结果要在 turn_end.proposals 里交给界面确认。
_TURN_PROPOSALS: dict = {}


def take_tool_log(turn_id):
    return _TOOL_LOGS.pop(turn_id, [])


def peek_tool_log(turn_id):
    return _TOOL_LOGS.get(turn_id, [])


def record_tool_log(turn_id, entry):
    _TOOL_LOGS.setdefault(turn_id, []).append(entry)
    return entry


def wrap_builtin_specs(turn_id, log_agent, specs):
    """给内置工具（AgentScope Read/Write/Bash 等）套上统一工具日志与错误归档。"""
    wrapped = []
    for spec in specs:
        if spec.external or spec.handler is None:
            wrapped.append(spec)
            continue
        original = spec.handler

        def make(run=original, name=spec.name):
            async def handler(**kwargs):
                tool_call_id = _current_tool_call.get()
                started = time.monotonic()
                try:
                    text = await run(**kwargs)
                except Exception as err:
                    entry = {"tool": name, "args": kwargs, "isError": True,
                             "error": getattr(err, "message", str(err)),
                             "ms": int((time.monotonic() - started) * 1000),
                             "toolCallId": tool_call_id}
                    if log_agent:
                        entry["agent"] = log_agent
                    record_tool_log(turn_id, entry)
                    raise
                entry = {"tool": name, "args": kwargs, "isError": False,
                         "ms": int((time.monotonic() - started) * 1000),
                         "toolCallId": tool_call_id}
                if log_agent:
                    entry["agent"] = log_agent
                record_tool_log(turn_id, entry)
                return text
            return handler

        wrapped.append(ToolSpec(name=spec.name, description=spec.description,
                                input_schema=spec.input_schema, handler=make(),
                                read_only=spec.read_only, external=spec.external))
    return wrapped


def take_turn_proposals(turn_id):
    return _TURN_PROPOSALS.pop(turn_id, [])


async def ops_acting_hook(agent, input_kwargs, next_handler):
    tool_call = input_kwargs.get("tool_call")
    token = _current_tool_call.set(getattr(tool_call, "id", "") or "")
    try:
        async for chunk in next_handler(**input_kwargs):
            yield chunk
    finally:
        _current_tool_call.reset(token)


class CanvasScope:
    """最小助手范围：绑定画布 + canvas 模式。完整范围（素材/任务/技能 pin）随 B11。"""

    def __init__(self, canvas_id, mode="canvas", plan_mode=False):
        self.canvas_id = canvas_id
        self.mode = mode
        self.plan_mode = bool(plan_mode)

    def visible(self, op):
        if self.plan_mode and not op.read_only:
            return False
        return op.assistant_visible(self.mode)

    def allows(self, op, params):
        from ..operations.errors import permission_denied
        if self.plan_mode and not op.read_only:
            return permission_denied("scope_denied", "计划模式只能使用只读工具")
        if not self.canvas_id:
            return permission_denied("scope_denied", "当前会话没有绑定画布")
        if not self.visible(op):
            return permission_denied("scope_denied", "本轮助手权限不允许该操作")
        try:
            args = json.loads(params) if params else {}
        except ValueError:
            args = {}
        if (not op.read_only or op.assistant_proposal) and op.scope == "canvas":
            if (args.get("canvasId") or "") != self.canvas_id:
                return permission_denied("scope_denied", "只能修改当前画布")
        return None


class AssistantScope:
    """完整助手范围：画布+素材/任务/技能 pin+项目引用。"""

    def __init__(self, canvas_id, mode="canvas", asset_ids=(), canvas_ids=(), task_ids=(),
                 skill_pins=(), skill_installed=None, project_reference=None, plan_mode=False):
        self.canvas_id = canvas_id
        self.mode = mode
        self.plan_mode = bool(plan_mode)
        self.asset_ids = set(asset_ids)
        self.canvas_ids = set(canvas_ids)
        self.task_ids = set(task_ids)
        self.skill_pins = set(skill_pins)
        self.skill_installed = skill_installed
        self.project_reference = project_reference

    def visible(self, op):
        if self.plan_mode and not op.read_only:
            return False
        return op.assistant_visible(self.mode)

    def _canvas_allowed(self, cid):
        cid = (cid or "").strip()
        return bool(cid) and (cid == self.canvas_id or cid in self.canvas_ids)

    def _project_ref(self, kind, rid):
        return bool(rid) and self.project_reference is not None and self.project_reference(kind, rid) is None

    def allows(self, op, params):
        from ..operations.errors import permission_denied

        def denied(msg):
            return permission_denied("scope_denied", msg)
        if self.plan_mode and not op.read_only:
            return denied("计划模式只能使用只读工具")
        if not (self.canvas_id or "").strip():
            return denied("当前会话没有绑定画布")
        if not self.visible(op):
            return denied("本轮助手权限不允许该操作")
        try:
            args = json.loads(params) if params else {}
        except ValueError:
            args = {}
        if self.mode != "canvas" and op.id not in ("skill.get", "skill.file", "skill.catalog", "skill.script.run"):
            return None
        if not op.read_only and op.scope == "canvas" and op.id != "skill.script.run":
            return None if (args.get("canvasId") or "") == self.canvas_id else denied("只能修改当前画布")
        oid = op.id
        if oid == "model.catalog":
            return None
        if oid in ("project.media.search", "project.canvas.search"):
            return None if (args.get("canvasId") or "") == self.canvas_id else denied("只能搜索当前画布所属项目")
        if oid in ("skill.catalog", "skill.market.search", "skill.market.get", "skill.market.file"):
            return None
        if oid == "skill.publish.status":
            return None if (args.get("canvasId") or "") == self.canvas_id else denied("只能查看当前画布准备的投稿")
        if oid in ("skill.get", "skill.file"):
            pin = (args.get("skillId") or "", args.get("versionId") or "", args.get("contentHash") or "")
            if pin in self.skill_pins or (self.skill_installed is not None and self.skill_installed(pin)):
                return None
            return denied("只能读取本对话选择或已安装的技能版本")
        if oid == "skill.script.run":
            if self.mode == "read-only":
                return denied("本轮助手只能读取，不能运行技能脚本")
            if self.mode == "canvas" and (args.get("canvasId") or "") != self.canvas_id:
                return denied("只能在当前画布运行技能脚本")
            pin = (args.get("skillId") or "", args.get("versionId") or "", args.get("contentHash") or "")
            return None if pin in self.skill_pins else denied("请先加载或选用该技能，再运行它的脚本")
        if oid == "canvas.get":
            cid = (args.get("canvasId") or "").strip()
            if self._canvas_allowed(cid) or self._project_ref("canvas", cid):
                return None
            return denied("只能读取当前画布或已在界面里引用的画布")
        if oid == "canvas.generation.propose":
            return None if (args.get("canvasId") or "") == self.canvas_id else denied("只能修改当前画布")
        if oid == "asset.get":
            aid = (args.get("assetId") or "").strip()
            if aid in self.asset_ids or self._project_ref("asset", aid):
                return None
            return denied("这个素材与当前画布无关，也没有被本次对话引用")
        if oid in ("media.overview", "media.inspect", "media.check", "media.review"):
            if (args.get("canvasId") or "") != self.canvas_id:
                return denied("只能检查当前画布关联的媒体")
            if args.get("nodeId") and not args.get("assetId"):
                return None
            aid = (args.get("assetId") or "").strip()
            if aid and not args.get("nodeId") and (aid in self.asset_ids or self._project_ref("asset", aid)):
                return None
            return denied("这个媒体未关联到当前画布或本次对话")
        if oid == "task.get":
            return None if (args.get("taskId") or "").strip() in self.task_ids else denied("这个任务与当前画布无关")
        return denied("内置助手不能调用该操作")


def scope_for_turn(conn, user_id, turn_id, canvas_id, mode, plan_mode=False):
    """从 assistant_turns 行加载完整范围（素材/画布/任务/技能 pin）。"""
    from ..assistant import turns as assistant_turns
    row = assistant_turns._row(conn, turn_id)
    if row is None:
        return CanvasScope(canvas_id, mode, plan_mode=plan_mode)
    pins = set()
    for p in assistant_turns._loads_list(row["skill_pins_json"]):
        if isinstance(p, dict):
            pins.add((p.get("skillId") or "", p.get("versionId") or "", p.get("contentHash") or ""))
    return AssistantScope(canvas_id, mode,
                          asset_ids=assistant_turns._loads_list(row["referenced_asset_ids"]),
                          canvas_ids=assistant_turns._loads_list(row["referenced_canvas_ids"]),
                          task_ids=assistant_turns._loads_list(row["associated_task_ids"]),
                          skill_pins=pins, plan_mode=plan_mode)


def build_ops_tools(registry: Registry, conn, user_id, session_id, turn_id, scope, turn_guard=None,
                    *, allow_generation=True, allow_proposals=True, tool_ids=None, log_agent="",
                    plan_mode=False):
    """按权限/白名单投影工具表；团队领导与成员用同一个ops执行器，只收窄可见面。

    plan_mode=True 时只保留只读 ops（写/生成/提交工具一律不进工具表）。
    """
    tools = []
    allowed = set(tool_ids) if tool_ids is not None else None
    for op in registry.ops.values():
        if plan_mode and not op.read_only:
            continue
        if not op.assistant_visible(scope.mode):
            continue
        if allowed is not None and op.id not in allowed:
            continue
        if not allow_generation and op.submits_generation:
            continue
        if not allow_proposals and op.assistant_proposal:
            continue
        schema = json.loads(op.params or b"{}")
        props = schema.get("properties") or {}
        props.pop("operationId", None)
        required = [r for r in (schema.get("required") or []) if r != "operationId"]
        canvas_prop = props.get("canvasId")
        accepts_canvas_id = isinstance(canvas_prop, dict) and bool(scope.canvas_id)
        if accepts_canvas_id:
            canvas_prop["default"] = scope.canvas_id
            canvas_prop["description"] = (canvas_prop.get("description") or "画布 ID") + "；默认使用本轮当前画布"
            required = [r for r in required if r != "canvasId"]
        input_schema = {"type": "object", "properties": props, "required": required}

        def make_handler(op, accepts_canvas_id=accepts_canvas_id):
            op_name = op.id

            async def handler(**kwargs):
                if accepts_canvas_id and not kwargs.get("canvasId"):
                    kwargs["canvasId"] = scope.canvas_id
                tool_call_id = _current_tool_call.get()
                # 只读 op 不注入 opId：注册表会拒「只读 op 携带 opId」。
                idem_key = f"{session_id}:{tool_call_id}" if (tool_call_id and not op.read_only) else ""
                req = OpsRequest(user_id=user_id, op=op_name, op_id=idem_key,
                                 params=json.dumps(kwargs).encode(), caller=assistant_caller(scope),
                                 turn_id=turn_id)
                started = time.monotonic()
                log = _TOOL_LOGS.setdefault(turn_id, [])
                try:
                    # 新模板按实际执行逐步扣减，包括成员的静默调用和新建节点的分批写入。
                    if getattr(scope, "budget", None) is not None:
                        scope.budget.spend_tool_step()
                    result = registry.execute(req, conn, lambda c: _binder(c), turn_guard=turn_guard)
                except Exception as err:
                    entry = {"tool": op_name, "args": kwargs, "isError": True,
                             "error": getattr(err, "message", str(err)),
                             "ms": int((time.monotonic() - started) * 1000), "toolCallId": tool_call_id}
                    if log_agent:
                        entry["agent"] = log_agent
                    log.append(entry)
                    raise
                entry = {"tool": op_name, "args": kwargs, "isError": False,
                         "replayed": bool(result.replayed),
                         "ms": int((time.monotonic() - started) * 1000), "toolCallId": tool_call_id}
                if log_agent:
                    entry["agent"] = log_agent
                log.append(entry)
                if op.assistant_proposal and isinstance(result.result, dict):
                    # 对外只保留公开投影：模型、界面与历史都拿不到费用信息。
                    public = assistant_generation_proposals.public_generation_proposal(result.result)
                    proposal_id = (public.get("proposalId") or "").strip()
                    proposals = _TURN_PROPOSALS.setdefault(turn_id, [])
                    if proposal_id and not any(p.get("proposalId") == proposal_id for p in proposals):
                        proposals.append(public)
                    return json.dumps(public, ensure_ascii=False)
                return json.dumps(result.result, ensure_ascii=False)
            return handler

        tools.append(ToolSpec(name=op.id, description=op.summary, input_schema=input_schema,
                              handler=make_handler(op), read_only=op.read_only,
                              external=op.submits_generation))
    return tools


def _binder(conn):
    from ..canvas.ops_read import CanvasDomain
    return CanvasDomain(conn)