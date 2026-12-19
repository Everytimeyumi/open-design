"""B4c-5e 项目工作流写域：单元工作流创建/步骤状态机/任务产物登记（实例 CAS + 重试）。"""
import json

from ...kernel.json_wire import canonical_json
from ...kernel.errors import AppError
from ..projects import (NotFound, REVISION_CONFLICT_MSG, _active, _bump, _bump_cas,
                       _ensure_builtin_template, _first, _new_id, _now_pair, _owned, _rows, _tx,
                       _WORKFLOW_KEY, _WORKFLOW_STEPS, _WORKFLOW_VERSION)
from .reads import instance_json, step_json
from .shots import _SHOT_ASSET_ROLES, _shot_row, _unit_row, _version_for_project
from ...runtime.dbutil import _db_now

_STEP_STATUSES = ("pending", "ready", "running", "review", "completed", "failed", "skipped")
_TRANSITIONS = {
    "pending": {"ready", "skipped"},
    "ready": {"running", "skipped"},
    "running": {"review", "completed", "failed"},
    "review": {"running", "completed", "failed"},
    "failed": {"ready", "running"},
    "completed": {"running"},
    "skipped": {"ready"},
}


def _step_for_project(conn, project_id, step_id):
    return _first(conn, "SELECT workflow_step_instances.* FROM workflow_step_instances "
                        "JOIN workflow_instances ON workflow_instances.id = workflow_step_instances.workflow_instance_id "
                        "WHERE workflow_instances.project_id = ? AND workflow_step_instances.id = ? LIMIT 1",
                  (project_id, step_id))


def _instance_row(conn, instance_id):
    return _first(conn, "SELECT * FROM workflow_instances WHERE id = ? LIMIT 1", (instance_id,))


def _next_step(conn, instance_id, position):
    rows = _rows(conn, "SELECT * FROM workflow_step_instances WHERE workflow_instance_id = ? "
                       "AND position > ? ORDER BY position ASC LIMIT 1", (instance_id, position))
    return dict(rows[0]) if rows else None


def _artifact_type_for_step(step_key):
    return {"storyboard": "storyboard", "previz": "action_board", "video": "video",
            "delivery": "delivery"}.get((step_key or "").strip(), "")


def _completion_gate(conn, project_id, instance, step, unit):
    if not (instance["unit_id"] or "").strip():
        return
    if unit is None:
        raise AppError(400, "章节不存在，不能完成本阶段")
    key = step["step_key"]
    if key == "story":
        if not (unit["source_text"] or "").strip():
            raise AppError(400, "章节正文为空，不能完成剧情阶段")
    elif key == "assets":
        candidates = _rows(conn, "SELECT * FROM project_asset_candidates WHERE project_id = ?",
                           (project_id,))
        for candidate in candidates:
            if candidate["unit_id"] == instance["unit_id"] and candidate["status"] == "pending_confirmation":
                raise AppError(400, "仍有待确认资产，不能完成资产拆分阶段")
    elif key in ("storyboard", "previz", "video", "delivery"):
        shots = [shot for shot in _rows(conn, "SELECT * FROM shots WHERE project_id = ? "
                                              "ORDER BY unit_id ASC, position ASC", (project_id,))
                 if shot["unit_id"] == instance["unit_id"]]
        if not shots:
            raise AppError(400, "当前章节还没有分镜，不能完成本阶段")
        if key == "storyboard":
            for shot in shots:
                if not (shot["current_revision_id"] or "").strip():
                    raise AppError(400, "存在没有分镜版本的镜头，不能完成分镜阶段")
            return
        artifact_type = "action_board"
        if key in ("video", "delivery"):
            artifact_type = "video"
        shots_by_id = {shot["id"]: shot for shot in shots}
        artifacts = _rows(conn, "SELECT * FROM shot_artifacts WHERE project_id = ?", (project_id,))
        ready_shots = set()
        for artifact in artifacts:
            shot = shots_by_id.get(artifact["shot_id"])
            if shot is None:
                continue
            if artifact["unit_id"] == instance["unit_id"] and artifact["type"] == artifact_type \
                    and artifact["selected"] and artifact["status"] == "ready" \
                    and artifact["revision_id"] == shot["current_revision_id"]:
                ready_shots.add(artifact["shot_id"])
        if len(ready_shots) != len(shots):
            if artifact_type == "action_board":
                raise AppError(400, "仍有镜头缺少已通过的动作预演，不能完成本阶段")
            raise AppError(400, "仍有镜头缺少可交付视频，不能完成本阶段")


