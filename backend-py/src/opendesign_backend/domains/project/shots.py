"""B4c-5c 项目分镜域：镜头创建/整章替换/版本/删除/素材引用（sourceTaskID 幂等路径随 B4c-5d）。"""
import json

from ...kernel.json_wire import canonical_json
from ...kernel.errors import AppError, type_label, value_type_name
from ..library import _INT64_MAX
from ..projects import (NotFound, REVISION_CONFLICT_MSG, _active, _bump, _bump_cas, _first,
                       _invalidate_unit_workflow, _new_id, _now_pair, _rows, _tx)
from .reads import shot_json, shot_revision_json, shot_reference_json
from ...runtime.dbutil import _db_now

_SHOT_STATUSES = ("draft", "ready", "running", "review", "completed", "failed")
_SHOT_ASSET_ROLES = ("reference", "start_frame", "end_frame", "keyframe", "storyboard", "output")


def _shot_row(conn, project_id, shot_id):
    return _first(conn, "SELECT * FROM shots WHERE id = ? AND project_id = ? LIMIT 1",
                  (shot_id, project_id))


def _unit_row(conn, project_id, unit_id):
    return _first(conn, "SELECT * FROM project_units WHERE id = ? AND project_id = ? LIMIT 1",
                  (unit_id, project_id))


def _version_for_project(conn, project_id, version_id):
    return _first(conn, "SELECT asset_versions.* FROM asset_versions "
                        "JOIN project_asset_links ON project_asset_links.asset_id = asset_versions.asset_id "
                        "WHERE project_asset_links.project_id = ? AND asset_versions.id = ? LIMIT 1",
                  (project_id, version_id))


def _new_shot_revision(user_id, shot_id, input_rev, fallback_description, fallback_duration, now):
    plot = (input_rev["plotDescription"] or "").strip()
    if not plot:
        plot = (fallback_description or "").strip()
    if not plot:
        raise AppError(400, "镜头画面描述不能为空")
    duration = input_rev["durationMs"]
    if duration == 0:
        duration = fallback_duration
    if duration < 0:
        raise AppError(400, "镜头时长不能为负数")
    action_beats = "[]"
    if input_rev["actionBeats"] is not None:
        action_beats = canonical_json(input_rev["actionBeats"])
    return {"id": _new_id(), "shot_id": shot_id, "version": 0,
            "plot_description": plot, "action": (input_rev["action"] or "").strip(),
            "dialogue": (input_rev["dialogue"] or "").strip(),
            "shot_size": (input_rev["shotSize"] or "").strip(),
            "camera_angle": (input_rev["cameraAngle"] or "").strip(),
            "camera_movement": (input_rev["cameraMovement"] or "").strip(),
            "duration_ms": duration, "image_prompt": (input_rev["imagePrompt"] or "").strip(),
            "video_prompt": (input_rev["videoPrompt"] or "").strip(),
            "negative_prompt": (input_rev["negativePrompt"] or "").strip(),
            "continuity_notes": (input_rev["continuityNotes"] or "").strip(),
            "action_beats_json": action_beats, "created_by": user_id, "created_at": now}


def _insert_revision(conn, revision):
    conn.execute("INSERT INTO shot_revisions (id, shot_id, version, plot_description, action, "
                 "dialogue, shot_size, camera_angle, camera_movement, duration_ms, image_prompt, "
                 "video_prompt, negative_prompt, continuity_notes, action_beats_json, created_by, "
                 "created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                 (revision["id"], revision["shot_id"], revision["version"],
                  revision["plot_description"], revision["action"], revision["dialogue"],
                  revision["shot_size"], revision["camera_angle"], revision["camera_movement"],
                  revision["duration_ms"], revision["image_prompt"], revision["video_prompt"],
                  revision["negative_prompt"], revision["continuity_notes"],
                  revision["action_beats_json"], revision["created_by"], revision["created_at"]))


def _stale_artifacts(conn, shot_id, now):
    conn.execute("UPDATE shot_artifacts SET status = 'stale', selected = 0, updated_at = ? "
                 "WHERE shot_id = ? AND status NOT IN ('failed','stale')", (now, shot_id))


