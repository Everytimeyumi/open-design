"""素材删除 + 资源引用快照 + 删除 outbox。

周期性清理循环（15s ticker/回收站过期/孤儿资源）属 P4-B3；本模块实现同步删除路径
与删除触发的即时 drain。drain 同步执行，调用返回前即完成本轮处理，结果可预期。
"""
import json
import math
from datetime import datetime, timedelta
from pathlib import Path

from ..kernel.errors import AppError
from .library import (
    _STORAGE_LOCK,
    _asset_for_user,
    _walk_references,
    document_referenced_ids,
    resource_id,
    valid_id,
)
from .resources import _blob_path
from ..runtime.dbutil import _db_now, _new_id, _tx
from .uploads import UNATTRIBUTED_DAY, _quota_identity

_TERMINAL_TASK = ("succeeded", "failed", "cancelled")
_LEASE_SECONDS = 120


class _StillReferenced(Exception):
    pass


class _HistoryReferenced(Exception):
    pass


class _ExpectedStatusMismatch(Exception):
    pass


def _has_table(conn, name):
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)
    ).fetchone() is not None


def _placeholders(values):
    return ",".join("?" for _ in values)


def _dict_rows(conn, sql, args=()):
    cursor = conn.execute(sql, args)
    columns = [d[0] for d in cursor.description]
    return [dict(zip(columns, row)) for row in cursor.fetchall()]


def _parse_go_json(raw):
    # 数字一律按 float 解析，整数与浮点写回后形态一致；溢出即报错，删除路径视为文档不可解析。
    def _float(text):
        value = float(text)
        if math.isinf(value):
            raise ValueError("number out of range")
        return value

    return json.loads(raw, parse_float=_float, parse_int=_float)


def _collect_refs(raw):
    raw = (raw or "").strip()
    if raw == "":
        return set()
    value = _parse_go_json(raw)
    out = set()
    if isinstance(value, str):
        rid = resource_id(value)
        if rid:
            out.add(rid)
    else:
        _walk_references(value, "", out)
    return out


def _occupied_message(usages):
    seen = set()
    labels = []
    for usage in usages:
        key = (usage["kind"], usage["id"])
        if key in seen:
            continue
        seen.add(key)
        title = (usage["title"] or "").strip() or usage["id"]
        if len(title) > 32:
            title = title[:32] + "..."
        labels.append(f'{usage["kind"]}「{title}」')
    if not labels:
        return ""
    labels.sort()
    visible = labels
    if len(visible) > 3:
        visible = labels[:3] + [f"等 {len(labels)} 处"]
    return "素材仍被" + "、".join(visible) + "引用，请先在对应画布、任务或业务记录中解除引用后再删除"


def _storage_identity(res):
    provider = (res.get("provider") or "").strip().lower() or "local"
    return "\x00".join([provider, res.get("endpoint") or "", res.get("bucket") or "",
                        res.get("object_key") or ""])


def _deletion_jobs(user_id, physical):
    now = _db_now()
    jobs = []
    for key in sorted(physical):
        res = physical[key]
        jobs.append({
            "id": _new_id(), "user_id": user_id, "resource_id": res["id"],
            "provider": res.get("provider") or "", "endpoint": res.get("endpoint") or "",
            "bucket": res.get("bucket") or "",
            "storage_setting_id": res.get("storage_setting_id") or "",
            "object_key": res.get("object_key") or "", "status": "pending",
            "attempts": 0, "last_error": "", "next_attempt_at": now,
            "lease_owner": "", "lease_expires_at": None,
            "created_at": now, "updated_at": now,
        })
    return jobs


def _normalize_expected(value):
    value = (value or "").strip()
    if value == "":
        return ""
    if value != "archived":
        raise AppError(400, "删除条件无效")
    return value


