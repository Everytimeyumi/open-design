"""canvas 节点级 ops。

经文档突变模式（读 doc→改 nodes/connections→commit revision CAS）。node.update
局部 patch（title/prompt/content/pluginData）；nodes.create 批量建节点（1-8，服务端
分配 id）；edge.create 连线（节点存在/无自环/重复检测）。完整能力校验随 B3 后续。
"""
import math
import secrets

from .ops_read import _decode, _map_domain_error
from ..operations.errors import invalid_arg, not_found
from ..operations.registry import Op

# 与前端 NODE_DEFAULT_SIZE 对齐：助手建节点时补上可渲染尺寸并自动排布，避免所有节点叠在原点。
_NODE_DEFAULT_SIZE = {
    "image": (720, 405),
    "text": (350, 350),
    "drawing": (440, 300),
    "script": (920, 360),
    "skill": (360, 220),
    "config": (480, 390),
    "video": (720, 405),
    "audio": (320, 320),
    "frame": (760, 520),
    "reusable-workflow": (1180, 1030),
    "workflow-control": (1100, 180),
    "markdown": (420, 320),
    "svg": (420, 320),
    "html": (520, 380),
    "panorama": (520, 300),
    "compare": (520, 320),
    "chart": (480, 320),
    "colorgrade": (420, 360),
    "media-conversion": (480, 460),
    "upscale": (420, 240),
    "batch-table": (1280, 560),
    "director": (640, 640),
}
_FALLBACK_NODE_SIZE = (420, 320)
_GRID_GAP = 40
_CANVAS_MARGIN = 80


def _positive_size(value, fallback):
    if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
        return int(value) if float(value).is_integer() else value
    return fallback


def _node_position(node):
    pos = node.get("position") if isinstance(node, dict) else None
    if not isinstance(pos, dict):
        return None
    x, y = pos.get("x"), pos.get("y")
    if isinstance(x, (int, float)) and not isinstance(x, bool) and isinstance(y, (int, float)) and not isinstance(y, bool):
        return x, y
    return None


def _node_size(node, defaults=None):
    fallback = defaults or _NODE_DEFAULT_SIZE.get(node.get("type") or "image", _FALLBACK_NODE_SIZE)
    return (
        _positive_size(node.get("width"), fallback[0]),
        _positive_size(node.get("height"), fallback[1]),
    )


def _auto_place_new_nodes(drafts, existing_nodes):
    """把新节点成组排到现有内容右侧；显式给了 position 的草稿沿用调用方坐标。"""
    sizes = []
    for draft in drafts:
        defaults = _NODE_DEFAULT_SIZE.get(draft.get("type") or "image", _FALLBACK_NODE_SIZE)
        sizes.append(_node_size(draft, defaults))
    bounds = []
    for node in existing_nodes:
        if not isinstance(node, dict):
            continue
        pos = _node_position(node) or (0, 0)
        width, height = _node_size(node)
        bounds.append((pos[0], pos[1], pos[0] + width, pos[1] + height))
    if bounds:
        start_x = max(item[2] for item in bounds) + _GRID_GAP
        start_y = min(item[1] for item in bounds)
    else:
        start_x = start_y = _CANVAS_MARGIN
    count = len(drafts)
    columns = min(count, max(1, math.ceil(math.sqrt(count))))
    col_widths = [0] * columns
    for index, (width, _height) in enumerate(sizes):
        col = index % columns
        col_widths[col] = max(col_widths[col], width)
    placements = [None] * count
    y = start_y
    for start in range(0, count, columns):
        row = list(range(start, min(start + columns, count)))
        row_height = max(sizes[index][1] for index in row)
        x = start_x
        for col, index in enumerate(row):
            placements[index] = (x, y)
            x += col_widths[col] + _GRID_GAP
        y += row_height + _GRID_GAP
    return sizes, placements


def _find_node(doc, node_id):
    for node in doc.get("nodes") or []:
        if isinstance(node, dict) and node.get("id") == node_id:
            return node
    return None


def _commit(ctx, canvas_id, rev, doc):
    try:
        return ctx.domain.commit_user_canvas_document(ctx.user_id, canvas_id, rev, doc)
    except Exception as err:
        raise _map_domain_error(err)


def _read_doc(ctx, canvas_id):
    try:
        return ctx.domain.user_canvas_project(ctx.user_id, canvas_id)
    except Exception as err:
        raise _map_domain_error(err)


