"""把授权范围内的节点草稿拆成最多八项的画布操作。每批独立走原有鉴权、修订与回执。"""
from dataclasses import replace
import hashlib
import json
import re

from ...runtime.dbutil import _tx
from ..operations import store
from .assistant_tools import _current_tool_call
from .design_scope import valid_position


def _digest(value):
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode()).hexdigest()


def _reserve(conn, identity, drafts):
    digest = _digest(drafts)
    with _tx(conn):
        conn.execute("INSERT OR IGNORE INTO assistant_design_batches VALUES (?,?,?,?,?,?)",
                     (*identity, digest))
        row = conn.execute(
            "SELECT draft_hash FROM assistant_design_batches WHERE user_id=? AND canvas_id=? "
            "AND session_id=? AND agent_id=? AND batch_key=?", identity).fetchone()
        if not row or row[0] != digest:
            raise ValueError("批次内容已变化，请检查先前已创建的节点")


def _readback(scope, created, drafts):
    doc = scope.read_canvas()
    by_id = {node["id"]: node for node in doc["nodes"]}
    rows = []
    changed = []
    for item, draft in zip(created, drafts):
        node = by_id.get(item["id"])
        if not node:
            raise ValueError("已写入节点不再存在，请核对手动改动，不自动重建")
        fields = [field for field in ("type", "title", "prompt")
                  if (node.get(field) or "") != (draft.get(field) or "")]
        if fields:
            changed.append({"id": item["id"], "fields": fields})
        rows.append({key: node.get(key) for key in ("id", "title", "type")})
    return {"canvasId": scope.canvas_id, "revision": doc["revision"], "created": rows, "manualChanges": changed}


def _draft_fields(draft):
    """兼容模型常用的正文字段，但不透传嵌套对象和插件参数。"""
    data = draft.pop("data", {})
    if not isinstance(data, dict) or set(data) - {"title", "prompt", "content", "body"}:
        raise ValueError("data 只接受标题和正文，请用 title 和 prompt 传入文本")
    if "position" in draft and not valid_position(draft["position"]):
        raise ValueError("position 需要数字坐标 x 和 y，也可以省略以自动排版")
    for name, keys in (("title", ("title",)), ("prompt", ("prompt", "body", "content"))):
        values = [src.pop(k) for src in (draft, data) for k in keys if k in src]
        if values:
            if not all(isinstance(v, str) and v == values[0] for v in values):
                raise ValueError(f"节点 {name} 需要唯一的文本值，请检查重复字段")
            draft[name] = values[0]
    if set(draft) - {"type", "title", "prompt", "position"}:
        raise ValueError("节点仅支持 type、title、prompt、position 和 tempId")
    return draft


def batch_tool(tool, conn, user_id, session_id, scope, op):
    """扩展新设计助手的建节点工具。应用层拆批，不修改公共画布接口。"""
    schema = json.loads(json.dumps(tool.input_schema))
    schema["properties"]["batchKey"] = {
        "type": "string", "description": "同一交付的稳定代号，使用字母、数字、横线或下划线。重试保持不变。"}
    types = ["text", "image", "video", "audio"] if {"canvas.node.configure", "canvas.generation.propose"}.intersection(scope.agent.tool_ids) else ["text"]
    schema["properties"]["nodes"].update(minItems=1, maxItems=64, items={
        "type": "object", "additionalProperties": False, "required": ["type"],
        "properties": {"type": {"type": "string", "enum": types}, "title": {"type": "string"},
                       "prompt": {"type": "string", "description": "文本正文或媒体生成提示词"},
                       "content": {"type": "string"}, "body": {"type": "string"},
                       "data": {"type": "object", "additionalProperties": False,
                                "properties": {k: {"type": "string"} for k in ("title", "body", "content", "prompt")}},
                       "tempId": {"type": "string", "pattern": "^[a-zA-Z0-9_-]{1,64}$"},
                       "position": {"type": "object", "required": ["x", "y"], "additionalProperties": False,
                                    "properties": {"x": {"type": "number"}, "y": {"type": "number"}}}}})

    async def create(**args):
        key = args.pop("batchKey", None)
        drafts = args.get("nodes")
        if not isinstance(drafts, list) or not 1 <= len(drafts) <= 64:
            raise ValueError("一次提交 1 至 64 个草稿节点")
        aliases = {}
        normalized = []
        for i, draft in enumerate(drafts):
            if not isinstance(draft, dict):
                raise ValueError("节点草稿格式错误")
            draft = draft.copy()
            if "tempId" in draft:
                alias = draft.pop("tempId")
                if (not isinstance(alias, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", alias)
                        or alias in aliases):
                    raise ValueError("临时 ID 重复或格式无效")
                aliases[alias] = i
            normalized.append(_draft_fields(draft))

        operation_ids = []
        reused = []

        def read_result(created):
            result = _readback(scope, created, normalized)
            result.update(operationIds=operation_ids, reusedIds=reused)
            result["nodeMap"] = {alias: created[i]["id"] for alias, i in aliases.items()}
            return json.dumps(result, ensure_ascii=False)

        automatic = key is None and len(drafts) <= 8
        if automatic:
            # 保留独立命名空间，调用 ID、临时别名及画布修订号均不属于草稿内容。
            key = "auto:" + _digest(normalized)
        elif not isinstance(key, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", key):
            raise ValueError("请指定稳定批次代号 batchKey")
        if set(args) - {"nodes", "canvasId", "expectedRevision"} or type(args.get("expectedRevision")) is not int:
            raise ValueError("批次参数或修订号无效")
        args.setdefault("canvasId", scope.canvas_id)
        chunks = [normalized[i:i+8] for i in range(0, len(drafts), 8)]
        for chunk in chunks:
            denied = scope.allows(op, json.dumps({**args, "nodes": chunk}).encode())
            if denied:
                raise denied
        identity = (user_id, scope.canvas_id, session_id, scope.agent.agent_id, key)
        _reserve(conn, identity, normalized if automatic else drafts)
        created = []
        for i, chunk in enumerate(chunks):
            stable_id = "draft-" + _digest(identity)[:32] + "-" + str(i)
            operation_ids.append(f"{session_id}:{stable_id}")
            existing = store._row(conn, user_id, operation_ids[-1])
            if existing:
                if existing["op"] != op.id or existing["status"] != "succeeded":
                    raise ValueError("已有操作未核实，暂停本批次")
                result = json.loads(existing["result_json"])
            else:
                current = _readback(scope, created, normalized)
                if current["revision"] != args["expectedRevision"]:
                    raise ValueError("画布修订已变化，请重新读取并核对已创建节点")
                token = _current_tool_call.set(stable_id)
                try:
                    result = json.loads(await tool.handler(**{**args, "nodes": chunk}))
                finally:
                    _current_tool_call.reset(token)
                args["expectedRevision"] = result["revision"]
            if len(result["created"]) != len(chunk):
                raise ValueError("回执的节点数不符，请核对画布")
            if existing:
                reused.extend(item["id"] for item in result["created"])
            created.extend(result["created"])
            # 本轮成功的新建结果可立即配置和提案。跨轮复用的旧节点不自动授权。
            if not existing:
                scope.selected = scope.selected.union(item["id"] for item in result["created"])
        return read_result(created)

    return replace(tool, input_schema=schema, handler=create,
                   description="创建草稿节点，正文或生成提示词放在 prompt，省略 position 自动排版。tempId 可选且唯一，返回 nodeMap。同一会话相同原稿自动复用。另建副本或超过 8 项须指定 batchKey。重试保留原代号和完整原稿，核对 manualChanges，不覆盖手改。")