def _business_references(conn, user_id, asset_id):
    usages = []
    queries = (
        "SELECT DISTINCT p.id, p.name AS title FROM project_asset_links l "
        "JOIN projects p ON p.id = l.project_id WHERE p.user_id = ? AND l.asset_id = ?",
        "SELECT DISTINCT p.id, p.name AS title FROM shot_asset_references r "
        "JOIN asset_versions v ON v.id = r.asset_version_id "
        "JOIN shots s ON s.id = r.shot_id JOIN projects p ON p.id = s.project_id "
        "WHERE p.user_id = ? AND v.asset_id = ?",
        "SELECT DISTINCT p.id, p.name AS title FROM project_asset_candidates c "
        "JOIN projects p ON p.id = c.project_id "
        "WHERE p.user_id = ? AND c.resolved_asset_id = ?",
    )
    for sql in queries:
        for row in conn.execute(sql, (user_id, asset_id)).fetchall():
            usages.append({"kind": "项目", "id": row[0], "title": row[1]})
    return usages


def _asset_resource_records(conn, asset_id):
    versions = _dict_rows(
        conn, "SELECT * FROM asset_versions WHERE asset_id = ?", (asset_id,))
    if not versions:
        return versions, []
    version_ids = [v["id"] for v in versions]
    representations = _dict_rows(
        conn,
        f"SELECT * FROM asset_representations WHERE asset_version_id IN ({_placeholders(version_ids)})",
        version_ids)
    return versions, representations


def _storage_ref_count(conn, res, excluded):
    sql = "SELECT COUNT(*) FROM resources WHERE endpoint = ? AND bucket = ? AND object_key = ?"
    args = [res.get("endpoint") or "", res.get("bucket") or "", res.get("object_key") or ""]
    provider = (res.get("provider") or "").strip()
    if provider == "" or provider.lower() == "local":
        sql += " AND provider IN ('', 'local')"
    else:
        sql += " AND provider = ?"
        args.append(res["provider"])
    if excluded:
        sql += f" AND id NOT IN ({_placeholders(excluded)})"
        args.extend(excluded)
    return conn.execute(sql, args).fetchone()[0]