def _persist_progress(conn, project_id, step, next_step, instance, expected_instance_revision):
    cur = conn.execute("UPDATE workflow_step_instances SET status = ?, output_json = ?, error = ?, "
                       "started_at = ?, completed_at = ?, updated_at = ? "
                       "WHERE id = ? AND workflow_instance_id = ?",
                       (step["status"], step["output_json"], step["error"], step["started_at"],
                        step["completed_at"], step["updated_at"], step["id"],
                        step["workflow_instance_id"]))
    if cur.rowcount != 1:
        raise AppError(500, "系统处理失败，请稍后重试")
    if next_step is not None:
        cur = conn.execute("UPDATE workflow_step_instances SET status = ?, updated_at = ? "
                           "WHERE id = ? AND workflow_instance_id = ?",
                           (next_step["status"], next_step["updated_at"], next_step["id"],
                            next_step["workflow_instance_id"]))
        if cur.rowcount != 1:
            raise AppError(500, "系统处理失败，请稍后重试")
    cur = conn.execute("UPDATE workflow_instances SET status = ?, revision = ?, updated_at = ? "
                       "WHERE id = ? AND project_id = ? AND revision = ?",
                       (instance["status"], instance["revision"], instance["updated_at"],
                        instance["id"], project_id, expected_instance_revision))
    if cur.rowcount != 1:
        raise AppError(409, REVISION_CONFLICT_MSG)


def create_unit_workflow(conn, user_id, project_id, unit_id):
    _active(conn, user_id, project_id)
    _unit_row(conn, project_id, unit_id)
    _ensure_builtin_template(conn)
    template = _first(conn, "SELECT * FROM workflow_template_versions WHERE template_key = ? "
                            "AND version = ? LIMIT 1", (_WORKFLOW_KEY, _WORKFLOW_VERSION))
    now, _ = _now_pair()
    instance = {"id": _new_id(), "project_id": project_id, "unit_id": unit_id,
                "template_version_id": template["id"], "scope": "unit", "status": "active",
                "revision": 1, "created_at": now, "updated_at": now}
    steps = []
    for index, (key, name) in enumerate(_WORKFLOW_STEPS):
        steps.append({"id": _new_id(), "workflow_instance_id": instance["id"], "step_key": key,
                      "name": name, "position": index,
                      "status": "ready" if index == 0 else "pending",
                      "input_json": "{}", "output_json": "{}", "error": "",
                      "started_at": None, "completed_at": None,
                      "created_at": now, "updated_at": now})
    with _tx(conn):
        _active(conn, user_id, project_id)
        if (unit_id or "").strip():
            existing = _rows(conn, "SELECT * FROM workflow_instances WHERE project_id = ? "
                                   "AND template_version_id = ? AND unit_id = ? LIMIT 1",
                             (project_id, instance["template_version_id"], unit_id))
        else:
            existing = _rows(conn, "SELECT * FROM workflow_instances WHERE project_id = ? "
                                   "AND template_version_id = ? AND (unit_id = '' OR unit_id IS NULL) "
                                   "LIMIT 1", (project_id, instance["template_version_id"]))
        if existing:
            instance = dict(existing[0])
            stored_steps = _rows(conn, "SELECT * FROM workflow_step_instances "
                                       "WHERE workflow_instance_id = ? ORDER BY position ASC",
                                 (instance["id"],))
            return {"instance": instance_json(instance), "steps": [step_json(s) for s in stored_steps]}
        conn.execute("INSERT INTO workflow_instances (id, project_id, unit_id, template_version_id, "
                     "scope, status, revision, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
                     (instance["id"], project_id, unit_id, instance["template_version_id"], "unit",
                      "active", 1, now, now))
        for step in steps:
            conn.execute("INSERT INTO workflow_step_instances (id, workflow_instance_id, step_key, "
                         "name, position, status, input_json, output_json, error, started_at, "
                         "completed_at, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                         (step["id"], instance["id"], step["step_key"], step["name"],
                          step["position"], step["status"], "{}", "{}", "", None, None, now, now))
        _bump(conn, project_id, _db_now())
    return {"instance": instance_json(instance), "steps": [step_json(s) for s in steps]}


