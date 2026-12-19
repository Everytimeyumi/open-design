"""B4c-3 项目详情/章节工作台只读：快照 + 资产摘要（含角色卡）+ 工作流 + 任务投影。"""
import json

from ...kernel.errors import AppError
from ..projects import _first, _owned, _rows, _ts, canvas_json, link_json, project_json, unit_json
from ..task.reads import tasks_with_options


def shot_json(row):
    out = {"id": row["id"], "projectId": row["project_id"], "unitId": row["unit_id"]}
    if row.get("current_revision_id"):
        out["currentRevisionId"] = row["current_revision_id"]
    out["title"] = row["title"] or ""
    out["description"] = row["description"] or ""
    out["position"] = row["position"] or 0
    out["durationMs"] = row["duration_ms"] or 0
    out["status"] = row["status"]
    out["createdAt"] = _ts(row["created_at"])
    out["updatedAt"] = _ts(row["updated_at"])
    return out


def shot_revision_json(row):
    out = {"id": row["id"], "shotId": row["shot_id"], "version": row["version"] or 0,
           "plotDescription": row["plot_description"] or "", "action": row["action"] or "",
           "dialogue": row["dialogue"] or "", "shotSize": row["shot_size"] or "",
           "cameraAngle": row["camera_angle"] or "", "cameraMovement": row["camera_movement"] or "",
           "durationMs": row["duration_ms"] or 0, "imagePrompt": row["image_prompt"] or "",
           "videoPrompt": row["video_prompt"] or "", "negativePrompt": row["negative_prompt"] or "",
           "continuityNotes": row["continuity_notes"] or "",
           "actionBeatsJson": row["action_beats_json"] or ""}
    if row.get("created_by"):
        out["createdBy"] = row["created_by"]
    out["createdAt"] = _ts(row["created_at"])
    return out


def shot_artifact_json(row):
    out = {"id": row["id"], "projectId": row["project_id"], "unitId": row["unit_id"],
           "shotId": row["shot_id"]}
    if row.get("revision_id"):
        out["revisionId"] = row["revision_id"]
    if row.get("task_id"):
        out["taskId"] = row["task_id"]
    out["type"] = row["type"]
    out["version"] = row["version"] or 0
    if row.get("resource_id"):
        out["resourceId"] = row["resource_id"]
    out["status"] = row["status"]
    out["selected"] = bool(row["selected"])
    out["metadataJson"] = row["metadata_json"] or ""
    out["createdAt"] = _ts(row["created_at"])
    out["updatedAt"] = _ts(row["updated_at"])
    return out


def shot_reference_json(row):
    return {"id": row["id"], "shotId": row["shot_id"], "assetVersionId": row["asset_version_id"],
            "role": row["role"], "status": row["status"], "createdAt": _ts(row["created_at"])}


def candidate_json(row):
    out = {"id": row["id"], "projectId": row["project_id"]}
    if row.get("unit_id"):
        out["unitId"] = row["unit_id"]
    if row.get("shot_id"):
        out["shotId"] = row["shot_id"]
    out["name"] = row["name"] or ""
    out["category"] = row["category"]
    out["status"] = row["status"]
    if row.get("source"):
        out["source"] = row["source"]
    out["detailsJson"] = row["details_json"] or ""
    if row.get("resolved_asset_id"):
        out["resolvedAssetId"] = row["resolved_asset_id"]
    out["createdAt"] = _ts(row["created_at"])
    out["updatedAt"] = _ts(row["updated_at"])
    return out


def asset_folder_json(row):
    out = {"id": row["id"], "projectId": row["project_id"]}
    if row.get("parent_id"):
        out["parentId"] = row["parent_id"]
    out["name"] = row["name"] or ""
    out["style"] = row["style"] or ""
    out["theme"] = row["theme"] or ""
    out["position"] = row["position"] or 0
    out["createdAt"] = _ts(row["created_at"])
    out["updatedAt"] = _ts(row["updated_at"])
    return out