def _reference_snapshot(conn, user_id, excluding_asset_id, resource_ids):
    direct, documents = [], []
    if not resource_ids:
        return direct, documents
    marks = _placeholders(resource_ids)

    def add_direct(kind, ident, title, rid):
        direct.append({"kind": kind, "id": ident, "title": title, "resource_id": rid})

    def add_doc(kind, ident, title, primary, secondary="", task_status=""):
        documents.append({"kind": kind, "id": ident, "title": title,
                          "primary": primary or "", "secondary": secondary or "",
                          "task_status": task_status or ""})

    for row in conn.execute(
        "SELECT DISTINCT '画布历史版本' AS kind, s.canvas_id, s.title, r.resource_id "
        "FROM canvas_snapshot_resources r JOIN canvas_snapshots s ON s.id = r.snapshot_id "
        f"WHERE r.resource_id IN ({marks})", resource_ids
    ).fetchall():
        add_direct(row[0], row[1], row[2], row[3])

    wanted = set(resource_ids)
    for op_id, result_json in conn.execute(
        "SELECT op_id, result_json FROM agent_op_records "
        "WHERE user_id = ? AND op = 'canvas.project.export' AND status = 'succeeded'",
        (user_id,)
    ).fetchall():
        try:
            receipt = json.loads(result_json)
        except (json.JSONDecodeError, TypeError):
            continue
        if not isinstance(receipt, dict):
            continue
        rid = (receipt.get("resourceId") or "").strip()
        if rid in wanted and receipt.get("storageKey") == "resource:" + rid:
            add_direct("工程导出", op_id, "OpenDesign 工程", rid)

    if _has_table(conn, "canvas_workflow_resources"):
        for owner_id, rid in conn.execute(
            f"SELECT owner_id, resource_id FROM canvas_workflow_resources "
            f"WHERE user_id = ? AND resource_id IN ({marks})",
            [user_id, *resource_ids]
        ).fetchall():
            add_direct("可复用工作流", owner_id, "工作流模板或运行结果", rid)

    for ident, title, payload in conn.execute(
        "SELECT id, title, payload_json FROM assets WHERE user_id = ? AND id <> ?",
        (user_id, excluding_asset_id)
    ).fetchall():
        add_doc("素材", ident, title, payload)
    for ident, title, payload in conn.execute(
        "SELECT id, title, payload_json FROM canvas_projects WHERE user_id = ?", (user_id,)
    ).fetchall():
        add_doc("画布", ident, title, payload)

    task_statuses = {}
    for ident, prompt, status, input_json, result_json in conn.execute(
        "SELECT id, prompt, status, input_json, result_json FROM tasks WHERE user_id = ?",
        (user_id,)
    ).fetchall():
        task_statuses[ident] = status
        add_doc("任务", ident, prompt, input_json, result_json, status)
    for ident, state_json, approved in conn.execute(
        "SELECT id, state_json, approved_operations_json FROM creation_runs WHERE user_id = ?",
        (user_id,)
    ).fetchall():
        add_doc("创作会话", ident, "智能创作", state_json, approved)
    for ident, item_key, request_json in conn.execute(
        "SELECT id, item_key, request_json FROM creation_submissions "
        "WHERE user_id = ? AND revoked_at IS NULL", (user_id,)
    ).fetchall():
        add_doc("创作执行项", ident, item_key, request_json)
    for ident, task_id, message, payload in conn.execute(
        "SELECT id, task_id, message, payload FROM task_logs WHERE user_id = ?", (user_id,)
    ).fetchall():
        add_doc("任务日志", ident, message, payload,
                task_status=task_statuses.get(task_id, ""))
    for ident, task_id, kind, url, payload in conn.execute(
        "SELECT id, task_id, kind, url, payload FROM results WHERE user_id = ?", (user_id,)
    ).fetchall():
        add_doc("任务结果", ident, kind, url, payload,
                task_status=task_statuses.get(task_id, ""))

    for ident, name, style_json, cover_id in conn.execute(
        "SELECT id, name, style_profile_json, cover_resource_id FROM projects WHERE user_id = ?",
        (user_id,)
    ).fetchall():
        add_doc("项目", ident, name, style_json)
        if cover_id and cover_id in wanted:
            add_direct("项目主图", ident, name, cover_id)
    for ident, name, cover_url, profile_json in conn.execute(
        "SELECT id, name, cover_url, profile_json FROM style_profiles WHERE user_id = ?",
        (user_id,)
    ).fetchall():
        add_doc("风格", ident, name, cover_url, profile_json)

    for ident, title, definition in conn.execute(
        "SELECT v.id, a.title, v.definition_json FROM asset_versions v "
        "JOIN assets a ON a.id = v.asset_id WHERE a.user_id = ? AND a.id <> ?",
        (user_id, excluding_asset_id)
    ).fetchall():
        add_doc("素材", ident, title, definition)
    for ident, title, details in conn.execute(
        "SELECT c.id, p.name, c.details_json FROM project_asset_candidates c "
        "JOIN projects p ON p.id = c.project_id WHERE p.user_id = ?", (user_id,)
    ).fetchall():
        add_doc("项目", ident, title, details)
    for ident, name, input_json, output_json in conn.execute(
        "SELECT s.id, s.name, s.input_json, s.output_json FROM workflow_step_instances s "
        "JOIN workflow_instances w ON w.id = s.workflow_instance_id "
        "JOIN projects p ON p.id = w.project_id WHERE p.user_id = ?", (user_id,)
    ).fetchall():
        add_doc("工作流", ident, name, input_json, output_json)
    for ident, title, metadata in conn.execute(
        "SELECT sa.id, sh.title, sa.metadata_json FROM shot_artifacts sa "
        "JOIN shots sh ON sh.id = sa.shot_id JOIN projects p ON p.id = sh.project_id "
        "WHERE p.user_id = ?", (user_id,)
    ).fetchall():
        add_doc("镜头产物", ident, title, metadata)

    for ident, title, rid in conn.execute(
        "SELECT r.id, a.title, r.resource_id FROM asset_representations r "
        "JOIN asset_versions v ON v.id = r.asset_version_id "
        "JOIN assets a ON a.id = v.asset_id "
        f"WHERE a.user_id = ? AND a.id <> ? AND r.resource_id IN ({marks})",
        [user_id, excluding_asset_id, *resource_ids]
    ).fetchall():
        add_direct("素材", ident, title, rid)
    for ident, name, rid in conn.execute(
        f"SELECT id, name, sample_resource_id FROM voice_profiles "
        f"WHERE user_id = ? AND sample_resource_id IN ({marks})",
        [user_id, *resource_ids]
    ).fetchall():
        add_direct("声音", ident, name, rid)
    for ident, title, rid in conn.execute(
        "SELECT sa.id, sh.title, sa.resource_id FROM shot_artifacts sa "
        "JOIN shots sh ON sh.id = sa.shot_id JOIN projects p ON p.id = sh.project_id "
        f"WHERE p.user_id = ? AND sa.resource_id IN ({marks})",
        [user_id, *resource_ids]
    ).fetchall():
        add_direct("镜头产物", ident, title, rid)

    if _has_table(conn, "canvas_drawings"):
        for canvas_id, drawing_id, preview, render in conn.execute(
            "SELECT canvas_id, drawing_id, preview_resource_id, render_resource_id "
            "FROM canvas_drawings WHERE deleted_at IS NULL AND user_id = ? "
            f"AND (preview_resource_id IN ({marks}) OR render_resource_id IN ({marks}))",
            [user_id, *resource_ids, *resource_ids]
        ).fetchall():
            title = f"{canvas_id}/{drawing_id}"
            if preview:
                add_direct("画板预览", drawing_id, title, preview)
            if render:
                add_direct("画板成品", drawing_id, title, render)
    if _has_table(conn, "canvas_library_folders"):
        for ident, name, cover in conn.execute(
            "SELECT id, name, cover_resource_id FROM canvas_library_folders "
            f"WHERE deleted_at IS NULL AND user_id = ? AND cover_resource_id IN ({marks})",
            [user_id, *resource_ids]
        ).fetchall():
            add_direct("画布文件夹封面", ident, name, cover)
    return direct, documents


