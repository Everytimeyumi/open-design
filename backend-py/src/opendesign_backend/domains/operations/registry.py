"""operations 注册表。

授权发生在回放之前：只读客户端/越界助手/缺身份都不能靠重放拿到别人的结果。
写操作强制 opId 幂等；canvas.task.bind/conversation.message.attach 用 effect key。
op 业务 handler 在 B3+ 逐域注册；本模块提供注册/能力发现/执行框架。
"""
import json
from dataclasses import dataclass, field
from typing import Any, Callable

from ..operations import encode_struct, payload_hash
from .errors import (as_error, conflict, invalid_arg, not_found,
                                permission_denied, read_only_error)
from .identity import (CALLER_ASSISTANT, Request, Result, revision_from_result)
from .store import RunRequest, canonical_json, run_domain

SCOPE_CANVAS = "canvas"
SCOPE_CONVERSATION = "conversation"
SCOPE_WORKSPACE_READ = "workspace_read"


@dataclass
class Context:
    user_id: str = ""
    caller: Any = None
    domain: Any = None
    operation_id: str = ""
    turn_id: str = ""
    store: Any = None


@dataclass
class Op:
    id: str
    summary: str = ""
    read_only: bool = False
    scope: str = ""
    params: bytes = b""
    handler: Callable | None = None
    project_replay: Callable | None = None
    assistant_canvas: bool = False
    assistant_proposal: bool = False
    external_only: bool = False
    submits_generation: bool = False
    replay_safe: bool = False
    replay_unsafe: bool = False

    def assistant_modes(self) -> list:
        if self.external_only:
            return []
        modes = []
        if self.scope != SCOPE_CONVERSATION:
            modes.append("full-access")
        if self.read_only and not self.assistant_proposal:
            modes.append("read-only")
        if self.assistant_canvas:
            modes.append("canvas")
        return modes

    def assistant_visible(self, mode: str) -> bool:
        return mode in self.assistant_modes()

    def write_aware_params(self) -> bytes:
        if self.read_only or not self.params:
            return self.params
        try:
            schema = json.loads(self.params)
        except ValueError:
            return self.params
        if not isinstance(schema, dict):
            return self.params
        properties = schema.get("properties")
        if not isinstance(properties, dict):
            properties = {}
        properties["operationId"] = {
            "type": "string",
            "description": "调用方生成的稳定幂等键；重试同一操作必须复用同一个值，服务端据此回读原结果"}
        schema["properties"] = properties
        required = schema.get("required")
        if not isinstance(required, list):
            required = []
        if "operationId" not in required:
            required = required + ["operationId"]
        schema["required"] = required
        return encode_struct(schema).encode("utf-8")

    def descriptor(self) -> dict:
        replay = "safe" if (self.read_only or self.replay_safe) and not self.replay_unsafe else "unsafe"
        out = {"id": self.id, "summary": self.summary, "readOnly": self.read_only,
               "scope": self.scope, "params": json.loads(self.write_aware_params() or b"{}"),
               "assistantModes": self.assistant_modes(), "replay": replay}
        if self.submits_generation:
            out["submitsGeneration"] = True
        return out


def split_operation_id(params: bytes):
    try:
        obj = json.loads(params)
    except ValueError:
        return params, ""
    if not isinstance(obj, dict) or "operationId" not in obj:
        return params, ""
    raw = obj.pop("operationId")
    if not isinstance(raw, str):
        raise invalid_arg("invalid_params", "operationId 必须是字符串")
    return encode_struct(obj).encode("utf-8"), raw.strip()


def bind_effect_key(params: bytes) -> str:
    try:
        args = json.loads(params)
    except ValueError:
        return ""
    task = (args.get("taskId") or "").strip()
    node = (args.get("nodeId") or "").strip()
    if not task or not node:
        return ""
    return f"attach-node:{task}:{node}:{int(args.get('outputIndex') or 0)}"


def message_effect_key(params: bytes) -> str:
    try:
        args = json.loads(params)
    except ValueError:
        return ""
    task = (args.get("taskId") or "").strip()
    message = (args.get("messageId") or "").strip()
    if not task or not message:
        return ""
    return f"attach-message:{task}:{message}:{int(args.get('outputIndex') or 0)}"


