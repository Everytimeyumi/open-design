"""canvas 编辑 ops。

读画布文档→改 nodes/connections→CommitUserCanvasDocument（revision CAS）。
node.update/nodes.create/edge.create 需 canvas 域节点级方法，随 B3 后续落地。
"""
import math

from .ops_read import CanvasDomain, _decode, _map_domain_error
from ..operations.errors import invalid_arg, not_found
from ..operations.registry import Op


def _finite_position(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) \
        and math.isfinite(value) and abs(value) <= 1e7


def _remove_canvas_edges(doc, matches):
    items = doc.get("connections")
    items = items if isinstance(items, list) else []
    kept, removed = [], []
    for item in items:
        if isinstance(item, dict) and matches(item):
            removed.append(item.get("id") or "")
        else:
            kept.append(item)
    doc["connections"] = kept
    return removed, len(removed) > 0


def edit_canvas(ctx, params, action):
    args = _decode(params)
    canvas_id = (args.get("canvasId") or "").strip()
    rev = args.get("expectedRevision")
    if not canvas_id or isinstance(rev, bool) or not isinstance(rev, int) or rev < 0:
        raise invalid_arg("invalid_params", "canvasId 和有效 expectedRevision 必填")
    node_id = (args.get("nodeId") or "").strip()
    edge_id = (args.get("edgeId") or "").strip()
    if action == "canvas.edge.delete":
        if not edge_id:
            raise invalid_arg("invalid_params", "edgeId 必填")
    elif not node_id:
        raise invalid_arg("invalid_params", "nodeId 必填")
    position = args.get("position")
    if action == "canvas.node.move":
        if not isinstance(position, dict) or not _finite_position(position.get("x")) \
                or not _finite_position(position.get("y")):
            raise invalid_arg("invalid_position", "position.x 和 position.y 必须是有效坐标")
    try:
        doc = ctx.domain.user_canvas_project(ctx.user_id, canvas_id)
    except Exception as err:
        raise _map_domain_error(err)
    result = {"canvasId": canvas_id}
    if action == "canvas.edge.delete":
        edges, found = _remove_canvas_edges(doc, lambda e: e.get("id") == edge_id)
        if not found:
            raise not_found("edge_not_found", "连接不属于这个画布")
        result["deletedEdgeIds"] = edges
    else:
        nodes = doc.get("nodes")
        nodes = nodes if isinstance(nodes, list) else []
        found, kept = False, []
        for item in nodes:
            if not isinstance(item, dict) or item.get("id") != node_id:
                kept.append(item)
                continue
            found = True
            if action == "canvas.node.move":
                item["position"] = {"x": position["x"], "y": position["y"]}
                kept.append(item)
        if not found:
            raise not_found("node_not_in_canvas", "节点不属于这个画布")
        doc["nodes"] = kept
        if action == "canvas.node.move":
            result["nodeId"] = node_id
        else:
            result["deletedNodeIds"] = [node_id]
            edges, _ = _remove_canvas_edges(
                doc, lambda e: e.get("fromNodeId") == node_id or e.get("toNodeId") == node_id)
            result["deletedEdgeIds"] = edges
    try:
        summary = ctx.domain.commit_user_canvas_document(ctx.user_id, canvas_id, rev, doc)
    except Exception as err:
        raise _map_domain_error(err)
    result["revision"] = summary["revision"]
    return result


def register_canvas_edit_ops(registry):
    actions = [
        ("canvas.node.move", "移动节点位置",
         '"nodeId":{"type":"string"},"position":{"type":"object","properties":{"x":{"type":"number"},"y":{"type":"number"}},"required":["x","y"]}',
         '"nodeId","position"'),
        ("canvas.node.delete", "移除画布节点及连线", '"nodeId":{"type":"string"}', '"nodeId"'),
        ("canvas.edge.delete", "移除指定连线", '"edgeId":{"type":"string"}', '"edgeId"'),
    ]
    for op_id, summary, properties, required in actions:
        schema = ('{"type":"object","properties":{"canvasId":{"type":"string"},"expectedRevision":{"type":"integer"},'
                  + properties + '},"required":["canvasId","expectedRevision",' + required + ']}')
        registry.register(Op(id=op_id, summary=summary, scope="canvas", assistant_canvas=True,
                             replay_safe=True, params=schema.encode("utf-8"),
                             handler=lambda ctx, params, _id=op_id: edit_canvas(ctx, params, _id)))