def _guard_task_refs(conn, user_id, resource_ids, skip_completed):
    if not resource_ids:
        return
    owned = set(resource_ids)
    statuses = {}
    for ident, _prompt, status, input_json, result_json in conn.execute(
        "SELECT id, prompt, status, input_json, result_json FROM tasks WHERE user_id = ?",
        (user_id,)
    ).fetchall():
        statuses[ident] = status
        secondary = result_json
        if skip_completed and status in _TERMINAL_TASK:
            secondary = ""
        if (document_referenced_ids(input_json, owned)
                or document_referenced_ids(secondary, owned)):
            raise _StillReferenced()
    for _ident, task_id, payload in conn.execute(
        "SELECT id, task_id, payload FROM task_logs WHERE user_id = ?", (user_id,)
    ).fetchall():
        if skip_completed and statuses.get(task_id, "") in _TERMINAL_TASK:
            continue
        if document_referenced_ids(payload, owned):
            raise _StillReferenced()
    for _ident, task_id, url, payload in conn.execute(
        "SELECT id, task_id, url, payload FROM results WHERE user_id = ?", (user_id,)
    ).fetchall():
        if skip_completed and statuses.get(task_id, "") in _TERMINAL_TASK:
            continue
        if document_referenced_ids(url, owned) or document_referenced_ids(payload, owned):
            raise _StillReferenced()


