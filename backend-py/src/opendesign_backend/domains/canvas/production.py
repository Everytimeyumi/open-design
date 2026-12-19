"""B4d-2 画布制作上下文：只读关联提案 + 显式产物登记（不创建/重试/下载任务）。"""
import json

from ...kernel.errors import AppError
from ..projects import _active, _first, _rows, link_canvas_unit
from ..project.shots import _shot_row
from ..project.workflows import (_artifact_type_for_step, create_unit_workflow,
                                ensure_generated_project_asset, register_task_output)
from ..task.reads import canonical_outputs


def _production_error(reason, message):
    return AppError(409, message, reason=reason)


def production_context(conn, user_id, project_id, canvas_id, unit_id, shot_id, step_key):
    if not (unit_id or "").strip():
        raise AppError(400, "请选择制作章节")
    _active(conn, user_id, project_id)
    canvas = _first(conn, "SELECT * FROM canvas_projects WHERE id = ? AND user_id = ? LIMIT 1",
                    ((canvas_id or "").strip(), user_id))
    if (canvas["project_id"] or "") and canvas["project_id"] != project_id:
        raise _production_error("production_canvas_project_conflict", "画布已经属于其他项目，请先明确调整归属")
    shot = _shot_row(conn, project_id, (shot_id or "").strip())
    if shot["unit_id"] != (unit_id or "").strip() or not (shot["current_revision_id"] or ""):
        raise AppError(400, "镜头不属于所选章节或没有可用版本")
    artifact = _artifact_type_for_step(step_key)
    if not artifact:
        raise AppError(400, "请选择分镜、预演、视频或交付阶段")
    result = {"projectId": project_id, "canvasId": canvas["id"], "unitId": shot["unit_id"],
              "shotId": shot["id"], "shotRevisionId": shot["current_revision_id"],
              "stepKey": (step_key or "").strip(), "artifactType": artifact,
              "linked": False, "workflowAvailable": False, "workflowStepId": ""}
    links = _rows(conn, "SELECT * FROM canvas_unit_links WHERE project_id = ? AND canvas_id = ? "
                        "AND unit_id = ? LIMIT 1", (project_id, canvas["id"], shot["unit_id"]))
    if links:
        result["linked"] = True
    workflows = _rows(conn, "SELECT * FROM workflow_instances WHERE project_id = ? "
                            "ORDER BY created_at ASC", (project_id,))
    for instance in workflows:
        if instance["unit_id"] == shot["unit_id"] and instance["scope"] == "unit":
            steps = _rows(conn, "SELECT * FROM workflow_step_instances WHERE workflow_instance_id = ? "
                                "ORDER BY position ASC", (instance["id"],))
            for step in steps:
                if step["step_key"] == result["stepKey"]:
                    result["workflowAvailable"] = True
                    result["workflowStepId"] = step["id"]
                    return result
    return result