def _save_shot_with_revision(conn, user_id, shot, revision, create, expected_revision_id):
    with _tx(conn):
        _active(conn, user_id, shot["project_id"])
        if (shot["unit_id"] or "").strip():
            _unit_row(conn, shot["project_id"], shot["unit_id"])
        if create:
            conn.execute("INSERT INTO shots (id, project_id, unit_id, current_revision_id, title, "
                         "description, position, duration_ms, status, created_at, updated_at) "
                         "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                         (shot["id"], shot["project_id"], shot["unit_id"], shot["current_revision_id"],
                          shot["title"], shot["description"], shot["position"], shot["duration_ms"],
                          shot["status"], shot["created_at"], shot["updated_at"]))
        else:
            if (expected_revision_id or "").strip():
                cur = conn.execute("UPDATE shots SET unit_id = ?, title = ?, description = ?, "
                                   "position = ?, duration_ms = ?, status = ?, updated_at = ? "
                                   "WHERE id = ? AND project_id = ? AND current_revision_id = ?",
                                   (shot["unit_id"], shot["title"], shot["description"],
                                    shot["position"], shot["duration_ms"], shot["status"],
                                    shot["updated_at"], shot["id"], shot["project_id"],
                                    expected_revision_id))
            else:
                cur = conn.execute("UPDATE shots SET unit_id = ?, title = ?, description = ?, "
                                   "position = ?, duration_ms = ?, status = ?, updated_at = ? "
                                   "WHERE id = ? AND project_id = ? AND (current_revision_id IS NULL "
                                   "OR current_revision_id = '')",
                                   (shot["unit_id"], shot["title"], shot["description"],
                                    shot["position"], shot["duration_ms"], shot["status"],
                                    shot["updated_at"], shot["id"], shot["project_id"]))
            if cur.rowcount != 1:
                raise AppError(409, REVISION_CONFLICT_MSG)
        max_version = conn.execute("SELECT COALESCE(MAX(version), 0) FROM shot_revisions "
                                   "WHERE shot_id = ?", (shot["id"],)).fetchone()[0]
        revision["version"] = max_version + 1
        _insert_revision(conn, revision)
        shot["current_revision_id"] = revision["id"]
        conn.execute("UPDATE shots SET current_revision_id = ?, description = ?, duration_ms = ?, "
                     "status = ?, updated_at = ? WHERE id = ? AND project_id = ?",
                     (revision["id"], shot["description"], shot["duration_ms"], shot["status"],
                      shot["updated_at"], shot["id"], shot["project_id"]))
        if not create:
            _stale_artifacts(conn, shot["id"], shot["updated_at"])
        _invalidate_unit_workflow(conn, shot["project_id"], shot["unit_id"], "storyboard",
                                  shot["updated_at"])
        _bump(conn, shot["project_id"], shot["updated_at"])


def create_project_shot(conn, user_id, project_id, req):
    _active(conn, user_id, project_id)
    unit_id = (req["unitId"] or "").strip()
    if unit_id:
        _unit_row(conn, project_id, unit_id)
    title = (req["title"] or "").strip()
    if not title:
        raise AppError(400, "镜头标题不能为空")
    if req["position"] < 0 or req["durationMs"] < 0:
        raise AppError(400, "镜头顺序和时长不能为负数")
    now, _ = _now_pair()
    shot_id = (req["id"] or "").strip()
    create = not shot_id
    status = (req["status"] or "").strip()
    expected_revision_id = ""
    if create:
        shot_id = _new_id()
        if not status:
            status = "draft"
    else:
        existing = _shot_row(conn, project_id, shot_id)
        if not unit_id:
            unit_id = existing["unit_id"]
        if not status:
            status = existing["status"]
        now = existing["created_at"]
        expected_revision_id = existing["current_revision_id"]
    if status not in _SHOT_STATUSES:
        raise AppError(400, "不支持的镜头状态")
    updated_at, _ = _now_pair()
    description = (req["description"] or "").strip()
    revision = _new_shot_revision(user_id, shot_id, req["revision"], description,
                                  req["durationMs"], updated_at)
    shot = {"id": shot_id, "project_id": project_id, "unit_id": unit_id,
            "current_revision_id": revision["id"], "title": title,
            "description": revision["plot_description"], "position": req["position"],
            "duration_ms": revision["duration_ms"], "status": status,
            "created_at": now, "updated_at": updated_at}
    _save_shot_with_revision(conn, user_id, shot, revision, create, expected_revision_id)
    return shot_json(shot)