def _plan_step_update(now, req, current):
    status = (req["status"] or "").strip()
    if status not in _STEP_STATUSES:
        raise AppError(400, "不支持的工作流步骤状态")
    if status != current["step"]["status"] and status not in _TRANSITIONS.get(current["step"]["status"], set()):
        raise AppError(400, "当前工作流步骤不能直接切换到目标状态")
    step = dict(current["step"])
    step["status"] = status
    step["output_json"] = req["outputJson"]
    if not (step["output_json"] or "").strip():
        step["output_json"] = "{}"
    step["error"] = (req["error"] or "").strip()
    if status == "running" and step["started_at"] is None:
        step["started_at"] = now
    if status in ("completed", "skipped"):
        step["completed_at"] = now
    else:
        step["completed_at"] = None
    step["updated_at"] = now
    instance = dict(current["instance"])
    if status == "completed":
        _completion_gate(current["conn"], current["project_id"], instance, step, current["unit"])
    instance["status"] = "active"
    instance["revision"] += 1
    instance["updated_at"] = now
    next_step = None
    if status in ("completed", "skipped"):
        if current["next"] is None:
            instance["status"] = "completed"
        else:
            next_step = dict(current["next"])
            if next_step["status"] == "pending":
                next_step["status"] = "ready"
                next_step["updated_at"] = now
    elif status == "failed":
        instance["status"] = "failed"
    return step, next_step, instance


def update_workflow_step(conn, user_id, project_id, step_id, req):
    project = _active(conn, user_id, project_id)
    step = _step_for_project(conn, project_id, step_id)
    status = (req["status"] or "").strip()
    if status not in _STEP_STATUSES:
        raise AppError(400, "不支持的工作流步骤状态")
    if status != step["status"] and status not in _TRANSITIONS.get(step["status"], set()):
        raise AppError(400, "当前工作流步骤不能直接切换到目标状态")
    if status == "completed":
        instance = _instance_row(conn, step["workflow_instance_id"])
        unit = None
        if (instance["unit_id"] or "").strip():
            unit = _unit_row(conn, project_id, instance["unit_id"])
        _completion_gate(conn, project_id, instance, step, unit)
    with _tx(conn):
        _active(conn, user_id, project_id)
        step = dict(_step_for_project(conn, project_id, step_id))
        instance = dict(_first(conn, "SELECT * FROM workflow_instances WHERE id = ? AND project_id = ? LIMIT 1",
                               (step["workflow_instance_id"], project_id)))
        next_step = _next_step(conn, instance["id"], step["position"])
        unit = None
        if (instance["unit_id"] or "").strip():
            unit = _unit_row(conn, project_id, instance["unit_id"])
        current = {"conn": conn, "project_id": project_id, "step": step, "instance": instance,
                   "next": next_step, "unit": unit}
        now, _ = _now_pair()
        plan_step, plan_next, plan_instance = _plan_step_update(now, req, current)
        _persist_progress(conn, project_id, plan_step, plan_next, plan_instance, instance["revision"])
        _bump_cas(conn, project_id, project["revision"], plan_step["updated_at"])
    return step_json(plan_step)