def op_canvas_node_update(ctx, params):
    args = _decode(params)
    canvas_id = (args.get("canvasId") or "").strip()
    node_id = (args.get("nodeId") or "").strip()
    rev = args.get("expectedRevision")
    patch = args.get("patch") or {}
    if not canvas_id or not node_id:
        raise invalid_arg("invalid_params", "canvasId 与 nodeId 必填")
    if not isinstance(patch, dict) or not patch:
        raise invalid_arg("empty_patch", "patch 至少要有一个字段")
    if patch.get("prompt") is not None and patch.get("content") is not None and patch["prompt"] != patch["content"]:
        raise invalid_arg("conflicting_patch_fields", "patch.prompt 与 patch.content 不能同时提交不同内容")
    doc = _read_doc(ctx, canvas_id)
    node = _find_node(doc, node_id)
    if node is None:
        raise not_found("node_not_in_canvas", "节点不属于这个画布")
    for key in ("title", "prompt", "content", "pluginData"):
        if key in patch:
            node[key] = patch[key]
    summary = _commit(ctx, canvas_id, rev, doc)
    return {"canvasId": canvas_id, "nodeId": node_id, "node": node, "revision": summary["revision"]}


def op_canvas_nodes_create(ctx, params):
    args = _decode(params)
    canvas_id = (args.get("canvasId") or "").strip()
    rev = args.get("expectedRevision")
    nodes = args.get("nodes") or []
    if not canvas_id:
        raise invalid_arg("invalid_params", "canvasId 必填")
    if not isinstance(nodes, list) or len(nodes) == 0 or len(nodes) > 8:
        raise invalid_arg("invalid_batch", "nodes 必须是 1..8 项的数组")
    doc = _read_doc(ctx, canvas_id)
    doc_nodes = doc.setdefault("nodes", [])
    sizes, placements = _auto_place_new_nodes(nodes, doc_nodes)
    created = []
    for draft, (width, height), placement in zip(nodes, sizes, placements):
        node_id = "node-" + secrets.token_hex(8)
        explicit = _node_position(draft)
        x, y = explicit if explicit is not None else placement
        node_type = draft.get("type") or "image"
        node = {"id": node_id, "title": draft.get("title") or "", "type": node_type,
                "prompt": draft.get("prompt") or "", "position": {"x": x, "y": y},
                "width": width, "height": height}
        if draft.get("pluginData") is not None:
            node["pluginData"] = draft["pluginData"]
        doc_nodes.append(node)
        created.append({"id": node_id, "title": node["title"], "type": node["type"]})
    summary = _commit(ctx, canvas_id, rev, doc)
    return {"canvasId": canvas_id, "created": created, "revision": summary["revision"]}


def op_canvas_edge_create(ctx, params):
    args = _decode(params)
    canvas_id = (args.get("canvasId") or "").strip()
    from_id = (args.get("fromNodeId") or "").strip()
    to_id = (args.get("toNodeId") or "").strip()
    rev = args.get("expectedRevision")
    if not canvas_id or not from_id or not to_id:
        raise invalid_arg("invalid_params", "canvasId、fromNodeId、toNodeId 必填")
    if from_id == to_id:
        raise invalid_arg("self_loop", "不能把节点连接到自身")
    doc = _read_doc(ctx, canvas_id)
    if _find_node(doc, from_id) is None or _find_node(doc, to_id) is None:
        raise not_found("node_not_in_canvas", "节点不属于这个画布")
    connections = doc.setdefault("connections", [])
    for edge in connections:
        if isinstance(edge, dict) and edge.get("fromNodeId") == from_id and edge.get("toNodeId") == to_id:
            return {"canvasId": canvas_id, "duplicate": True, "created": False,
                    "edgeId": edge.get("id"), "revision": rev}
    edge_id = "edge-" + secrets.token_hex(8)
    connections.append({"id": edge_id, "fromNodeId": from_id, "toNodeId": to_id})
    summary = _commit(ctx, canvas_id, rev, doc)
    return {"canvasId": canvas_id, "duplicate": False, "created": True,
            "edgeId": edge_id, "revision": summary["revision"]}


def register_canvas_node_ops(registry):
    import json
    base = '{"type":"object","properties":{"canvasId":{"type":"string"},"expectedRevision":{"type":"integer"}'
    registry.register(Op(id="canvas.node.update", summary="局部修改节点", scope="canvas",
                         assistant_canvas=True, replay_safe=True,
                         params=(base + ',"nodeId":{"type":"string"},"patch":{"type":"object"}},'
                                 '"required":["canvasId","nodeId","patch","expectedRevision"]}').encode(),
                         handler=op_canvas_node_update))
    registry.register(Op(id="canvas.nodes.create", summary="批量创建画布节点", scope="canvas",
                         assistant_canvas=True, replay_safe=True,
                         params=(base + ',"nodes":{"type":"array","items":{"type":"object"}}},'
                                 '"required":["canvasId","nodes","expectedRevision"]}').encode(),
                         handler=op_canvas_nodes_create))
    registry.register(Op(id="canvas.edge.create", summary="连接两个节点", scope="canvas",
                         assistant_canvas=True, replay_safe=True,
                         params=(base + ',"fromNodeId":{"type":"string"},"toNodeId":{"type":"string"}},'
                                 '"required":["canvasId","fromNodeId","toNodeId","expectedRevision"]}').encode(),
                         handler=op_canvas_edge_create))