def _guard_asset_deletion_refs(conn, user_id, asset_id, resource_ids):
    if conn.execute("SELECT COUNT(*) FROM project_asset_links WHERE asset_id = ?",
                    (asset_id,)).fetchone()[0] > 0:
        raise _StillReferenced()
    if conn.execute("SELECT COUNT(*) FROM project_asset_candidates WHERE resolved_asset_id = ?",
                    (asset_id,)).fetchone()[0] > 0:
        raise _StillReferenced()
    if conn.execute(
        "SELECT COUNT(*) FROM shot_asset_references r "
        "JOIN asset_versions v ON v.id = r.asset_version_id WHERE v.asset_id = ?",
        (asset_id,)
    ).fetchone()[0] > 0:
        raise _StillReferenced()
    if not resource_ids:
        return
    documents = [row[0] or "" for row in conn.execute(
        "SELECT payload_json FROM assets WHERE user_id = ? AND id <> ?",
        (user_id, asset_id)).fetchall()]
    documents += [row[0] or "" for row in conn.execute(
        "SELECT payload_json FROM canvas_projects WHERE user_id = ?", (user_id,)).fetchall()]
    for rid in resource_ids:
        storage_key = f'resource:{rid}"'
        file_url = f"/api/resources/{rid}/"
        for document in documents:
            if storage_key in document or file_url in document:
                raise _StillReferenced()
    marks = _placeholders(resource_ids)
    if conn.execute(
        "SELECT COUNT(*) FROM asset_representations r "
        "JOIN asset_versions v ON v.id = r.asset_version_id "
        f"WHERE v.asset_id <> ? AND r.resource_id IN ({marks})",
        [asset_id, *resource_ids]
    ).fetchone()[0] > 0:
        raise _StillReferenced()
    if conn.execute(
        f"SELECT COUNT(*) FROM voice_profiles WHERE sample_resource_id IN ({marks})",
        resource_ids
    ).fetchone()[0] > 0:
        raise _StillReferenced()
    if conn.execute(
        f"SELECT COUNT(*) FROM shot_artifacts WHERE resource_id IN ({marks})", resource_ids
    ).fetchone()[0] > 0:
        raise _StillReferenced()
    if _has_table(conn, "canvas_drawings") and conn.execute(
        "SELECT COUNT(*) FROM canvas_drawings WHERE deleted_at IS NULL AND user_id = ? "
        f"AND (preview_resource_id IN ({marks}) OR render_resource_id IN ({marks}))",
        [user_id, *resource_ids, *resource_ids]
    ).fetchone()[0] > 0:
        raise _StillReferenced()
    if _has_table(conn, "canvas_library_folders") and conn.execute(
        "SELECT COUNT(*) FROM canvas_library_folders WHERE deleted_at IS NULL AND user_id = ? "
        f"AND cover_resource_id IN ({marks})", [user_id, *resource_ids]
    ).fetchone()[0] > 0:
        raise _StillReferenced()
    if _has_table(conn, "canvas_workflow_resources") and conn.execute(
        f"SELECT COUNT(*) FROM canvas_workflow_resources WHERE user_id = ? "
        f"AND resource_id IN ({marks})", [user_id, *resource_ids]
    ).fetchone()[0] > 0:
        raise _StillReferenced()
    _guard_task_refs(conn, user_id, resource_ids, True)


def _require_no_canvas_history(conn, resource_ids):
    if not resource_ids:
        return
    marks = _placeholders(resource_ids)
    count = conn.execute(
        "SELECT COUNT(*) FROM canvas_snapshot_resources r "
        "JOIN canvas_snapshots s ON s.id = r.snapshot_id "
        f"WHERE r.resource_id IN ({marks})", resource_ids).fetchone()[0]
    if count > 0:
        raise _HistoryReferenced()


def _lookup_reservation(conn, user_id, identity):
    identity = (identity or "").strip()
    if not (user_id or "").strip() or identity == "":
        return None
    return conn.execute(
        "SELECT id, user_id, identity, day, size FROM user_upload_reservations "
        "WHERE user_id = ? AND identity = ? ORDER BY id LIMIT 1",
        (user_id, identity)).fetchone()


def _unattributed(held):
    return held[3] == UNATTRIBUTED_DAY or (held[4] or 0) <= 0