class Registry:
    def __init__(self):
        self.ops: dict[str, Op] = {}

    def register(self, op: Op):
        self.ops[op.id] = op

    def list(self, caller) -> list:
        caller = caller.resolved()
        if not caller.known_kind() or caller.assistant_without_scope():
            return []
        out = []
        for op in self.ops.values():
            if caller.read_only and not op.read_only:
                continue
            if caller.scope is not None and not caller.scope.visible(op):
                continue
            descriptor = op.descriptor()
            if caller.assistant_schema():
                descriptor["params"] = json.loads(op.params or b"{}")
            out.append(descriptor)
        out.sort(key=lambda d: d["id"])
        return out

    def descriptor(self, op_id: str):
        op = self.ops.get(op_id)
        return (op.descriptor(), True) if op else ({}, False)

    def execute(self, req: Request, conn, binder, turn_guard=None, write_tracker=None) -> Result:
        op = self.ops.get((req.op or "").strip())
        if op is None:
            raise not_found("unknown_operation", "未知操作: " + req.op)
        caller = req.resolved_caller()
        if not caller.known_kind():
            raise permission_denied("unknown_caller", "未知调用方身份")
        if caller.assistant_without_scope():
            raise permission_denied("missing_assistant_scope", "内置助手缺少可信范围，不能执行操作")
        if op.external_only and caller.kind == CALLER_ASSISTANT:
            raise permission_denied("scope_denied", "本轮助手权限不允许该操作")
        if caller.read_only and not op.read_only:
            raise read_only_error("read_only_client", "该客户端为只读模式，不能执行写操作: " + op.id)
        if not (req.user_id or "").strip():
            raise invalid_arg("missing_scope", "缺少用户/工作区作用域")
        params = req.params or b"{}"
        op_id = (req.op_id or "").strip()
        if not op.read_only:
            params, schema_op_id = split_operation_id(params)
            if schema_op_id:
                if op_id and op_id != schema_op_id:
                    raise invalid_arg("operation_id_conflict", "opId 与 params.operationId 不一致；一次调用只能提供一个幂等身份")
                op_id = schema_op_id
            if not op_id:
                raise invalid_arg("missing_op_id", "写操作必须提供 opId 作为幂等键")
        if op.id == "canvas.task.bind":
            key = bind_effect_key(params)
            if not key:
                raise invalid_arg("invalid_params", "canvasId、taskId、nodeId 必填")
            if op_id != key:
                raise invalid_arg("effect_identity_mismatch", "写操作 opId 必须是 attach-node:任务:节点:输出序号")
        if op.id == "conversation.message.attach":
            key = message_effect_key(params)
            if not key:
                raise invalid_arg("invalid_params", "conversationId、taskId、messageId 必填")
            if op_id != key:
                raise invalid_arg("effect_identity_mismatch", "写操作 opId 必须是 attach-message:任务:消息:输出序号")
        if op.read_only and (req.op_id or "").strip():
            raise invalid_arg("unexpected_op_id", "只读操作不支持 opId")
        if caller.scope is not None:
            err = caller.scope.allows(op, params)
            if err is not None:
                raise as_error(err)
        if op.read_only:
            op_id = ""
        canonical_hash = payload_hash(op.id, canonical_json(params))
        raw_hash = payload_hash(op.id, params)
        alternate_hash = raw_hash if raw_hash != canonical_hash else ""
        target_canvas = ""
        if not op.read_only:
            try:
                target = json.loads(params)
            except ValueError:
                target = {}
            target_canvas = (target.get("canvasId") or "").strip() if isinstance(target, dict) else ""
            if (req.turn_id or "").strip() and not target_canvas:
                raise invalid_arg("missing_turn_canvas", "助手写入必须指定当前画布")
        domain = binder(conn)
        track_write = (not op.read_only and op.id not in ("skill.script.run", "canvas.external.write.undo")
                       and target_canvas and write_tracker is not None)
        before_raw = {}

        def fn(tx):
            if track_write:
                before_raw["raw"] = write_tracker.read_canvas(tx, req.user_id, target_canvas)
            ctx = Context(user_id=req.user_id, caller=caller, domain=domain,
                          operation_id=op_id, turn_id=req.turn_id)
            value = op.handler(ctx, params)
            return encode_struct(value).encode("utf-8")

        def after_commit(tx):
            if track_write:
                after_raw = write_tracker.read_canvas(tx, req.user_id, target_canvas)
                write_tracker.record(tx, req.user_id, op_id, op.id, target_canvas,
                                     req.turn_id, caller, before_raw.get("raw"), after_raw)

        run_req = RunRequest(user_id=req.user_id, op_id=op_id, op=op.id,
                             payload_hash=canonical_hash, alternate_payload_hash=alternate_hash,
                             turn_id=req.turn_id, canvas_id=target_canvas,
                             caller_kind=caller.kind, client_id=(caller.client_id or "").strip(),
                             client_label=caller.effective_client_label(),
                             turn_guard=turn_guard,
                             after_commit_in_tx=after_commit if track_write else None)
        result_bytes, replayed = run_domain(conn, run_req, fn)
        decoded = json.loads(result_bytes) if result_bytes else None
        if replayed and op.project_replay is not None:
            ctx = Context(user_id=req.user_id, caller=caller, domain=domain)
            projected = op.project_replay(ctx, params, decoded)
            decoded = json.loads(encode_struct(projected).encode("utf-8"))
        return Result(op=op.id, op_id=op_id, replayed=replayed, result=decoded,
                      revision=revision_from_result(decoded), caller=caller.kind)