def _persist_output_records(conn, records, artifact):
    link = records["link"]
    conn.execute("INSERT INTO workflow_step_tasks (id, workflow_step_id, task_id, created_at) "
                 "VALUES (?,?,?,?)", (link["id"], link["workflow_step_id"], link["task_id"],
                                      link["created_at"]))
    representation = records.get("representation")
    if representation is not None:
        existing = _rows(conn, "SELECT * FROM asset_representations WHERE task_id = ? AND role = ? LIMIT 1",
                         (representation["task_id"], representation["role"]))
        if not existing:
            conn.execute("INSERT INTO asset_representations (id, task_id, asset_version_id, "
                         "resource_id, media_type, role, metadata_json, created_at) "
                         "VALUES (?,?,?,?,?,?,?,?)",
                         (representation["id"], representation["task_id"],
                          representation["asset_version_id"], representation["resource_id"],
                          representation["media_type"], representation["role"],
                          representation["metadata_json"], representation["created_at"]))
    production = records.get("production_link")
    if production is not None:
        existing = _rows(conn, "SELECT * FROM production_task_links "
                               "WHERE task_id = ? AND shot_id = ? AND artifact_type = ? LIMIT 1",
                         (production["task_id"], production["shot_id"], production["artifact_type"]))
        if not existing:
            conn.execute("INSERT INTO production_task_links (id, task_id, project_id, canvas_id, "
                         "unit_id, shot_id, workflow_step_id, artifact_type, created_at, updated_at) "
                         "VALUES (?,?,?,?,?,?,?,?,?,?)",
                         (production["id"], production["task_id"], production["project_id"],
                          production["canvas_id"], production["unit_id"], production["shot_id"],
                          production["workflow_step_id"], production["artifact_type"],
                          production["created_at"], production["updated_at"]))
        else:
            conn.execute("UPDATE production_task_links SET project_id = ?, canvas_id = ?, "
                         "unit_id = ?, workflow_step_id = ?, updated_at = ? WHERE id = ?",
                         (production["project_id"], production["canvas_id"], production["unit_id"],
                          production["workflow_step_id"], production["updated_at"], existing[0]["id"]))
    if artifact is None:
        return
    existing = _rows(conn, "SELECT * FROM shot_artifacts WHERE task_id = ? AND shot_id = ? AND type = ? LIMIT 1",
                     (artifact["task_id"], artifact["shot_id"], artifact["type"]))
    if existing:
        return
    max_version = conn.execute("SELECT COALESCE(MAX(version), 0) FROM shot_artifacts "
                               "WHERE shot_id = ? AND type = ?",
                               (artifact["shot_id"], artifact["type"])).fetchone()[0]
    artifact["version"] = max_version + 1
    if artifact["selected"]:
        conn.execute("UPDATE shot_artifacts SET selected = 0, updated_at = ? "
                     "WHERE shot_id = ? AND type = ?",
                     (artifact["updated_at"], artifact["shot_id"], artifact["type"]))
    conn.execute("INSERT INTO shot_artifacts (id, project_id, unit_id, shot_id, revision_id, "
                 "task_id, type, version, resource_id, status, selected, metadata_json, "
                 "created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                 (artifact["id"], artifact["project_id"], artifact["unit_id"], artifact["shot_id"],
                  artifact["revision_id"], artifact["task_id"], artifact["type"], artifact["version"],
                  artifact["resource_id"], artifact["status"], 1 if artifact["selected"] else 0,
                  artifact["metadata_json"], artifact["created_at"], artifact["updated_at"]))


