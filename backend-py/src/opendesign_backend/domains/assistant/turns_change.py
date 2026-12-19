"""turn change 重建。

从同 turn 的 agent_op_records 回执按 revision 排序累积画布变更（created/updated/
deleted nodes/edges、timeline、document commit）。undo 与 turn_end change 字段的基础。
多画布分组、文档改动声明与操作覆盖区间的完整安全校验随 B10 后续。
"""
import json


def _string_items(value):
    return [v for v in value if isinstance(v, str)] if isinstance(value, list) else []


def _unique_sorted(values):
    return sorted({v for v in values if v})


def _also_changed_node_ids(payload):
    ids = []
    for item in payload.get("alsoChanged") or []:
        if isinstance(item, dict) and item.get("id"):
            ids.append(item["id"])
    return ids


def _whole_number(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value == int(value):
        return int(value)
    return None


def change_from_receipts(record, receipts):
    """record: {turnId, canvasId, revisionBefore}；receipts: agent_op_records 行列表。"""
    if not (record.get("turnId") or "").strip():
        return None
    steps = []
    for receipt in receipts:
        try:
            payload = json.loads(receipt["result_json"]) if receipt["result_json"] else {}
        except ValueError:
            return None
        if not isinstance(payload, dict):
            return None
        if payload.get("canvasId") != record["canvasId"]:
            return None
        if receipt["op"] == "canvas.edge.create" and payload.get("created") is not True:
            continue
        revision = _whole_number(payload.get("revision"))
        if revision is None or revision <= record["revisionBefore"]:
            continue
        steps.append({"revision": revision, "opID": receipt["op_id"], "op": receipt["op"], "payload": payload})
    if not steps:
        return None
    steps.sort(key=lambda s: s["revision"])
    change = {"revisionBefore": record["revisionBefore"], "revisionAfter": 0,
              "createdNodeIds": [], "updatedNodeIds": [], "deletedNodeIds": [],
              "createdEdgeIds": [], "deletedEdgeIds": [], "operationIds": [],
              "timelineUpdated": False, "documentUpdated": False}
    for item in steps:
        if item["revision"] <= change["revisionAfter"]:
            continue
        change["revisionAfter"] = item["revision"]
        change["operationIds"].append(item["opID"])
        payload, op = item["payload"], item["op"]
        if op == "canvas.timeline.update":
            if payload.get("timelineUpdated") is True:
                change["timelineUpdated"] = True
        elif op in ("canvas.nodes.create", "canvas.script.prepare"):
            for raw in payload.get("created") or []:
                if isinstance(raw, dict) and raw.get("id"):
                    change["createdNodeIds"].append(raw["id"])
            change["createdNodeIds"] = _unique_sorted(change["createdNodeIds"])
            if op == "canvas.script.prepare":
                if payload.get("nodeId"):
                    change["updatedNodeIds"] = _unique_sorted(change["updatedNodeIds"] + [payload["nodeId"]])
                change["createdEdgeIds"] = _unique_sorted(change["createdEdgeIds"] + _string_items(payload.get("createdEdgeIds")))
        elif op == "canvas.document.commit":
            change["documentUpdated"] = True
        elif op in ("canvas.node.delete", "canvas.edge.delete"):
            change["deletedNodeIds"] = _unique_sorted(change["deletedNodeIds"] + _string_items(payload.get("deletedNodeIds")))
            change["deletedEdgeIds"] = _unique_sorted(change["deletedEdgeIds"] + _string_items(payload.get("deletedEdgeIds")))
        elif op in ("canvas.node.update", "canvas.node.bind_asset", "canvas.node.configure", "canvas.node.move",
                    "canvas.task.bind", "canvas.script.rows.append", "canvas.script.row.update", "canvas.script.row.remove"):
            if op in ("canvas.script.row.remove", "canvas.script.row.update"):
                change["deletedEdgeIds"] = _unique_sorted(change["deletedEdgeIds"] + _string_items(payload.get("deletedEdgeIds")))
            if op == "canvas.script.row.update":
                change["createdEdgeIds"] = _unique_sorted(change["createdEdgeIds"] + _string_items(payload.get("createdEdgeIds")))
                change["updatedNodeIds"] = _unique_sorted(change["updatedNodeIds"] + _string_items(payload.get("syncedNodeIds")))
            updated = change["updatedNodeIds"] + _also_changed_node_ids(payload)
            if payload.get("nodeId"):
                updated.append(payload["nodeId"])
            change["updatedNodeIds"] = _unique_sorted(updated)
        elif op == "canvas.edge.create":
            if payload.get("created") is True and payload.get("edgeId"):
                change["createdEdgeIds"] = _unique_sorted(change["createdEdgeIds"] + [payload["edgeId"]])
    if change["revisionAfter"] <= change["revisionBefore"]:
        return None
    return change


def project_turn_change(change, canvas_id):
    """投影 turn_end.change：base 恒有 + 空/假值省略 + 单画布 canvasChanges 分组。
    （undo 仍用 change_from_receipts 的扁平形。）"""
    if not change:
        return None

    def _one(effect, with_canvas):
        out = {"revisionBefore": effect["revisionBefore"], "revisionAfter": effect["revisionAfter"],
               "createdNodeIds": list(dict.fromkeys(effect["createdNodeIds"])),
               "updatedNodeIds": list(dict.fromkeys(effect["updatedNodeIds"])),
               "createdEdgeIds": list(dict.fromkeys(effect["createdEdgeIds"]))}
        if effect["operationIds"]:
            out["operationIds"] = list(effect["operationIds"])
        if effect.get("timelineUpdated"):
            out["timelineUpdated"] = True
        if effect.get("deletedNodeIds"):
            out["deletedNodeIds"] = list(dict.fromkeys(effect["deletedNodeIds"]))
        if effect.get("deletedEdgeIds"):
            out["deletedEdgeIds"] = list(dict.fromkeys(effect["deletedEdgeIds"]))
        if effect.get("documentUpdated"):
            out["documentUpdated"] = True
        if with_canvas:
            out["canvasChanges"] = [dict(canvasId=canvas_id, **_one(effect, False))]
        return out

    return _one(change, True)