def _clear_reservation(conn, user_id, identity):
    identity = (identity or "").strip()
    if not (user_id or "").strip() or identity == "":
        return
    conn.execute("DELETE FROM user_upload_reservations WHERE user_id = ? AND identity = ?",
                 (user_id, identity))


def _release_daily_tx(conn, user_id, identity):
    held = _lookup_reservation(conn, user_id, identity)
    if held is None or _unattributed(held):
        return
    day, size = held[3], held[4]
    if day == UNATTRIBUTED_DAY:
        return
    conn.execute(
        "UPDATE user_daily_upload_usages SET bytes = CASE WHEN bytes >= ? THEN bytes - ? ELSE 0 END, "
        "updated_at = ? WHERE id = ?", (size, size, _db_now(), user_id + ":" + day))
    _clear_reservation(conn, user_id, identity)


def _settle_deleted(conn, resources):
    for res in resources:
        identity = _quota_identity(res.get("upload_key"), res["id"])
        if identity == "":
            continue
        held = _lookup_reservation(conn, res["user_id"], identity)
        if held is not None and _unattributed(held):
            _clear_reservation(conn, res["user_id"], identity)
            continue
        if res["status"] in ("pending", "failed"):
            _release_daily_tx(conn, res["user_id"], identity)
        else:
            _clear_reservation(conn, res["user_id"], identity)


def _delete_asset_and_resources(conn, user_id, asset_id, resource_ids, jobs, expected):
    with _tx(conn):
        row = conn.execute(
            "SELECT id, status FROM assets WHERE id = ? AND user_id = ? ORDER BY id LIMIT 1",
            (asset_id, user_id)).fetchone()
        if row is None:
            raise RuntimeError("record not found")
        if expected != "" and row[1] != expected:
            raise _ExpectedStatusMismatch()
        _guard_asset_deletion_refs(conn, user_id, asset_id, resource_ids)
        _require_no_canvas_history(conn, resource_ids)
        version_ids = [r[0] for r in conn.execute(
            "SELECT id FROM asset_versions WHERE asset_id = ?", (asset_id,)).fetchall()]
        if version_ids:
            marks = _placeholders(version_ids)
            for table in ("shot_asset_references", "character_voice_bindings",
                          "asset_representations"):
                conn.execute(
                    f"DELETE FROM {table} WHERE asset_version_id IN ({marks})", version_ids)
        conn.execute("DELETE FROM project_asset_links WHERE asset_id = ?", (asset_id,))
        conn.execute("DELETE FROM project_asset_candidates WHERE resolved_asset_id = ?",
                     (asset_id,))
        conn.execute("DELETE FROM asset_versions WHERE asset_id = ?", (asset_id,))
        if expected != "":
            cursor = conn.execute(
                "DELETE FROM assets WHERE id = ? AND user_id = ? AND status = ?",
                (asset_id, user_id, expected))
            if cursor.rowcount == 0:
                raise _ExpectedStatusMismatch()
        else:
            conn.execute("DELETE FROM assets WHERE id = ? AND user_id = ?",
                         (asset_id, user_id))
        for job in jobs:
            conn.execute(
                "INSERT INTO resource_deletion_jobs (id, user_id, resource_id, provider, "
                "endpoint, bucket, storage_setting_id, object_key, status, attempts, "
                "last_error, next_attempt_at, lease_owner, lease_expires_at, created_at, "
                "updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                tuple(job[col] for col in (
                    "id", "user_id", "resource_id", "provider", "endpoint", "bucket",
                    "storage_setting_id", "object_key", "status", "attempts", "last_error",
                    "next_attempt_at", "lease_owner", "lease_expires_at", "created_at",
                    "updated_at")))
        if not resource_ids:
            return
        marks = _placeholders(resource_ids)
        conn.execute(
            f"DELETE FROM ark_private_asset_bindings WHERE resource_id IN ({marks})",
            resource_ids)
        resources = _dict_rows(
            conn,
            f"SELECT * FROM resources WHERE user_id = ? AND id IN ({marks})",
            [user_id, *resource_ids])
        _settle_deleted(conn, resources)
        conn.execute(f"DELETE FROM resources WHERE user_id = ? AND id IN ({marks})",
                     [user_id, *resource_ids])


