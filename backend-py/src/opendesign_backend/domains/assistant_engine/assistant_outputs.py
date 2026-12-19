"""助手轮次 outputs 投影。

两条来源：canvas.timeline.render 回执 → 本地 timeline_render 任务（kind video）；
canvas.project.export 回执 → project-export 资源（kind project）。模型/宿主给的 taskId
永远不是播放权威，只认服务端核验过的本地回执与任务归属。
"""
import json

from ..assistant import turns as assistant_turns
def _row_dict(conn, table, row):
    columns = [d[0] for d in conn.execute(f"SELECT * FROM {table} LIMIT 0").description]
    return dict(zip(columns, row))


def _render_output_refs(conn, user_id, canvas_id, turn_id):
    row = assistant_turns._row(conn, turn_id)
    if row is None:
        return []
    rec = assistant_turns.record_from_row(row)
    if rec.user_id != user_id or rec.canvas_id != canvas_id:
        return []
    rows = assistant_turns._succeeded_by_turn(conn, user_id, turn_id)
    rows = sorted(rows, key=lambda r: (r["created_at"] or "", r["op_id"]))
    refs = []
    for r in rows:
        if r["op"] != "canvas.timeline.render":
            continue
        try:
            result = json.loads(r["result_json"] or "{}")
        except ValueError:
            continue
        task_id = (result.get("taskId") or "").strip()
        ref_canvas = (result.get("canvasId") or "").strip()
        if not task_id or not ref_canvas:
            continue
        if ref_canvas != rec.canvas_id and assistant_turns.mode(rec.permission_mode) != "full-access":
            continue
        revision = result.get("sourceRevision")
        if isinstance(revision, (int, float)) and revision < 0:
            revision = None
        refs.append({"taskId": task_id, "canvasId": ref_canvas,
                     "operationId": r["op_id"], "sourceRevision": revision})
    return refs


def turn_outputs(conn, user_id, canvas_id, turn_id):
    from ..canvas import projects as canvas_projects
    outputs = []
    seen = set()
    for ref in _render_output_refs(conn, user_id, canvas_id, turn_id):
        row = conn.execute("SELECT * FROM tasks WHERE id = ? AND user_id = ? LIMIT 1",
                           (ref["taskId"], user_id)).fetchone()
        if row is None:
            continue
        task = _row_dict(conn, "tasks", row)
        if (task["type"] != "timeline_render" or task["provider"] != "local"
                or task["project_id"] != ref["canvasId"]
                or (task["client_operation_id"] or "") != "assistant-render:" + ref["operationId"]
                or task["id"] in seen):
            continue
        if canvas_projects._canvas_row(conn, user_id, ref["canvasId"]) is None:
            continue
        seen.add(task["id"])
        out = {"taskId": task["id"], "kind": "video"}
        if ref["sourceRevision"] is not None:
            out["sourceRevision"] = ref["sourceRevision"]
        outputs.append(out)
    rows = conn.execute(
        "SELECT * FROM agent_op_records WHERE user_id = ? AND turn_id = ? "
        "AND op = 'canvas.project.export' AND status = 'succeeded' ORDER BY created_at ASC",
        (user_id, turn_id)).fetchall()
    for row in rows:
        r = _row_dict(conn, "agent_op_records", row)
        try:
            result = json.loads(r["result_json"] or "{}")
        except ValueError:
            continue
        if result.get("canvasId") != canvas_id or not result.get("resourceId"):
            continue
        res = conn.execute("SELECT * FROM resources WHERE user_id = ? AND upload_key = ? LIMIT 1",
                           (user_id, "project-export:" + r["op_id"])).fetchone()
        if res is None:
            continue
        resource = _row_dict(conn, "resources", res)
        if (resource["id"] != result["resourceId"] or resource["status"] != "ready"
                or resource["mime_type"] != "application/zip"):
            continue
        out = {"taskId": "", "kind": "project", "resourceId": resource["id"]}
        if result.get("fileName"):
            out["fileName"] = result["fileName"]
        if result.get("sourceRevision") is not None:
            out["sourceRevision"] = result["sourceRevision"]
        outputs.append(out)
    return outputs