def instance_json(row):
    out = {"id": row["id"], "projectId": row["project_id"]}
    if row.get("unit_id"):
        out["unitId"] = row["unit_id"]
    out["templateVersionId"] = row["template_version_id"]
    out["scope"] = row["scope"]
    out["status"] = row["status"]
    out["revision"] = row["revision"] or 0
    out["createdAt"] = _ts(row["created_at"])
    out["updatedAt"] = _ts(row["updated_at"])
    return out


def step_json(row):
    return {"id": row["id"], "workflowInstanceId": row["workflow_instance_id"],
            "stepKey": row["step_key"], "name": row["name"] or "", "position": row["position"] or 0,
            "status": row["status"], "inputJson": row["input_json"] or "",
            "outputJson": row["output_json"] or "", "error": row["error"] or "",
            "startedAt": _ts(row["started_at"]) if row.get("started_at") else None,
            "completedAt": _ts(row["completed_at"]) if row.get("completed_at") else None,
            "createdAt": _ts(row["created_at"]), "updatedAt": _ts(row["updated_at"])}


def _representation_summary(row):
    return {"id": row["id"], "resourceId": row["resource_id"] or "",
            "mediaType": row["media_type"], "role": row["role"]}


def _voice_profile_summary(row):
    compatible = []
    try:
        parsed = json.loads(row["compatible_models_json"] or "")
        if parsed is None:
            compatible = None
        elif isinstance(parsed, list) and all(isinstance(item, str) for item in parsed):
            compatible = parsed
    except ValueError:
        pass
    out = {"id": row["id"], "name": row["name"] or "", "provider": row["provider"] or "",
           "voiceKey": row["voice_key"] or "", "language": row["language"] or "",
           "timbre": row["timbre"] or ""}
    if row.get("sample_resource_id"):
        out["sampleResourceId"] = row["sample_resource_id"]
    out["compatibleModels"] = compatible
    out["status"] = row["status"]
    return out


def _character_card(conn, user_id, asset):
    version = _first(conn, "SELECT * FROM asset_versions WHERE id = ? LIMIT 1",
                     (asset["primary_version_id"],))
    try:
        definition = json.loads(version["definition_json"] or "")
    except ValueError:
        raise ValueError("invalid character definition")
    if definition is not None and not isinstance(definition, dict):
        raise ValueError("invalid character definition")
    stored = _rows(conn, "SELECT * FROM asset_representations WHERE asset_version_id = ? "
                         "ORDER BY role ASC, created_at ASC", (version["id"],))
    representations = [_representation_summary(row) for row in stored]
    roles = {row["role"] for row in stored}
    visual_status = "missing"
    if "turnaround_sheet" in roles or {"front", "side", "back"} <= roles:
        visual_status = "ready"
    elif representations:
        visual_status = "partial"
    voice = None
    voice_status = "missing"
    bindings = _rows(conn, "SELECT * FROM character_voice_bindings WHERE asset_version_id = ? LIMIT 1",
                     (version["id"],))
    if bindings:
        profiles = _rows(conn, "SELECT * FROM voice_profiles WHERE id = ? AND user_id = ? LIMIT 1",
                         (bindings[0]["voice_profile_id"], user_id))
        if profiles and profiles[0]["status"] == "active":
            voice = {"profile": _voice_profile_summary(profiles[0]),
                     "instructions": bindings[0]["instructions"] or ""}
            voice_status = "ready"
        else:
            voice_status = "unavailable"
    return {"versionId": version["id"], "version": version["version"] or 0,
            "definition": definition, "representations": representations,
            **({"voice": voice} if voice else {}),
            "visualStatus": visual_status, "voiceStatus": voice_status}