def _assert_shot_expectations(conn, project_id, unit_id, expected_ids, expected_pointers):
    current = _rows(conn, "SELECT id, current_revision_id FROM shots "
                          "WHERE project_id = ? AND unit_id = ?", (project_id, unit_id))
    if expected_ids is not None:
        if sorted(row["id"] for row in current) != sorted(expected_ids):
            raise AppError(409, "本章分镜已发生变化，请刷新后重新确认",
                           reason="project_unit_shots_changed")
    if expected_pointers is not None:
        if len(current) != len(expected_pointers):
            raise AppError(409, "本章分镜已发生变化，请刷新后重新确认",
                           reason="project_unit_shots_changed")
        for row in current:
            expected = expected_pointers.get(row["id"])
            if expected is None or expected != (row["current_revision_id"] or ""):
                raise AppError(409, "本章分镜已发生变化，请刷新后重新确认",
                               reason="project_unit_shots_changed")


def _replace_tx(conn, user_id, project_id, unit_id, shots, revisions, references,
                expected_ids, expected_pointers, expected_revision, now):
    _active(conn, user_id, project_id)
    _unit_row(conn, project_id, unit_id)
    seen = set()
    for reference in references:
        version_id = reference["asset_version_id"]
        if version_id in seen:
            continue
        seen.add(version_id)
        _version_for_project(conn, project_id, version_id)
    _assert_shot_expectations(conn, project_id, unit_id, expected_ids, expected_pointers)
    shot_ids = [row[0] for row in conn.execute(
        "SELECT id FROM shots WHERE project_id = ? AND unit_id = ?",
        (project_id, unit_id)).fetchall()]
    conn.execute("DELETE FROM shot_artifacts WHERE project_id = ? AND unit_id = ?",
                 (project_id, unit_id))
    if shot_ids:
        ph = ",".join("?" * len(shot_ids))
        conn.execute(f"DELETE FROM shot_revisions WHERE shot_id IN ({ph})", shot_ids)
        conn.execute(f"DELETE FROM shot_asset_references WHERE shot_id IN ({ph})", shot_ids)
        conn.execute(f"DELETE FROM project_asset_candidates WHERE project_id = ? "
                     f"AND shot_id IN ({ph})", [project_id] + shot_ids)
    conn.execute("DELETE FROM shots WHERE project_id = ? AND unit_id = ?", (project_id, unit_id))
    for shot in shots:
        conn.execute("INSERT INTO shots (id, project_id, unit_id, current_revision_id, title, "
                     "description, position, duration_ms, status, created_at, updated_at) "
                     "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                     (shot["id"], project_id, unit_id, shot["current_revision_id"], shot["title"],
                      shot["description"], shot["position"], shot["duration_ms"], "draft",
                      now, now))
    for revision in revisions:
        _insert_revision(conn, revision)
    for reference in references:
        conn.execute("INSERT INTO shot_asset_references (id, shot_id, asset_version_id, role, "
                     "status, created_at) VALUES (?,?,?,?,?,?)",
                     (reference["id"], reference["shot_id"], reference["asset_version_id"],
                      "reference", "linked", now))
    bump_now = _db_now()
    _invalidate_unit_workflow(conn, project_id, unit_id, "storyboard", bump_now)
    try:
        _bump_cas(conn, project_id, expected_revision, bump_now)
    except AppError as exc:
        raise AppError(409, REVISION_CONFLICT_MSG, reason="project_revision_conflict") from exc


