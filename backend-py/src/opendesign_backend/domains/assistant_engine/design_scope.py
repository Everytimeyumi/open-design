"""设计助手的首版执行范围。注册表列举和实际调用使用同一个对象。"""
import json
import math

from ..operations.errors import permission_denied

STORYBOARD = {"canvas.script.prepare", "canvas.script.rows.append", "canvas.script.row.update"}
WRITES = STORYBOARD | {"canvas.node.configure", "canvas.node.move", "canvas.node.bind_asset",
          "canvas.edge.create", "canvas.node.update", "canvas.nodes.create", "canvas.generation.propose"}
SUPPORTED = WRITES | {"builtin:AskUser", "canvas.get", "asset.get", "task.get", "model.catalog", "skill.get"}


def valid_position(value):
    """只允许可在画布中表示的有限二维坐标。"""
    return (isinstance(value, dict) and set(value) == {"x", "y"}
            and all(type(v) in (int, float) and abs(v) <= 1e7 and math.isfinite(v)
                    for v in value.values()))


class DesignScope:
    """在既有范围上再限制本轮选区、引用和允许修改的字段。"""

    def __init__(self, base, agent, selected, read_canvas, *, storyboard=False):
        self.storyboard = storyboard
        self.base = base
        self.canvas_id = base.canvas_id
        self.mode = base.mode
        self.agent = agent
        self.selected = frozenset(selected)
        self.read_canvas = read_canvas

    def visible(self, op):
        if op.id in STORYBOARD and not self.storyboard:
            return False
        if op.id not in SUPPORTED or op.id not in self.agent.tool_ids or op.submits_generation:
            return False
        if op.id in WRITES and (self.base.plan_mode or self.mode != "canvas" or self.agent.tool_mode != "edit"):
            return False
        return self.base.visible(op)

    def allows(self, op, params):
        """非选区写、插件字段、间接资源及越权提案一律拒绝。"""
        denied = permission_denied("scope_denied", "超出设计助手的授权范围")
        if not self.visible(op):
            return denied
        try:
            args = json.loads(params)
        except (TypeError, ValueError):
            return denied
        if not isinstance(args, dict) or args.get("canvasId", self.canvas_id) != self.canvas_id:
            return denied
        if op.id in STORYBOARD and not self._storyboard(op.id, args):
            return denied
        if op.id in {"asset.get", "task.get"}:
            key = "assetId" if op.id == "asset.get" else "taskId"
            ids = getattr(self.base, "asset_ids" if key == "assetId" else "task_ids", ())
            if not isinstance(args.get(key), str) or args[key] not in ids:
                return denied
        if op.id == "skill.get":
            pin = tuple(args.get(k) for k in ("skillId", "versionId", "contentHash"))
            if (not all(isinstance(v, str) and v for v in pin) or pin[0] not in self.agent.skill_ids
                    or pin not in self.base.skill_pins):
                return denied
        if op.id == "canvas.generation.propose":
            ids = args.get("nodeIds")
            if not isinstance(ids, list) or not 1 <= len(ids) <= 8 or not all(
                    isinstance(i, str) and i in self.selected for i in ids) or len(set(ids)) != len(ids):
                return denied
        if op.id in ("canvas.node.configure", "canvas.node.move", "canvas.node.bind_asset"):
            target = args.get("nodeId")
            if not isinstance(target, str) or target not in self.selected or type(args.get("expectedRevision")) is not int:
                return denied
            node = next((n for n in self.read_canvas()["nodes"] if n.get("id") == target), None)
            if not node or node.get("type") not in ("text", "image", "video", "audio"):
                return denied
            extra = set(args) - {"canvasId", "expectedRevision", "nodeId"}
            if op.id == "canvas.node.move":
                pos = args.get("position")
                if extra != {"position"} or not valid_position(pos):
                    return denied
            elif op.id == "canvas.node.bind_asset":
                asset = args.get("assetId")
                if (node["type"] == "text" or extra - {"assetId", "resourceId"}
                        or not isinstance(asset, str) or asset not in self.base.asset_ids):
                    return denied
            else:
                fields = {"image": {"prompt", "model", "size", "quality", "transparentBackground", "count"},
                          "video": {"prompt", "model", "size", "seconds", "vquality"},
                          "audio": {"prompt", "model", "audioVoice", "audioFormat"}}
                patch = args.get("patch")
                if (extra != {"kind", "patch"} or args["kind"] != node["type"] or not isinstance(patch, dict)
                        or not patch or set(patch) - fields.get(node["type"], set())):
                    return denied
        if op.id == "canvas.edge.create":
            endpoints = (args.get("fromNodeId"), args.get("toNodeId"))
            if (set(args) - {"canvasId", "expectedRevision", "fromNodeId", "toNodeId"}
                    or type(args.get("expectedRevision")) is not int
                    or not all(isinstance(v, str) and v in self.selected for v in endpoints)
                    or endpoints[0] == endpoints[1]):
                return denied
            existing = {n["id"] for n in self.read_canvas()["nodes"] if n.get("type") in ("text", "image", "video", "audio")}
            if not set(endpoints) <= existing:
                return denied
        if op.id == "canvas.node.update":
            target, patch = args.get("nodeId"), args.get("patch")
            if not isinstance(target, str) or target not in self.selected or not isinstance(patch, dict):
                return denied
            if not patch or set(patch) - {"title", "content", "prompt"} or not all(
                    isinstance(value, str) for value in patch.values()):
                return denied
            node = next((n for n in self.read_canvas().get("nodes", []) if n.get("id") == target), None)
            if not node or node.get("type") not in ("text", "image", "video", "audio"):
                return denied
            if node["type"] != "text" and "canvas.node.configure" not in self.agent.tool_ids:
                return denied
        if op.id == "canvas.nodes.create":
            nodes = args.get("nodes")
            if not isinstance(nodes, list) or not 1 <= len(nodes) <= 8:
                return denied
            if type(args.get("expectedRevision")) is not int:
                return denied
            types = ("text", "image", "video", "audio") if {"canvas.node.configure", "canvas.generation.propose"}.intersection(self.agent.tool_ids) else ("text",)
            for draft in nodes:
                if (not isinstance(draft, dict) or set(draft) - {"type", "title", "prompt", "position"}
                        or draft.get("type") not in types or not all(isinstance(v, str) for k, v in draft.items() if k != "position")
                        or ("position" in draft and not valid_position(draft["position"]))):
                    return denied
        return self.base.allows(op, params)

    def _storyboard(self, name, args):
        if type(args.get("expectedRevision")) is not int:
            return False
        extra = set(args) - {"canvasId", "expectedRevision"}
        current = {}
        if name == "canvas.script.prepare":
            script = args.get("script")
            if (extra != {"script"} or not isinstance(script, dict) or set(script) != {"title", "rows"}
                    or not isinstance(script["title"], str) or not script["title"].strip()):
                return False
            rows = script["rows"]
        else:
            target = args.get("nodeId")
            key = "patches" if name == "canvas.script.row.update" else "rows"
            if extra != {"nodeId", key} or not isinstance(target, str) or target not in self.selected:
                return False
            node = next((n for n in self.read_canvas()["nodes"] if n.get("id") == target), None)
            if not node or node.get("type") != "script":
                return False
            rows = args[key]
            board = (node.get("metadata") or {}).get("storyboard") or {}
            current = {r["id"]: r for r in board.get("rows", []) if isinstance(r, dict) and "id" in r}
        if not isinstance(rows, list) or not 1 <= len(rows) <= 8:
            return False
        fields = {"durationSeconds", "plotDescription", "dialogue", "imageGenerationPrompt", "videoMotionPrompt"}
        for row in rows:
            if not isinstance(row, dict) or not fields.intersection(row):
                return False
            if name == "canvas.script.row.update":
                row_id = row.get("rowId")
                if not isinstance(row_id, str) or row_id not in current or set(row) - fields - {"rowId"}:
                    return False
                for field, binding in (("imageGenerationPrompt", "imageNodeId"), ("videoMotionPrompt", "videoNodeId")):
                    bound = current[row_id].get(binding)
                    if field in row and bound and bound not in self.selected:
                        return False
            elif set(row) - fields:
                return False
            for field, val in row.items():
                if field == "durationSeconds":
                    if type(val) not in (float, int) or not 1 <= val <= 60:
                        return False
                elif not isinstance(val, str):
                    return False
        return True


def preview_modes(cards, key, registry):
    """预演本卡可勾选的工具，保留负责人限制。客户端再与草稿勾选项求交集。"""
    from .agent_registry import effective_permission_mode
    from .assistant_tools import AssistantScope
    from .design_profiles import runtime_agent

    draft = dict(cards[key])
    draft.pop("allowedOps", None)
    draft.pop("leadAccess", None)
    agent = runtime_agent({**cards, key: draft}, key)
    result = {}
    for name in ("canvas", "read", "plan", "storyboard"):
        mode = effective_permission_mode("read-only" if name == "read" else "canvas", agent)
        base = AssistantScope("preview", mode, plan_mode=name == "plan")
        scope = DesignScope(base, agent, [], dict, storyboard=name == "storyboard")
        result[name] = sorted(t for t in agent.tool_ids if t == "builtin:AskUser" or
                              (t in registry.ops and scope.visible(registry.ops[t])))
    return result