def delete_user_asset(conn, data_dir, user_id, asset_id, expected_status=""):
    expected = _normalize_expected(expected_status)
    with _STORAGE_LOCK:
        asset = _asset_for_user(conn, user_id, asset_id)
        if asset is None:
            raise RuntimeError("record not found")
        if expected != "" and asset[5] != expected:
            raise AppError(409, "素材已不在回收站，未删除")
        usages = _business_references(conn, user_id, asset_id)
        versions, representations = _asset_resource_records(conn, asset_id)

        resource_ids = set()
        try:
            resource_ids |= _collect_refs(asset[8])
        except (json.JSONDecodeError, ValueError):
            raise AppError(400, "素材数据无法解析，已停止删除以避免误删文件")
        for version in versions:
            try:
                resource_ids |= _collect_refs(version.get("definition_json"))
            except (json.JSONDecodeError, ValueError):
                raise AppError(400, "素材版本数据无法解析，已停止删除以避免误删文件")
        for representation in representations:
            rid = valid_id(representation.get("resource_id"))
            if rid:
                resource_ids.add(rid)
            try:
                resource_ids |= _collect_refs(representation.get("metadata_json"))
            except (json.JSONDecodeError, ValueError):
                raise AppError(400, "素材表现数据无法解析，已停止删除以避免误删文件")

        candidate_ids = sorted(resource_ids)
        resources = []
        if candidate_ids:
            resources = _dict_rows(
                conn,
                f"SELECT * FROM resources WHERE user_id = ? AND id IN ({_placeholders(candidate_ids)})",
                [user_id, *candidate_ids])
        owned_ids = [res["id"] for res in resources]
        owned_set = set(owned_ids)

        if owned_ids:
            direct, documents = _reference_snapshot(conn, user_id, asset_id, owned_ids)
            retained = set()
            for reference in direct:
                if reference["resource_id"] in owned_set:
                    retained.add(reference["resource_id"])
            for document in documents:
                secondary = document["secondary"]
                if document["task_status"] in _TERMINAL_TASK:
                    if document["kind"] in ("任务日志", "任务结果"):
                        continue
                    if document["kind"] == "任务":
                        secondary = ""
                retained |= document_referenced_ids(document["primary"], owned_set)
                retained |= document_referenced_ids(secondary, owned_set)
            if retained:
                owned_ids = [rid for rid in owned_ids if rid not in retained]

        message = _occupied_message(usages)
        if message:
            raise AppError(400, message)

        physical = {}
        for res in resources:
            if _storage_ref_count(conn, res, owned_ids) > 0:
                continue
            physical[_storage_identity(res)] = res
        jobs = _deletion_jobs(user_id, physical)
        try:
            _delete_asset_and_resources(conn, user_id, asset_id, owned_ids, jobs, expected)
        except (_HistoryReferenced, _StillReferenced):
            # 快照之后出现新引用：保留全部资源，仅在新事务中删素材记录。
            _delete_asset_and_resources(conn, user_id, asset_id, [], [], expected)
        except _ExpectedStatusMismatch:
            raise AppError(409, "素材已不在回收站，未删除")
        except AppError:
            raise
        except Exception as err:
            raise RuntimeError(f"素材记录删除失败，请重试：{err}")
    if jobs:
        drain_deletion_jobs(conn, data_dir, len(jobs))


# ---- 删除 outbox（即时 drain 部分） ----