def replace_project_unit_shots(conn, user_id, project_id, unit_id, req):
    from .. import chapter_apply, operations
    _active(conn, user_id, project_id)
    unit_id = (unit_id or "").strip()
    _unit_row(conn, project_id, unit_id)
    inputs = req["shots"] or []
    if len(inputs) == 0 or len(inputs) > 200:
        raise AppError(400, "章节分镜数量必须在 1 到 200 之间")
    current_shots = _rows(conn, "SELECT * FROM shots WHERE project_id = ? AND unit_id = ? "
                                "ORDER BY position ASC, created_at ASC", (project_id, unit_id))
    expected_ids = req["expectedShotIds"]
    if expected_ids is None:
        expected_ids = [shot["id"] for shot in current_shots]
    expected_pointers = {shot["id"]: shot["current_revision_id"] or "" for shot in current_shots}
    if req["expectedRevision"] <= 0:
        raise AppError(400, "请刷新后再保存分镜")
    now, rfc = _now_pair()
    shots, revisions, references = [], [], []
    for position, item in enumerate(inputs):
        title = (item["title"] or "").strip()
        description = (item["description"] or "").strip()
        if not title or not description or item["durationMs"] < 0:
            raise AppError(400, "分镜标题、描述或时长无效")
        shot_id = _new_id()
        revision = _new_shot_revision(user_id, shot_id, item["revision"], description,
                                      item["durationMs"], now)
        revision["version"] = 1
        shots.append({"id": shot_id, "project_id": project_id, "unit_id": unit_id,
                      "current_revision_id": revision["id"], "title": title,
                      "description": revision["plot_description"], "position": position,
                      "duration_ms": revision["duration_ms"], "status": "draft",
                      "created_at": now, "updated_at": now,
                      "created_at_rfc": rfc, "updated_at_rfc": rfc})
        revisions.append(revision)
        seen_versions = set()
        for raw_version_id in item["assetVersionIds"] or []:
            version_id = (raw_version_id or "").strip()
            if not version_id or version_id in seen_versions:
                continue
            if len(seen_versions) >= 6:
                raise AppError(400, "单个分镜最多引用 6 个资产版本")
            _version_for_project(conn, project_id, version_id)
            seen_versions.add(version_id)
            references.append({"id": _new_id(), "shot_id": shot_id, "asset_version_id": version_id,
                               "role": "reference", "status": "linked", "created_at": now})
    source = chapter_apply.resolve_source(
        conn, user_id, project_id, unit_id, req["sourceTaskId"], "storyboard",
        chapter_apply.storyboard_payload(unit_id, inputs))
    if source is None:
        with _tx(conn):
            _replace_tx(conn, user_id, project_id, unit_id, shots, revisions, references,
                        expected_ids, expected_pointers, req["expectedRevision"], now)
        return [shot_json(shot) for shot in shots]
    receipt = chapter_apply.marshal_receipt(source["task_id"], project_id, unit_id, "storyboard",
                                            shots=shots)

    def fn(tx_conn):
        _replace_tx(tx_conn, user_id, project_id, unit_id, shots, revisions, references,
                    expected_ids, expected_pointers, req["expectedRevision"], now)
        return receipt

    try:
        result, replayed = operations.run(conn, user_id, source["op_id"], source["op"],
                                          source["payload_hash"], fn)
    except Exception as exc:
        raise chapter_apply.map_chapter_apply_error(exc)
    if replayed:
        stored = chapter_apply.parse_receipt(result)
        return stored.get("shots") or []
    return [shot_json(shot) for shot in shots]


def create_shot_revision(conn, user_id, project_id, shot_id, input_rev):
    _active(conn, user_id, project_id)
    shot = dict(_shot_row(conn, project_id, (shot_id or "").strip()))
    now, _ = _now_pair()
    revision = _new_shot_revision(user_id, shot["id"], input_rev, shot["description"],
                                  shot["duration_ms"], now)
    expected_revision_id = shot["current_revision_id"]
    shot["description"] = revision["plot_description"]
    shot["duration_ms"] = revision["duration_ms"]
    shot["status"] = "draft"
    shot["updated_at"] = now
    _save_shot_with_revision(conn, user_id, shot, revision, False, expected_revision_id)
    return shot_json(shot), shot_revision_json(revision)


def delete_project_shot(conn, user_id, project_id, shot_id):
    _active(conn, user_id, project_id)
    shot_id = (shot_id or "").strip()
    if not shot_id:
        raise AppError(400, "镜头不能为空")
    _shot_row(conn, project_id, shot_id)
    now = _db_now()
    with _tx(conn):
        _active(conn, user_id, project_id)
        shot = _shot_row(conn, project_id, shot_id)
        conn.execute("DELETE FROM production_task_links WHERE project_id = ? AND shot_id = ?",
                     (project_id, shot_id))
        conn.execute("DELETE FROM shot_artifacts WHERE project_id = ? AND shot_id = ?",
                     (project_id, shot_id))
        conn.execute("DELETE FROM shot_revisions WHERE shot_id = ?", (shot_id,))
        conn.execute("DELETE FROM shot_asset_references WHERE shot_id = ?", (shot_id,))
        conn.execute("DELETE FROM project_asset_candidates WHERE project_id = ? AND shot_id = ?",
                     (project_id, shot_id))
        cur = conn.execute("DELETE FROM shots WHERE id = ? AND project_id = ?", (shot_id, project_id))
        if cur.rowcount != 1:
            raise NotFound()
        remaining = _rows(conn, "SELECT id, position FROM shots WHERE project_id = ? AND unit_id = ? "
                                "ORDER BY position ASC, created_at ASC, id ASC",
                          (project_id, shot["unit_id"]))
        for position, item in enumerate(remaining):
            if item["position"] == position:
                continue
            conn.execute("UPDATE shots SET position = ? WHERE id = ? AND project_id = ?",
                         (position, item["id"], project_id))
        _invalidate_unit_workflow(conn, project_id, shot["unit_id"], "storyboard", now)
        _bump(conn, project_id, now)