def _asset_preview(payload_json):
    try:
        payload = json.loads(payload_json or "")
    except ValueError:
        return "", "", "", 0
    if not isinstance(payload, dict):
        return "", "", "", 0
    data = payload.get("data")
    if not isinstance(data, dict):
        data = {}
    values = {}
    for key in ("storageKey", "content", "source"):
        value = data.get(key)
        if value is None:
            values[key] = ""
        elif isinstance(value, str):
            values[key] = value.strip()
        else:
            return "", "", "", 0
    duration = data.get("durationMs")
    if duration is None:
        duration = 0
    elif isinstance(duration, bool) or not isinstance(duration, int):
        return "", "", "", 0
    content = values["content"]
    if len(content) > 240:
        content = content[:240] + "…"
    return values["storageKey"], content, values["source"], duration


def _asset_usages(conn, project_id, asset_id):
    shot_roles = [row[0] for row in conn.execute(
        "SELECT DISTINCT shot_asset_references.role FROM shot_asset_references "
        "JOIN shots ON shots.id = shot_asset_references.shot_id "
        "JOIN asset_versions ON asset_versions.id = shot_asset_references.asset_version_id "
        "WHERE shots.project_id = ? AND asset_versions.asset_id = ? "
        "ORDER BY shot_asset_references.role ASC", (project_id, asset_id)).fetchall()]
    representation_roles = [row[0] for row in conn.execute(
        "SELECT DISTINCT asset_representations.role FROM asset_representations "
        "JOIN asset_versions ON asset_versions.id = asset_representations.asset_version_id "
        "JOIN project_asset_links ON project_asset_links.asset_id = asset_versions.asset_id "
        "WHERE project_asset_links.project_id = ? AND asset_versions.asset_id = ?",
        (project_id, asset_id)).fetchall()]
    return sorted({role for role in shot_roles + representation_roles if role})


def asset_summary(conn, user_id, project_id, asset):
    version_count = conn.execute("SELECT COUNT(*) FROM asset_versions WHERE asset_id = ?",
                                 (asset["id"],)).fetchone()[0]
    usages = _asset_usages(conn, project_id, asset["id"])
    link = _first(conn, "SELECT * FROM project_asset_links WHERE project_id = ? AND asset_id = ? LIMIT 1",
                  (project_id, asset["id"]))
    storage_key, preview_text, source, duration_ms = _asset_preview(asset["payload_json"])
    out = {"id": asset["id"], "title": asset["title"] or "", "mediaType": asset["kind"],
           "category": asset["category"], "status": asset["status"]}
    if asset.get("primary_version_id"):
        out["primaryVersionId"] = asset["primary_version_id"]
    out["versionCount"] = version_count
    out["usages"] = usages
    if link.get("folder_id"):
        out["folderId"] = link["folder_id"]
    out["position"] = link["position"] or 0
    if storage_key:
        out["storageKey"] = storage_key
    if duration_ms:
        out["durationMs"] = duration_ms
    if preview_text:
        out["previewText"] = preview_text
    out["updatedAt"] = _ts(asset["updated_at"])
    if source:
        out["source"] = source
    if asset["category"] == "character" and asset.get("primary_version_id"):
        out["character"] = _character_card(conn, user_id, asset)
    return out


def _workflow_details(conn, instances):
    result = []
    for instance in instances:
        steps = _rows(conn, "SELECT * FROM workflow_step_instances WHERE workflow_instance_id = ? "
                            "ORDER BY position ASC", (instance["id"],))
        result.append({"instance": instance_json(instance), "steps": [step_json(step) for step in steps]})
    return result


def _scan_list(rows, serialize):
    # 空结果返回 None（序列化为 JSON null），与列表查询返回空数组区分开。
    if not rows:
        return None
    return [serialize(row) for row in rows]