def _plan_registered_output(now, task_id, output_json, metadata, resource_id, artifact_type,
                            shot_revision_id, current):
    if current["existing_link"] is not None:
        return None, None, None, None
    if current["step"]["status"] == "failed":
        raise AppError(400, "失败步骤不能登记成功产物")
    artifact = None
    shot = current["shot"]
    if shot is not None and resource_id and artifact_type:
        selected = (shot_revision_id or "").strip() == (shot["current_revision_id"] or "")
        artifact = {"id": _new_id(), "project_id": shot["project_id"], "unit_id": shot["unit_id"],
                    "shot_id": shot["id"], "revision_id": shot_revision_id, "task_id": task_id,
                    "type": artifact_type, "version": 0, "resource_id": resource_id,
                    "status": "ready" if selected else "stale", "selected": selected,
                    "metadata_json": metadata if (metadata or "").strip() else "{}",
                    "created_at": now, "updated_at": now}
    step = dict(current["step"])
    instance = dict(current["instance"])
    if not (output_json or "").strip():
        output_json = "{}"
    if shot is not None:
        if step["status"] in ("pending", "ready", "running"):
            step["status"] = "running"
            if step["started_at"] is None:
                step["started_at"] = now
            step["output_json"] = output_json
            step["error"] = ""
            step["completed_at"] = None
            step["updated_at"] = now
            instance["revision"] += 1
            instance["status"] = "active"
            instance["updated_at"] = now
            return step, None, instance, artifact
        return None, None, None, artifact
    if step["status"] == "completed":
        return None, None, None, artifact
    if step["status"] in ("failed", "skipped"):
        raise AppError(400, "当前工作流步骤不能登记成功产物")
    step["status"] = "completed"
    step["output_json"] = output_json
    step["error"] = ""
    step["completed_at"] = now
    step["updated_at"] = now
    if step["started_at"] is None:
        step["started_at"] = now
    instance["revision"] += 1
    instance["status"] = "active"
    instance["updated_at"] = now
    next_step = None
    if current["next"] is None:
        instance["status"] = "completed"
    elif current["next"]["status"] == "pending":
        next_step = dict(current["next"])
        next_step["status"] = "ready"
        next_step["updated_at"] = now
    return step, next_step, instance, artifact