def _claim_next_job(conn, owner):
    now_dt = datetime.now().astimezone()
    now = _db_now()
    off = now_dt.strftime("%z")
    expires_dt = now_dt + timedelta(seconds=_LEASE_SECONDS)
    expires = f"{expires_dt:%Y-%m-%d %H:%M:%S.%f}{off[:3]}:{off[3:]}"
    available = ("(status = 'pending' OR (status = 'processing' AND "
                 "(lease_expires_at IS NULL OR lease_expires_at <= ?))) AND next_attempt_at <= ?")
    with _tx(conn):
        cursor = conn.execute(
            f"SELECT * FROM resource_deletion_jobs WHERE {available} "
            "ORDER BY next_attempt_at ASC, created_at ASC LIMIT 1", (now, now))
        row = cursor.fetchone()
        if row is None:
            return None
        job = dict(zip([d[0] for d in cursor.description], row))
        cursor = conn.execute(
            "UPDATE resource_deletion_jobs SET status = 'processing', attempts = attempts + 1, "
            f"lease_owner = ?, lease_expires_at = ?, updated_at = ? WHERE id = ? AND {available}",
            (owner, expires, now, job["id"], now, now))
        if cursor.rowcount == 0:
            return None
        return _dict_rows(conn, "SELECT * FROM resource_deletion_jobs WHERE id = ?",
                          (job["id"],))[0]


def _canvas_history_references_object(conn, res):
    aliases = [r[0] for r in conn.execute(
        "SELECT id FROM resources WHERE endpoint = ? AND bucket = ? AND object_key = ?",
        (res.get("endpoint") or "", res.get("bucket") or "", res.get("object_key") or "")
    ).fetchall()]
    sql = "SELECT COUNT(*) FROM canvas_snapshot_resources WHERE resource_id = ?"
    args = [res["id"]]
    if aliases:
        sql += f" OR resource_id IN ({_placeholders(aliases)})"
        args.extend(aliases)
    return conn.execute(sql, args).fetchone()[0] > 0


def _delete_outbox_object(conn, data_dir, job):
    if not (job["user_id"] or "").strip() or not (job["object_key"] or "").strip():
        raise RuntimeError("资源记录为空")
    res = {"id": job["resource_id"], "user_id": job["user_id"],
           "provider": job["provider"], "endpoint": job["endpoint"],
           "bucket": job["bucket"], "object_key": job["object_key"]}
    if not res["user_id"].strip():
        raise RuntimeError("资源不存在")
    if not res["object_key"].strip():
        raise RuntimeError(f"资源 {res['id']} 的存储路径为空")
    if _canvas_history_references_object(conn, res):
        raise RuntimeError("资源仍被画布历史版本引用")
    provider = (res["provider"] or "").strip().lower()
    if provider not in ("", "local"):
        return
    try:
        path = _blob_path(data_dir, res["object_key"])
    except AppError as err:
        raise RuntimeError(f"删除本地资源文件失败：{err.message}")
    if path.is_dir():
        raise RuntimeError("删除本地资源文件失败：local resource path points to a directory")
    path.unlink(missing_ok=True)


def drain_deletion_jobs(conn, data_dir, limit=32):
    owner = _new_id()
    for _ in range(limit):
        job = _claim_next_job(conn, owner)
        if job is None:
            return
        try:
            _delete_outbox_object(conn, data_dir, job)
        except Exception as err:
            delay = 15 * (2 ** min(max(job["attempts"] - 1, 0), 8))
            now_dt = datetime.now().astimezone() + timedelta(seconds=delay)
            off = now_dt.strftime("%z")
            next_at = f"{now_dt:%Y-%m-%d %H:%M:%S.%f}{off[:3]}:{off[3:]}"
            conn.execute(
                "UPDATE resource_deletion_jobs SET status = 'pending', last_error = ?, "
                "next_attempt_at = ?, lease_owner = '', lease_expires_at = NULL, updated_at = ? "
                "WHERE id = ? AND lease_owner = ?",
                (str(err), next_at, _db_now(), job["id"], owner))
            conn.commit()
            continue
        conn.execute("DELETE FROM resource_deletion_jobs WHERE id = ? AND lease_owner = ?",
                     (job["id"], owner))
        conn.commit()