def _snapshot(conn, user_id, project_id):
    units = _rows(conn, "SELECT id, project_id, kind, title, word_count, status, position, created_at, updated_at "
                        "FROM project_units WHERE project_id = ? ORDER BY position ASC, created_at ASC",
                  (project_id,))
    canvases = _rows(conn, "SELECT id, user_id, project_id, title, revision, created_at, updated_at "
                           "FROM canvas_projects WHERE user_id = ? AND project_id = ? ORDER BY updated_at DESC",
                     (user_id, project_id))
    links = _rows(conn, "SELECT * FROM canvas_unit_links WHERE project_id = ? ORDER BY created_at ASC",
                  (project_id,))
    folders = _rows(conn, "SELECT * FROM project_asset_folders WHERE project_id = ? "
                          "ORDER BY parent_id ASC, position ASC, created_at ASC", (project_id,))
    shots = _rows(conn, "SELECT * FROM shots WHERE project_id = ? ORDER BY unit_id ASC, position ASC",
                  (project_id,))
    revisions = _rows(conn, "SELECT shot_revisions.* FROM shot_revisions "
                            "JOIN shots ON shots.id = shot_revisions.shot_id "
                            "WHERE shots.project_id = ? ORDER BY shots.unit_id ASC, shots.position ASC, "
                            "shot_revisions.version ASC", (project_id,))
    artifacts = _rows(conn, "SELECT * FROM shot_artifacts WHERE project_id = ? "
                            "ORDER BY unit_id ASC, shot_id ASC, type ASC, version ASC", (project_id,))
    references = _rows(conn, "SELECT shot_asset_references.* FROM shot_asset_references "
                             "JOIN shots ON shots.id = shot_asset_references.shot_id "
                             "WHERE shots.project_id = ? ORDER BY shot_asset_references.created_at ASC",
                       (project_id,))
    candidates = _rows(conn, "SELECT * FROM project_asset_candidates WHERE project_id = ? "
                             "ORDER BY created_at ASC", (project_id,))
    return {"units": [unit_json(row) for row in units],
            "canvases": [canvas_json(row) for row in canvases],
            "canvasUnitLinks": [link_json(row) for row in links],
            "assetFolders": [asset_folder_json(row) for row in folders],
            "shots": [shot_json(row) for row in shots],
            "shotRevisions": _scan_list(revisions, shot_revision_json),
            "shotArtifacts": [shot_artifact_json(row) for row in artifacts],
            "shotReferences": _scan_list(references, shot_reference_json),
            "assetCandidates": [candidate_json(row) for row in candidates]}


def project_detail(conn, user_id, project_id):
    project = _owned(conn, user_id, project_id)
    snapshot = _snapshot(conn, user_id, project["id"])
    assets = _rows(conn, "SELECT assets.* FROM assets "
                         "JOIN project_asset_links ON project_asset_links.asset_id = assets.id "
                         "WHERE assets.user_id = ? AND project_asset_links.project_id = ? "
                         "ORDER BY assets.updated_at DESC", (user_id, project["id"]))
    instances = _rows(conn, "SELECT * FROM workflow_instances WHERE project_id = ? ORDER BY created_at ASC",
                      (project["id"],))
    return {"project": project_json(project), **snapshot,
            "assets": [asset_summary(conn, user_id, project["id"], asset) for asset in assets],
            "workflows": _workflow_details(conn, instances),
            "tasks": tasks_with_options(conn, user_id, 100, project["id"])}


def _enriched_references(conn, user_id, project_id, references, asset_summaries):
    version_ids = [row["asset_version_id"] for row in references]
    versions, representations = [], []
    if version_ids:
        placeholders = ",".join("?" * len(version_ids))
        versions = _rows(conn, "SELECT asset_versions.* FROM asset_versions "
                               "JOIN project_asset_links ON project_asset_links.asset_id = asset_versions.asset_id "
                               f"WHERE project_asset_links.project_id = ? AND asset_versions.id IN ({placeholders})",
                         [project_id] + version_ids)
        representations = _rows(conn, "SELECT * FROM asset_representations "
                                      f"WHERE asset_version_id IN ({placeholders}) "
                                      "ORDER BY asset_version_id ASC, role ASC, created_at ASC", version_ids)
    version_by_id = {version["id"]: version for version in versions}
    asset_by_id = {asset["id"]: asset for asset in asset_summaries}
    representations_by_version = {}
    for row in representations:
        representations_by_version.setdefault(row["asset_version_id"], []).append(_representation_summary(row))
    result = []
    for reference in references:
        version = version_by_id.get(reference["asset_version_id"])
        if version is None:
            raise AppError(400, "镜头引用的资产版本不可用")
        asset = asset_by_id.get(version["asset_id"])
        if asset is None:
            raise AppError(400, "镜头引用的项目资产不可用")
        result.append({**shot_reference_json(reference), "asset": asset,
                       "referencedVersion": {"id": version["id"], "assetId": version["asset_id"],
                                             "version": version["version"] or 0,
                                             "representations": representations_by_version.get(version["id"], [])}})
    return result