def register_task_output(conn, user_id, project_id, step_id, req):
    _active(conn, user_id, project_id)
    task = _first(conn, "SELECT * FROM tasks WHERE id = ? AND user_id = ? LIMIT 1",
                  ((req["taskId"] or "").strip(), user_id))
    canvas_id = (req["canvasId"] or "").strip()
    if (task["project_id"] or "") != project_id:
        try:
            canvas = _first(conn, "SELECT * FROM canvas_projects WHERE id = ? AND user_id = ? LIMIT 1",
                            (task["project_id"], user_id))
        except NotFound:
            raise AppError(400, "任务不属于当前项目")
        if (canvas["project_id"] or "") != project_id:
            raise AppError(400, "任务不属于当前项目")
        if canvas_id and canvas_id != canvas["id"]:
            raise AppError(400, "任务画布与产物画布不一致")
        canvas_id = canvas["id"]
    if canvas_id:
        try:
            canvas = _first(conn, "SELECT * FROM canvas_projects WHERE id = ? AND user_id = ? LIMIT 1",
                            (canvas_id, user_id))
        except NotFound:
            raise AppError(400, "画布不属于当前项目")
        if (canvas["project_id"] or "") != project_id:
            raise AppError(400, "画布不属于当前项目")
    if task["status"] != "succeeded":
        raise AppError(400, "只有成功任务才能登记产物")
    step = _step_for_project(conn, project_id, step_id)
    if step["status"] == "failed":
        raise AppError(400, "失败步骤不能登记成功产物")
    unit_id = (req["unitId"] or "").strip()
    shot_id = (req["shotId"] or "").strip()
    shot = None
    if shot_id:
        shot = _shot_row(conn, project_id, shot_id)
        if not unit_id:
            unit_id = shot["unit_id"]
        elif unit_id != shot["unit_id"]:
            raise AppError(400, "镜头不属于指定章节")
    elif unit_id:
        _unit_row(conn, project_id, unit_id)
    shot_revision_id = (req["shotRevisionId"] or "").strip()
    if shot is not None:
        if not shot_revision_id:
            shot_revision_id = shot["current_revision_id"]
        else:
            _first(conn, "SELECT * FROM shot_revisions WHERE id = ? AND shot_id = ? LIMIT 1",
                   (shot_revision_id, shot["id"]))
    elif shot_revision_id:
        raise AppError(400, "镜头版本缺少所属镜头")
    version_id = (req["assetVersionId"] or "").strip()
    if version_id:
        _version_for_project(conn, project_id, version_id)
    resource_id = (req["resourceId"] or "").strip()
    if resource_id:
        _first(conn, "SELECT * FROM resources WHERE id = ? AND user_id = ? LIMIT 1",
               (resource_id, user_id))
    metadata = (req["metadataJson"] or "").strip()
    if not metadata:
        metadata = "{}"
    try:
        json.loads(metadata)
    except ValueError:
        raise AppError(400, "产物元数据必须是有效 JSON")
    now, _ = _now_pair()
    output_json = (req["outputJson"] or "").strip()
    if not output_json:
        output_json = task["result_json"] or ""
    if not output_json.strip():
        output_json = "{}"
    representation = None
    if version_id:
        role = (req["role"] or "").strip()
        if not role:
            role = "output"
        if role not in _SHOT_ASSET_ROLES:
            raise AppError(400, "不支持的产物用途")
        representation = {"id": _new_id(), "task_id": task["id"], "asset_version_id": version_id,
                          "resource_id": resource_id, "media_type": (req["mediaType"] or "").strip(),
                          "role": role, "metadata_json": metadata, "created_at": now}
    link = {"id": _new_id(), "workflow_step_id": step["id"], "task_id": task["id"], "created_at": now}
    artifact_type = (req["artifactType"] or "").strip()
    if not artifact_type and shot_id and resource_id:
        artifact_type = _artifact_type_for_step(step["step_key"])
    production_link = {"id": _new_id(), "task_id": task["id"], "project_id": project_id,
                       "canvas_id": canvas_id, "unit_id": unit_id, "shot_id": shot_id,
                       "workflow_step_id": step["id"], "artifact_type": artifact_type,
                       "created_at": now, "updated_at": now}
    records = {"link": link, "representation": representation, "production_link": production_link}
    stored = None
    for _attempt in range(8):
        try:
            with _tx(conn):
                _active(conn, user_id, project_id)
                step = dict(_step_for_project(conn, project_id, step_id))
                instance = dict(_first(conn, "SELECT * FROM workflow_instances "
                                             "WHERE id = ? AND project_id = ? LIMIT 1",
                                       (step["workflow_instance_id"], project_id)))
                next_step = _next_step(conn, instance["id"], step["position"])
                existing_link = _rows(conn, "SELECT * FROM workflow_step_tasks "
                                            "WHERE workflow_step_id = ? AND task_id = ? LIMIT 1",
                                      (step["id"], task["id"]))
                if unit_id.strip():
                    _unit_row(conn, project_id, unit_id)
                shot = None
                if shot_id.strip():
                    shot = dict(_shot_row(conn, project_id, shot_id))
                    if (shot["unit_id"] or "").strip():
                        _unit_row(conn, project_id, shot["unit_id"])
                    if shot_revision_id.strip():
                        _first(conn, "SELECT * FROM shot_revisions WHERE id = ? AND shot_id = ? LIMIT 1",
                               (shot_revision_id, shot["id"]))
                    production_link["unit_id"] = shot["unit_id"]
                    production_link["shot_id"] = shot["id"]
                current = {"step": step, "instance": instance, "next": next_step,
                           "existing_link": existing_link[0] if existing_link else None,
                           "shot": shot}
                plan_step, plan_next, plan_instance, artifact = _plan_registered_output(
                    now, task["id"], output_json, metadata, resource_id, artifact_type,
                    shot_revision_id, current)
                if existing_link:
                    stored = step
                    break
                _persist_output_records(conn, records, artifact)
                if plan_step is not None:
                    _persist_progress(conn, project_id, plan_step, plan_next, plan_instance,
                                      instance["revision"])
                    stored = plan_step
                bump_now = now
                if plan_step is not None:
                    bump_now = plan_step["updated_at"]
                elif artifact is not None:
                    bump_now = artifact["updated_at"]
                _bump(conn, project_id, bump_now)
            break
        except AppError as exc:
            if exc.status == 409 and exc.message == REVISION_CONFLICT_MSG and _attempt < 7:
                continue
            raise
    return step_json(stored)

def _generated_entity_id(namespace, task_id):
    import hashlib
    return hashlib.sha256((namespace.strip() + ":" + task_id.strip()).encode("utf-8")).hexdigest()[:32]