def register_canvas_production_task(conn, user_id, project_id, canvas_id, req):
    current = production_context(conn, user_id, project_id, canvas_id,
                                 req["unitId"], req["shotId"], req["stepKey"])
    if not (req["shotRevisionId"] or "").strip() or req["shotRevisionId"] != current["shotRevisionId"]:
        raise _production_error("production_revision_conflict", "镜头已变化，请查看当前版本后重新确认关联")
    task = _first(conn, "SELECT * FROM tasks WHERE id = ? AND user_id = ? LIMIT 1",
                  ((req["taskId"] or "").strip(), user_id))
    if (task["project_id"] or "") != canvas_id:
        raise _production_error("production_task_canvas_mismatch", "只能关联当前画布的生成任务")
    if task["status"] != "succeeded":
        raise _production_error("production_output_not_ready", "原任务尚未完成，请等待原任务结果")
    outputs = canonical_outputs(task["result_json"] or "", task["type"] or "")
    resource_id, media_type = "", ""
    for output in outputs:
        if req["resourceId"] and output.get("resourceId", "") != req["resourceId"]:
            continue
        if not req["resourceId"] and len(outputs) > 1:
            raise _production_error("production_output_selection_required",
                                    "这个任务有多个产物，请明确选择要关联的素材")
        resource_id = output.get("resourceId", "")
        media_type = output.get("mediaType", "")
        break
    if not resource_id:
        raise _production_error("production_output_not_ready", "原任务尚无本地可用素材，请恢复原任务结果后再关联")
    resource = _first(conn, "SELECT * FROM resources WHERE id = ? AND user_id = ? LIMIT 1",
                      (resource_id, user_id))
    if resource["status"] != "ready":
        raise _production_error("production_output_not_ready", "素材仍在下载或保存，请等待原素材恢复")
    if resource["kind"] != media_type:
        raise _production_error("production_output_type_mismatch", "原任务素材的类型校验失败")
    if ((current["stepKey"] in ("storyboard", "previz")) and media_type != "image") or \
            ((current["stepKey"] in ("video", "delivery")) and media_type != "video"):
        raise _production_error("production_output_type_mismatch", "所选素材类型与制作阶段不一致")
    for link in _rows(conn, "SELECT * FROM production_task_links WHERE task_id = ?", (task["id"],)):
        if link["project_id"] != project_id or link["shot_id"] != current["shotId"] \
                or link["artifact_type"] != current["artifactType"]:
            raise _production_error("production_task_already_linked", "此任务已有其他制作记录，请使用该记录中的素材")
    for artifact in _rows(conn, "SELECT * FROM shot_artifacts WHERE task_id = ?", (task["id"],)):
        if artifact["resource_id"] != resource_id:
            raise _production_error("production_task_already_linked", "此任务已关联其他产物，请使用已有制作记录")
        if artifact["revision_id"] != current["shotRevisionId"]:
            raise _production_error("production_output_revision_mismatch",
                                    "此任务已登记在旧镜头版本中，原素材仍保留，请查看已有制作记录")
    if not current["linked"]:
        link_canvas_unit(conn, user_id, project_id,
                         {"canvasId": canvas_id, "unitId": current["unitId"], "role": "storyboard"})
    if not current["workflowAvailable"]:
        create_unit_workflow(conn, user_id, project_id, current["unitId"])
    current = production_context(conn, user_id, project_id, canvas_id,
                                 current["unitId"], current["shotId"], current["stepKey"])
    version_id = ensure_generated_project_asset(conn, user_id, project_id, task["id"],
                                                current["shotId"], resource_id, media_type,
                                                task["prompt"] or "")
    step = register_task_output(conn, user_id, project_id, current["workflowStepId"],
                                {"taskId": task["id"], "canvasId": canvas_id,
                                 "unitId": current["unitId"], "shotId": current["shotId"],
                                 "shotRevisionId": current["shotRevisionId"],
                                 "artifactType": current["artifactType"], "resourceId": resource_id,
                                 "mediaType": media_type, "assetVersionId": version_id,
                                 "role": "output",
                                 "metadataJson": '{"source":"canvas_explicit_assignment"}',
                                 "outputJson": ""})
    return {"context": current, "step": step, "taskId": task["id"], "resourceId": resource_id}


def bind_production_task_request(body):
    text = body.decode("utf-8", errors="replace") if isinstance(body, bytes) else body
    try:
        decoder = json.JSONDecoder()
        value, end = decoder.raw_decode(text.lstrip())
        offset = len(text) - len(text.lstrip()) + end
        if text[offset:].strip():
            raise ValueError("trailing document")
    except ValueError:
        raise AppError(400, "制作记录参数无效")
    if not isinstance(value, dict):
        raise AppError(400, "制作记录参数无效")
    allowed = {"unitId", "shotId", "shotRevisionId", "stepKey", "taskId", "resourceId"}
    req = {key: "" for key in allowed}
    for key, item in value.items():
        if key not in allowed or not isinstance(item, str):
            raise AppError(400, "制作记录参数无效")
        req[key] = item
    return req