def project_unit_workspace(conn, user_id, project_id, unit_id):
    _owned(conn, user_id, project_id)
    unit = _first(conn, "SELECT * FROM project_units WHERE id = ? AND project_id = ? LIMIT 1",
                  (unit_id, project_id))
    shots = _rows(conn, "SELECT * FROM shots WHERE project_id = ? AND unit_id = ? "
                        "ORDER BY position ASC, created_at ASC", (project_id, unit_id))
    revisions = _rows(conn, "SELECT shot_revisions.* FROM shot_revisions "
                            "JOIN shots ON shots.id = shot_revisions.shot_id "
                            "WHERE shots.project_id = ? AND shots.unit_id = ? "
                            "ORDER BY shots.position ASC, shot_revisions.version ASC", (project_id, unit_id))
    artifacts = _rows(conn, "SELECT * FROM shot_artifacts WHERE project_id = ? AND unit_id = ? "
                            "ORDER BY shot_id ASC, type ASC, version ASC", (project_id, unit_id))
    references = _rows(conn, "SELECT shot_asset_references.* FROM shot_asset_references "
                             "JOIN shots ON shots.id = shot_asset_references.shot_id "
                             "WHERE shots.project_id = ? AND shots.unit_id = ? "
                             "ORDER BY shot_asset_references.created_at ASC", (project_id, unit_id))
    candidates = _rows(conn, "SELECT * FROM project_asset_candidates "
                             "WHERE project_id = ? AND (unit_id = ? OR unit_id = '') ORDER BY created_at ASC",
                       (project_id, unit_id))
    assets = _rows(conn, "SELECT DISTINCT assets.* FROM assets "
                         "JOIN project_asset_links pal ON pal.asset_id = assets.id AND pal.project_id = ? "
                         "JOIN asset_versions av ON av.asset_id = assets.id "
                         "JOIN shot_asset_references sar ON sar.asset_version_id = av.id "
                         "JOIN shots s ON s.id = sar.shot_id AND s.project_id = ? AND s.unit_id = ? "
                         "WHERE assets.user_id = ? ORDER BY assets.updated_at DESC",
                   (project_id, project_id, unit_id, user_id))
    summaries = [asset_summary(conn, user_id, project_id, asset) for asset in assets]
    instances = _rows(conn, "SELECT * FROM workflow_instances WHERE project_id = ? AND unit_id = ? "
                            "ORDER BY created_at ASC", (project_id, unit_id))
    enriched = _enriched_references(conn, user_id, project_id, references, summaries)
    recent = tasks_with_options(conn, user_id, 100, project_id)
    active = tasks_with_options(conn, user_id, 100, project_id, active_only=True)
    seen, project_tasks = set(), []
    for task in active + recent:
        if task["id"] in seen:
            continue
        seen.add(task["id"])
        project_tasks.append(task)
    shot_ids = {shot["id"] for shot in shots}
    tasks = []
    for task in project_tasks:
        context = task.get("clientContext")
        if not context:
            continue
        if context.get("chapterId") == unit_id or context.get("shotId") in shot_ids:
            tasks.append(task)
    return {"unit": unit_json(unit), "workflows": _workflow_details(conn, instances),
            "shots": [shot_json(row) for row in shots],
            "shotRevisions": _scan_list(revisions, shot_revision_json),
            "shotArtifacts": [shot_artifact_json(row) for row in artifacts],
            "shotReferences": enriched,
            "assetCandidates": [candidate_json(row) for row in candidates],
            "assets": summaries, "tasks": tasks}