def ensure_generated_project_asset(conn, user_id, project_id, task_id, shot_id, resource_id,
                                   media_type, prompt):
    from .assets import _next_asset_position, _resolve_folder_id
    from ..projects import _active, _bump, _new_id, _now_pair
    from ...runtime.dbutil import _db_now
    _active(conn, user_id, project_id)
    for rep in _rows(conn, "SELECT * FROM asset_representations WHERE task_id = ? "
                           "ORDER BY role ASC, created_at ASC", (task_id,)):
        if rep["role"] == "output" and rep["resource_id"] == resource_id and rep["asset_version_id"]:
            return rep["asset_version_id"]
    resource = _first(conn, "SELECT * FROM resources WHERE id = ? AND user_id = ? LIMIT 1",
                      (resource_id, user_id))
    if resource["status"] != "ready":
        raise AppError(400, "生成资源尚未就绪，无法登记项目素材")
    shot = _first(conn, "SELECT * FROM shots WHERE id = ? AND project_id = ? LIMIT 1",
                  (shot_id, project_id))
    now, rfc = _now_pair()
    asset_id = _generated_entity_id("asset", task_id)
    version_id = _generated_entity_id("version", task_id)
    label = "视频" if media_type == "video" else "图片"
    title = (shot["title"] or "").strip() or "镜头产物"
    title += " · " + label
    width = resource["width"] or 0
    height = resource["height"] or 0
    if width <= 0:
        width = 1
    if height <= 0:
        height = 1
    resource_url = "/api/resources/" + resource_id + "/file"
    data = {"storageKey": "resource:" + resource_id, "mimeType": resource["mime_type"] or "",
            "bytes": resource["size"] or 0, "width": width, "height": height}
    if media_type == "image":
        data["dataUrl"] = resource_url
    else:
        data["url"] = resource_url
        if (resource["duration_ms"] or 0) > 0:
            data["durationMs"] = resource["duration_ms"]
    payload = canonical_json({"id": asset_id, "kind": media_type, "category": "material",
                          "status": "confirmed", "primaryVersionId": version_id, "title": title,
                          "coverUrl": resource_url, "tags": [], "createdAt": rfc, "updatedAt": rfc,
                          "data": data,
                          "metadata": {"source": "short-drama-workflow", "taskId": task_id,
                                       "shotId": shot["id"], "projectIds": [project_id]}})
    folder_id = _resolve_folder_id(conn, project_id, None)
    position = _next_asset_position(conn, project_id, folder_id)
    link_id = _new_id()
    with _tx(conn):
        _active(conn, user_id, project_id)
        if folder_id.strip():
            _first(conn, "SELECT * FROM project_asset_folders WHERE id = ? AND project_id = ? LIMIT 1",
                   (folder_id, project_id))
        conn.execute("INSERT OR IGNORE INTO assets (id, user_id, folder_id, kind, category, status, "
                     "primary_version_id, title, payload_json, created_at, updated_at) "
                     "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                     (asset_id, user_id, "", media_type, "material", "confirmed", version_id,
                      title, payload, now, now))
        cur = conn.execute("INSERT OR IGNORE INTO project_asset_links (id, project_id, asset_id, "
                           "folder_id, position, created_at) VALUES (?,?,?,?,?,?)",
                           (link_id, project_id, asset_id, folder_id, position, now))
        if cur.rowcount != 0:
            conn.execute("INSERT INTO asset_versions (id, asset_id, version, status, definition_json, "
                         "prompt, note, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
                         (version_id, asset_id, 1, "confirmed", "{}", prompt, "工作流生成产物", now, now))
            cur = conn.execute("UPDATE assets SET category = ?, status = ?, primary_version_id = ?, "
                               "updated_at = ? WHERE id = ? AND user_id = ?",
                               ("material", "confirmed", version_id, now, asset_id, user_id))
            if cur.rowcount != 1:
                raise NotFound()
            _bump(conn, project_id, _db_now())
    return version_id