def link_shot_asset(conn, user_id, project_id, shot_id, req):
    _active(conn, user_id, project_id)
    _shot_row(conn, project_id, shot_id)
    version_id = (req["assetVersionId"] or "").strip()
    _version_for_project(conn, project_id, version_id)
    role = (req["role"] or "").strip()
    if role not in _SHOT_ASSET_ROLES:
        raise AppError(400, "不支持的镜头素材用途")
    now = _db_now()
    reference = {"id": _new_id(), "shot_id": shot_id, "asset_version_id": version_id,
                 "role": role, "status": "linked", "created_at": now}
    with _tx(conn):
        _active(conn, user_id, project_id)
        _shot_row(conn, project_id, shot_id)
        _version_for_project(conn, project_id, version_id)
        cur = conn.execute("UPDATE shot_asset_references SET status = ? "
                           "WHERE shot_id = ? AND asset_version_id = ? AND role = ?",
                           ("linked", shot_id, version_id, role))
        if cur.rowcount == 0:
            conn.execute("INSERT INTO shot_asset_references (id, shot_id, asset_version_id, role, "
                         "status, created_at) VALUES (?,?,?,?,?,?)",
                         (reference["id"], shot_id, version_id, role, "linked", now))
        else:
            existing = _first(conn, "SELECT * FROM shot_asset_references "
                                    "WHERE shot_id = ? AND asset_version_id = ? AND role = ? LIMIT 1",
                              (shot_id, version_id, role))
            reference["id"] = existing["id"]
            reference["created_at"] = existing["created_at"]
        _stale_artifacts(conn, shot_id, now)
        shot = _shot_row(conn, project_id, shot_id)
        _invalidate_unit_workflow(conn, project_id, shot["unit_id"], "storyboard", now)
        _bump(conn, project_id, now)
    return shot_reference_json(reference)


def unlink_shot_asset(conn, user_id, project_id, shot_id, reference_id):
    _active(conn, user_id, project_id)
    _shot_row(conn, project_id, shot_id)
    reference_id = (reference_id or "").strip()
    if not reference_id:
        raise AppError(400, "镜头资产引用不能为空")
    now = _db_now()
    deleted = False
    with _tx(conn):
        _active(conn, user_id, project_id)
        cur = conn.execute("DELETE FROM shot_asset_references WHERE id = ? AND shot_id = ?",
                           (reference_id, shot_id))
        if cur.rowcount != 0:
            deleted = True
            _stale_artifacts(conn, shot_id, now)
            shot = _shot_row(conn, project_id, shot_id)
            _invalidate_unit_workflow(conn, project_id, shot["unit_id"], "storyboard", now)
            _bump(conn, project_id, now)
    if not deleted:
        raise AppError(404, "镜头资产引用不存在", reason="not_found")

_REVISION_STR_FIELDS = ("plotDescription", "action", "dialogue", "shotSize", "cameraAngle",
                        "cameraMovement", "imagePrompt", "videoPrompt", "negativePrompt",
                        "continuityNotes")
_SHOT_STR_FIELDS = ("id", "unitId", "title", "description", "status")


def _zero_revision():
    rev = {key: "" for key in _REVISION_STR_FIELDS}
    rev["durationMs"] = 0
    rev["actionBeats"] = None
    return rev


def _bind_revision(value, prefix):
    rev = _zero_revision()
    if value is None:
        return rev
    if not isinstance(value, dict):
        raise AppError(400, f"字段 {prefix} 期望是 JSON 对象，实际是{value_type_name(value)}")
    for key in _REVISION_STR_FIELDS:
        item = value.get(key)
        if item is None:
            continue
        if not isinstance(item, str):
            raise AppError(400, f"字段 {prefix}.{key} 期望{type_label('string')}，实际是{value_type_name(item)}")
        rev[key] = item
    duration = value.get("durationMs")
    if duration is not None:
        if isinstance(duration, bool) or not isinstance(duration, (int, float)):
            raise AppError(400, f"字段 {prefix}.durationMs 期望{type_label('int64')}，实际是{value_type_name(duration)}")
        if isinstance(duration, float) or duration > _INT64_MAX or duration < -(1 << 63):
            raise AppError(400, f"字段 {prefix}.durationMs 需要{type_label('int64')}，数值 {duration} 超出可接受范围")
        rev["durationMs"] = duration
    beats = value.get("actionBeats")
    if beats is not None:
        if not isinstance(beats, list):
            raise AppError(400, f"字段 {prefix}.actionBeats 期望是 JSON 对象数组，实际是{value_type_name(beats)}")
        for element in beats:
            if element is not None and not isinstance(element, dict):
                raise AppError(400, f"字段 {prefix}.actionBeats 每一项期望是 JSON 对象，实际是{value_type_name(element)}")
        rev["actionBeats"] = beats
    return rev


def _bind_shot_fields(value, prefix, with_id):
    shot = {key: "" for key in _SHOT_STR_FIELDS}
    shot["position"] = 0
    shot["durationMs"] = 0
    shot["revision"] = _zero_revision()
    shot["assetVersionIds"] = None
    if not isinstance(value, dict):
        raise AppError(400, f"字段 {prefix} 必须是 JSON 对象，实际是{value_type_name(value)}")
    for key in _SHOT_STR_FIELDS:
        if not with_id and key == "id":
            continue
        item = value.get(key)
        if item is None:
            continue
        if not isinstance(item, str):
            raise AppError(400, f"字段 {prefix}.{key} 期望{type_label('string')}，实际是{value_type_name(item)}")
        shot[key] = item
    for key, schema_name in (("position", "int"), ("durationMs", "int64")):
        item = value.get(key)
        if item is None:
            continue
        if isinstance(item, bool) or not isinstance(item, (int, float)):
            raise AppError(400, f"字段 {prefix}.{key} 期望{type_label(schema_name)}，实际是{value_type_name(item)}")
        if isinstance(item, float) or item > _INT64_MAX or item < -(1 << 63):
            raise AppError(400, f"字段 {prefix}.{key} 需要{type_label(schema_name)}，数值 {item} 超出可接受范围")
        shot[key] = item
    if "revision" in value:
        shot["revision"] = _bind_revision(value["revision"], prefix + ".revision")
    versions = value.get("assetVersionIds")
    if versions is not None:
        if not isinstance(versions, list):
            raise AppError(400, f"字段 {prefix}.assetVersionIds 期望{type_label('[]string')}，实际是{value_type_name(versions)}")
        items = []
        for index, element in enumerate(versions):
            if element is None:
                items.append("")
            elif isinstance(element, str):
                items.append(element)
            else:
                raise AppError(400, f"字段 {prefix}.assetVersionIds.{index} 期望{type_label('string')}，实际是{value_type_name(element)}")
        shot["assetVersionIds"] = items
    return shot


def bind_create_shot(body):
    from ..library import bind_struct
    req = bind_struct(body, {"id": "string", "unitId": "string", "title": "string",
                             "description": "string", "position": "int", "durationMs": "int64",
                             "status": "string", "revision": "raw"})
    revision = req["revision"]
    req["revision"] = _bind_revision(json.loads(revision) if revision is not None else None,
                                     "revision")
    return req


def bind_replace_shots(body):
    from ..library import bind_struct
    req = bind_struct(body, {"shots": "raw", "expectedShotIds": "[]string",
                             "expectedRevision": "int64", "sourceTaskId": "string"})
    raw = req["shots"]
    if raw is None:
        req["shots"] = None
        return req
    value = json.loads(raw)
    if not isinstance(value, list):
        raise AppError(400, f"字段 shots 期望是 JSON 对象数组，实际是{value_type_name(value)}")
    shots = []
    for index, element in enumerate(value):
        if element is None:
            shots.append(_bind_shot_fields({}, f"shots[{index}]", False))
            continue
        shots.append(_bind_shot_fields(element, f"shots[{index}]", False))
    req["shots"] = shots
    return req


def bind_shot_revision(body):
    from ..library import bind_struct
    req = bind_struct(body, {key: "string" for key in _REVISION_STR_FIELDS} |
                      {"durationMs": "int64", "actionBeats": "raw"})
    beats = req["actionBeats"]
    req["actionBeats"] = json.loads(beats) if beats is not None else None
    if req["actionBeats"] is not None:
        if not isinstance(req["actionBeats"], list):
            raise AppError(400, f"字段 actionBeats 期望是 JSON 对象数组，实际是{value_type_name(req['actionBeats'])}")
        for element in req["actionBeats"]:
            if element is not None and not isinstance(element, dict):
                raise AppError(400, f"字段 actionBeats 每一项期望是 JSON 对象，实际是{value_type_name(element)}")
    return req
