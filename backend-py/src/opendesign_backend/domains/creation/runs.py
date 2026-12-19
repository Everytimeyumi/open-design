"""创作会话运行态。

读路径：List（updated_at DESC limit 100）/Get（run + submissions created_at ASC）/CanvasSnapshot。
RunView = CreationRun 投影 + state；SubmissionView = CreationSubmission 投影 + execution。
Hash = sha256(canonical_json)；输出参与落库与幂等比对，序列化规则勿改。
"""
import hashlib
import json
import sqlite3
from datetime import datetime, timedelta

from ...kernel.json_wire import compact_json, canonical_json
from ...kernel.errors import AppError
from ...kernel.timestamps import format_ts, parse_ts
from .. import library
from ..operations import Struct, encode_struct
from ...runtime.dbutil import _db_now, _new_id, _tx
from ..uploads import INTERNAL_MSG

MSG_NOT_FOUND = "创作记录不存在或无权访问"
MSG_DOC_INVALID = "画布文档格式无效"
MSG_MISSING_CLIENT_KEY = "缺少稳定会话键"
MSG_CLIENT_KEY_CONFLICT = "同一会话键的内容不同"
MSG_STATE_CHANGED = "创作状态已变化，请重新读取后继续"
MSG_LEASE_EXPIRED = "执行控制权已过期，请在当前页面重新接管"
MSG_LEASE_HELD = "当前执行权仍由其他会话持有，过期或释放后才能接管"
MSG_EPOCH_CHANGED = "执行代次已变化"
MSG_UNKNOWN_ACTION = "未知创作操作"
MSG_JSON_LIMIT = "创作内容超过限制或格式无效"
MSG_SECRETS = "创作记录不能包含密钥、内嵌媒体或临时签名链接"
MSG_STATUS_INVALID = "创作状态无效"
MSG_CANCELLED_CONTINUE = "已取消会话不能继续执行"
LEASE_TTL_SECONDS = 45
MAX_JSON_BYTES = 1 << 20
_SECRET_KEYS = {"apikey", "secretkey", "authorization", "cookie", "headers", "baseurl",
                "token", "accesstoken", "refresh_token"}
_VALID_STATUSES = {"idle", "running", "waiting_answer", "waiting_proposal", "waiting_canvas",
                   "waiting_execution", "waiting_task", "paused", "completed", "cancelled"}
_NODE_TYPES = {"text", "markdown", "image", "video", "upscale", "audio", "frame", "batch-table", "script"}


def _loads_map(raw):
    # 数字统一按 float 解析：整数与浮点混写时哈希才稳定，勿改。
    return json.loads(raw, parse_int=float)


def _hash(value):
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def _rows(conn, sql, params):
    cur = conn.execute(sql, params)
    columns = [d[0] for d in cur.description]
    return [dict(zip(columns, row)) for row in cur.fetchall()]


def _run_row(conn, user_id, run_id):
    rows = _rows(conn, "SELECT * FROM creation_runs WHERE id = ? AND user_id = ? LIMIT 1",
                 (run_id, user_id))
    return rows[0] if rows else None


def _ts(raw):
    return format_ts(parse_ts(raw))


def _parse_state(raw):
    # RunView：state 默认 {}；解析失败保留 {}，"null" → None，对象 → 对象。
    if not raw:
        return {}
    try:
        parsed = _loads_map(raw)
    except ValueError:
        return {}
    if isinstance(parsed, dict):
        return parsed
    if parsed is None:
        return None
    return {}


def _run_view(row):
    out = {"id": row["id"], "userId": row["user_id"]}
    if row["canvas_id"]:
        out["canvasId"] = row["canvas_id"]
    out["revision"] = row["revision"]
    out["executionEpoch"] = row["execution_epoch"]
    out["executionOwner"] = row["execution_owner"] or ""
    if row["lease_expires_at"] is not None:
        out["leaseExpiresAt"] = _ts(row["lease_expires_at"])
    out["status"] = row["status"] or ""
    if row["approved_proposal_version"]:
        out["approvedProposalVersion"] = row["approved_proposal_version"]
    if row["approved_proposal_hash"]:
        out["approvedProposalHash"] = row["approved_proposal_hash"]
    out["createdAt"] = _ts(row["created_at"])
    out["updatedAt"] = _ts(row["updated_at"])
    out["state"] = _parse_state(row["state_json"] or "")
    return out


def _parse_execution(raw):
    # SubmissionView：Execution 零值 {model:"",configHash:""}，options 空时省略键。
    out = {"model": "", "configHash": ""}
    if raw:
        try:
            parsed = _loads_map(raw)
        except ValueError:
            parsed = None
        if isinstance(parsed, dict):
            if isinstance(parsed.get("model"), str):
                out["model"] = parsed["model"]
            if isinstance(parsed.get("configHash"), str):
                out["configHash"] = parsed["configHash"]
            options = parsed.get("options")
            if isinstance(options, dict) and options:
                out["options"] = options
    return out


def _submission_view(row):
    out = {"id": row["id"], "runId": row["run_id"], "itemKey": row["item_key"],
           "requestHash": row["request_hash"] or ""}
    if row["approved_at"] is not None:
        out["approvedAt"] = _ts(row["approved_at"])
    if row["revoked_at"] is not None:
        out["revokedAt"] = _ts(row["revoked_at"])
    if row["task_id"] is not None:
        out["taskId"] = row["task_id"]
    out["execution"] = _parse_execution(row["execution_json"] or "")
    return out


def _parse_document(raw):
    # 画布文档：空/坏 JSON → 内部错误（500）；"null"/非对象 → 文档视为空。
    if not raw:
        raise AppError(500, INTERNAL_MSG, reason="internal")
    try:
        doc = _loads_map(raw)
    except ValueError:
        raise AppError(500, INTERNAL_MSG, reason="internal")
    if doc is None:
        raise AppError(400, MSG_DOC_INVALID, reason="invalid_argument")
    if not isinstance(doc, dict):
        raise AppError(500, INTERNAL_MSG, reason="internal")
    return doc


def list_runs(conn, user_id):
    rows = _rows(conn, "SELECT * FROM creation_runs WHERE user_id = ? ORDER BY updated_at DESC LIMIT 100",
                 (user_id,))
    conn.commit()
    return {"runs": [_run_view(row) for row in rows]}


def get_run(conn, user_id, run_id):
    run = _run_row(conn, user_id, run_id)
    if run is None:
        raise AppError(404, MSG_NOT_FOUND, reason="not_found")
    items = _rows(conn, "SELECT * FROM creation_submissions WHERE user_id = ? AND run_id = ? ORDER BY created_at",
                  (user_id, run_id))
    conn.commit()
    return {"run": _run_view(run), "submissions": [_submission_view(row) for row in items]}


def canvas_snapshot(conn, user_id, run_id):
    run = _run_row(conn, user_id, run_id)
    if run is None:
        raise AppError(404, MSG_NOT_FOUND, reason="not_found")
    canvas = _rows(conn, "SELECT * FROM canvas_projects WHERE id = ? AND user_id = ? LIMIT 1",
                   (run["canvas_id"] or "", user_id))
    if not canvas:
        raise AppError(404, MSG_NOT_FOUND, reason="not_found")
    doc = _parse_document(canvas[0]["payload_json"] or "")
    conn.commit()
    return {"document": doc, "snapshotHash": _hash(doc)}

# ---- 运行态生命周期 ----

def _fmt(dt):
    off = dt.strftime("%z")
    return f"{dt:%Y-%m-%d %H:%M:%S.%f}{off[:3]}:{off[3:]}"


def _visit_secrets(value):
    if isinstance(value, dict):
        for key, child in value.items():
            if key.lower() in _SECRET_KEYS and child is not None and child != "":
                return False
            if not _visit_secrets(child):
                return False
    elif isinstance(value, list):
        for child in value:
            if not _visit_secrets(child):
                return False
    elif isinstance(value, str):
        if value.startswith("data:") or "X-Amz-Signature=" in value or "X-Tos-Signature=" in value:
            return False
    return True


def _validate_json(value):
    try:
        raw = canonical_json(value)
    except ValueError:
        raise AppError(400, MSG_JSON_LIMIT, reason="invalid_argument")
    if len(raw.encode("utf-8")) > MAX_JSON_BYTES:
        raise AppError(400, MSG_JSON_LIMIT, reason="invalid_argument")
    if not _visit_secrets(value):
        raise AppError(400, MSG_SECRETS, reason="invalid_argument")


def _creation_storage_usage(conn, user_id):
    row = conn.execute(
        "SELECT (SELECT COUNT(*) FROM creation_runs WHERE user_id = ?) AS count, "
        "(SELECT COALESCE(SUM(length(CAST(COALESCE(state_json,'') AS BLOB))"
        "+length(CAST(COALESCE(approved_operations_json,'') AS BLOB))"
        "+length(CAST(COALESCE(approved_canvas_json,'') AS BLOB))),0) FROM creation_runs WHERE user_id = ?) "
        "+ (SELECT COALESCE(SUM(length(CAST(COALESCE(request_json,'') AS BLOB))"
        "+length(CAST(COALESCE(execution_json,'') AS BLOB))"
        "+length(CAST(COALESCE(config_signature,'') AS BLOB))),0) FROM creation_submissions WHERE user_id = ?) AS bytes",
        (user_id, user_id, user_id)).fetchone()
    return row[0], row[1]


def _validate_run_quota(conn, user_id, creating, delta):
    # hostAdapter.ValidateRun：创作字节计入 canvas 配额类（与画布/素材共享 StructuredDataMB）。
    _count, bytes_ = _creation_storage_usage(conn, user_id)
    library._structured_batch_quota(conn, user_id, "canvas", 1 if creating else 0, bytes_ + delta)


def _lease_dt(run):
    raw = run["lease_expires_at"]
    return parse_ts(raw) if raw else None


def _validate_guard(run, guard, now_dt):
    owner = guard.get("owner") or ""
    epoch = guard.get("executionEpoch") or 0
    lease_dt = _lease_dt(run)
    if (owner == "" or run["execution_owner"] != owner or run["execution_epoch"] != epoch
            or lease_dt is None or not lease_dt > now_dt):
        raise AppError(409, MSG_LEASE_EXPIRED, reason="conflict")


def _lease_held_by_other(run, owner, now_dt):
    lease_dt = _lease_dt(run)
    if lease_dt is None or not lease_dt > now_dt:
        return False
    return run["execution_owner"] != "" and run["execution_owner"] != owner


def _claim_lease(run, owner, expected_epoch, now_dt):
    if owner == "" or len(owner.encode("utf-8")) > 120 or expected_epoch != run["execution_epoch"]:
        raise AppError(409, MSG_EPOCH_CHANGED, reason="conflict")
    if _lease_held_by_other(run, owner, now_dt):
        raise AppError(409, MSG_LEASE_HELD, reason="conflict")
    run["execution_epoch"] += 1
    run["execution_owner"] = owner
    run["lease_expires_at"] = _fmt(now_dt + timedelta(seconds=LEASE_TTL_SECONDS))


def _valid_run_status(status):
    return status in _VALID_STATUSES


_RUN_COLUMNS = ("id", "user_id", "client_key", "create_hash", "canvas_id", "revision", "execution_epoch",
                "execution_owner", "lease_expires_at", "status", "state_json", "approved_proposal_version",
                "approved_proposal_hash", "approved_operations_json", "approved_canvas_json", "approved_at",
                "created_at", "updated_at")


def _run_by_client_key(conn, user_id, client_key):
    rows = _rows(conn, "SELECT * FROM creation_runs WHERE user_id = ? AND client_key = ? LIMIT 1",
                 (user_id, client_key))
    return rows[0] if rows else None


def _insert_run(conn, run):
    columns = ",".join(_RUN_COLUMNS)
    marks = ",".join("?" for _ in _RUN_COLUMNS)
    conn.execute(f"INSERT INTO creation_runs ({columns}) VALUES ({marks})",
                 [run.get(col) for col in _RUN_COLUMNS])


def _save_run(conn, run):
    conn.execute(
        "UPDATE creation_runs SET client_key=?, create_hash=?, canvas_id=?, revision=?, execution_epoch=?, "
        "execution_owner=?, lease_expires_at=?, status=?, state_json=?, approved_proposal_version=?, "
        "approved_proposal_hash=?, approved_operations_json=?, approved_canvas_json=?, approved_at=?, updated_at=? "
        "WHERE id=? AND user_id=?",
        (run["client_key"], run["create_hash"], run["canvas_id"], run["revision"], run["execution_epoch"],
         run["execution_owner"], run["lease_expires_at"], run["status"], run["state_json"],
         run["approved_proposal_version"], run["approved_proposal_hash"], run["approved_operations_json"],
         run["approved_canvas_json"], run["approved_at"], run["updated_at"], run["id"], run["user_id"]))


def _create_creation_run(conn, run):
    # 竞态安全：client_key 唯一竞争 → 同哈希重放原行，异哈希 ErrCreationConflict。
    old = _run_by_client_key(conn, run["user_id"], run["client_key"])
    if old is not None:
        if old["create_hash"] != run["create_hash"]:
            raise AppError(409, MSG_STATE_CHANGED, reason="conflict")
        return old
    try:
        _insert_run(conn, run)
        conn.commit()
    except sqlite3.IntegrityError:
        old = _run_by_client_key(conn, run["user_id"], run["client_key"])
        if old is not None and old["create_hash"] == run["create_hash"]:
            return old
        raise
    return run


def create_run(conn, user_id, cmd):
    client_key = cmd.get("clientKey") or ""
    if not (user_id or "").strip() or not client_key.strip() or len(client_key.encode("utf-8")) > 120:
        raise AppError(400, MSG_MISSING_CLIENT_KEY, reason="invalid_argument")
    state = cmd.get("state")
    _validate_json(state)
    canvas_id = cmd.get("canvasId") or ""
    if canvas_id:
        canvas = _rows(conn, "SELECT id FROM canvas_projects WHERE id = ? AND user_id = ? LIMIT 1",
                       (canvas_id, user_id))
        if not canvas:
            raise AppError(404, MSG_NOT_FOUND, reason="not_found")
    state_json = canonical_json(state)
    create_hash = _hash([canvas_id, state])
    old = _run_by_client_key(conn, user_id, client_key)
    if old is not None:
        if old["create_hash"] != create_hash:
            raise AppError(409, MSG_CLIENT_KEY_CONFLICT, reason="conflict")
        return get_run(conn, user_id, old["id"])
    _validate_run_quota(conn, user_id, True, len(state_json.encode("utf-8")))
    now = _db_now()
    run = {"id": _new_id(), "user_id": user_id, "client_key": client_key, "create_hash": create_hash,
           "canvas_id": canvas_id, "revision": 1, "execution_epoch": 0, "execution_owner": "",
           "lease_expires_at": None, "status": "idle", "state_json": state_json,
           "approved_proposal_version": 0, "approved_proposal_hash": "", "approved_operations_json": "",
           "approved_canvas_json": "", "approved_at": None, "created_at": now, "updated_at": now}
    run = _create_creation_run(conn, run)
    return get_run(conn, user_id, run["id"])


def change_run(conn, user_id, run_id, action, cmd):
    now_dt = datetime.now().astimezone()
    now = _fmt(now_dt)
    with _tx(conn):
        cur = conn.execute("UPDATE creation_runs SET revision = revision WHERE id = ? AND user_id = ?",
                           (run_id, user_id))
        if cur.rowcount != 1:
            raise AppError(404, MSG_NOT_FOUND, reason="not_found")
        run = _run_row(conn, user_id, run_id)
        previous_bytes = (len(run["state_json"] or "") + len(run["approved_operations_json"] or "")
                          + len(run["approved_canvas_json"] or ""))
        if action == "claim":
            _claim_lease(run, cmd.get("owner") or "", cmd.get("expectedEpoch") or 0, now_dt)
        else:
            _validate_guard(run, cmd, now_dt)
            if action == "heartbeat":
                until_dt = now_dt + timedelta(seconds=LEASE_TTL_SECONDS)
                run["lease_expires_at"] = _fmt(until_dt)
                run["updated_at"] = now
                _save_run(conn, run)
                return {"leaseExpiresAt": format_ts(until_dt)}
            if action == "release":
                run["lease_expires_at"] = None
                run["updated_at"] = now
                _save_run(conn, run)
                return {"released": True}
            if action == "save":
                if (cmd.get("revision") or 0) != run["revision"]:
                    raise AppError(409, MSG_STATE_CHANGED, reason="conflict")
                _validate_json(cmd.get("state"))
                status = cmd.get("status") or ""
                if not _valid_run_status(status):
                    raise AppError(400, MSG_STATUS_INVALID, reason="invalid_argument")
                if run["status"] == "cancelled" and status != "cancelled":
                    raise AppError(409, MSG_CANCELLED_CONTINUE, reason="conflict")
                run["state_json"] = canonical_json(cmd.get("state"))
                run["status"] = status
            elif action == "proposal-approve":
                if _approve_proposal(conn, user_id, run, cmd, now_dt):
                    run["updated_at"] = now
                    _save_run(conn, run)
                    return _run_view(run)
            elif action == "proposal-invalidate":
                _invalidate_proposal(conn, run, cmd)
            else:
                raise AppError(400, MSG_UNKNOWN_ACTION, reason="invalid_argument")
        run["revision"] += 1
        if action in ("save", "proposal-approve"):
            delta = (len(run["state_json"] or "") + len(run["approved_operations_json"] or "")
                     + len(run["approved_canvas_json"] or "") - previous_bytes)
            _validate_run_quota(conn, user_id, False, delta)
        run["updated_at"] = now
        _save_run(conn, run)
        return _run_view(run)


def create_canvas(conn, user_id, run_id, cmd):
    # 建画布需已批准方案；已关联画布幂等回 {run,canvasId}，否则建空画布。
    now_dt = datetime.now().astimezone()
    now = _fmt(now_dt)
    with _tx(conn):
        cur = conn.execute("UPDATE creation_runs SET revision = revision WHERE id = ? AND user_id = ?",
                           (run_id, user_id))
        if cur.rowcount != 1:
            raise AppError(404, MSG_NOT_FOUND, reason="not_found")
        run = _run_row(conn, user_id, run_id)
        _validate_guard(run, cmd, now_dt)
        if run["status"] in ("paused", "cancelled"):
            raise AppError(409, "请先恢复创作任务", reason="conflict")
        if run["approved_at"] is None:
            raise AppError(409, "请先确认方案", reason="conflict")
        if run["canvas_id"]:
            canvas = _rows(conn, "SELECT id FROM canvas_projects WHERE id = ? AND user_id = ? LIMIT 1",
                           (run["canvas_id"], user_id))
            if not canvas:
                raise AppError(409, "已关联画布失效，请核对后继续", reason="conflict")
            run["updated_at"] = now
            _save_run(conn, run)
            return {"run": _run_view(run), "canvasId": run["canvas_id"]}
        cid = _new_id()
        now_ts = format_ts(now_dt)
        doc = {"id": cid, "title": "智能创作", "createdAt": now_ts, "updatedAt": now_ts,
               "nodes": [], "connections": [], "chatSessions": [], "activeChatId": None,
               "backgroundMode": "dots", "showImageInfo": True,
               "viewport": {"x": 0, "y": 0, "k": 1}, "directorScenes": []}
        raw = canonical_json(doc)
        library._structured_batch_quota(conn, user_id, "canvas", 1, len(raw.encode("utf-8")))
        conn.execute(
            "INSERT INTO canvas_projects (id,user_id,project_id,library_folder_id,title,payload_json,revision,created_at,updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?)", (cid, user_id, "", "", "智能创作", raw, 1, now, now))
        run["canvas_id"] = cid
        run["revision"] += 1
        run["status"] = "waiting_canvas"
        run["updated_at"] = now
        _save_run(conn, run)
        return {"run": _run_view(run), "canvasId": cid}

# ---- 方案批准/失效 ----

def _string_value(value):
    if value is None:
        return ""
    text = str(value).strip()
    return "" if text == "<nil>" else text


def _normalize_op(op):
    # 按字段声明顺序输出，空值省略（字典/列表为空省略；数值缺省省略但 0 保留）。
    pairs = [("type", op.get("type") or "")]
    for field in ("id", "nodeType", "title"):
        value = op.get(field) or ""
        if value:
            pairs.append((field, value))
    position = op.get("position")
    if isinstance(position, dict) and position:
        pairs.append(("position", position))
    for field in ("x", "y", "width", "height"):
        if op.get(field) is not None:
            pairs.append((field, float(op[field])))
    for field in ("metadata", "patch"):
        value = op.get(field)
        if isinstance(value, dict) and value:
            pairs.append((field, value))
    for field in ("fromNodeId", "toNodeId", "fromHandleId", "toHandleId"):
        value = op.get(field) or ""
        if value:
            pairs.append((field, value))
    ids = op.get("ids")
    if isinstance(ids, list) and ids:
        pairs.append(("ids", ids))
    return pairs


def _ops_structs(ops):
    return [Struct(_normalize_op(op)) for op in ops]


def _validate_ops(ops):
    if not isinstance(ops, list) or len(ops) == 0 or len(ops) > 100:
        raise AppError(400, "方案必须包含 1 到 100 项明确画布操作", reason="invalid_argument")
    raw = encode_struct(_ops_structs(ops))
    if len(raw.encode("utf-8")) > MAX_JSON_BYTES:
        raise AppError(400, MSG_JSON_LIMIT, reason="invalid_argument")
    if not _visit_secrets([dict(_normalize_op(op)) for op in ops]):
        raise AppError(400, MSG_SECRETS, reason="invalid_argument")
    ids = set()
    for op in ops:
        kind = op.get("type") or ""
        if kind == "add_node":
            oid = op.get("id") or ""
            if oid == "" or oid in ids:
                raise AppError(400, "新增节点必须使用不重复的稳定 ID", reason="invalid_argument")
            ids.add(oid)
            if (op.get("nodeType") or "").strip().lower() not in _NODE_TYPES:
                raise AppError(400, "该节点类型不在本期创作范围", reason="invalid_argument")
        elif kind == "update_node":
            if (op.get("id") or "") == "":
                raise AppError(400, "更新节点缺少 ID", reason="invalid_argument")
            for key in (op.get("patch") or {}):
                if key not in ("title", "position", "width", "height", "metadata"):
                    raise AppError(400, "方案包含不支持的节点更新字段", reason="invalid_argument")
        elif kind == "connect_nodes":
            if (op.get("id") or "") == "" or (op.get("fromNodeId") or "") == "" or (op.get("toNodeId") or "") == "":
                raise AppError(400, "连线必须有稳定 ID 和两个端点", reason="invalid_argument")
        elif kind == "select_nodes":
            pass
        else:
            raise AppError(400, "创作方案仅允许新增、连线、更新和选择节点", reason="invalid_argument")


def _proposal_hash(raw_proposal, ops):
    proposal_part = compact_json(raw_proposal) if raw_proposal is not None else "null"
    payload = "[" + proposal_part + "," + encode_struct(_ops_structs(ops)) + "]"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _document_objects(value):
    if not isinstance(value, list):
        raise AppError(400, "画布节点或连线格式无效", reason="invalid_argument")
    out = {}
    for raw in value:
        if not isinstance(raw, dict):
            raise AppError(400, "画布对象格式无效", reason="invalid_argument")
        oid = _string_value(raw.get("id"))
        if oid == "" or oid in out:
            raise AppError(400, "画布对象 ID 缺失或重复", reason="invalid_argument")
        out[oid] = raw
    return out


def _approval_baseline(payload_json, ops):
    doc = _parse_document(payload_json)
    nodes = _document_objects(doc.get("nodes"))
    selected = []
    for op in ops:
        if (op.get("type") or "") != "update_node":
            continue
        oid = op.get("id") or ""
        node = nodes.get(oid)
        if node is None:
            raise AppError(409, "待修改节点不存在", reason="conflict")
        baseline = {"id": oid}
        patch = op.get("patch") or {}
        for key in patch:
            if key != "metadata":
                baseline[key] = node.get(key)
        metadata = node.get("metadata") if isinstance(node.get("metadata"), dict) else {}
        patch_meta = patch.get("metadata") if isinstance(patch.get("metadata"), dict) else {}
        op_meta = op.get("metadata") if isinstance(op.get("metadata"), dict) else {}
        saved = {}
        for key in {**patch_meta, **op_meta}:
            saved[key] = metadata.get(key)
        baseline["metadata"] = saved
        selected.append(baseline)
    value = {"nodes": selected}
    _validate_json(value)
    return canonical_json(value)


def _revoke_submissions(conn, run_id):
    conn.execute("UPDATE creation_submissions SET revoked_at = ? WHERE run_id = ? AND task_id IS NULL AND revoked_at IS NULL",
                 (_db_now(), run_id))


def _approve_proposal(conn, user_id, run, cmd, now_dt):
    version = cmd.get("proposalVersion") or 0
    if (cmd.get("revision") or 0) != run["revision"] or version <= 0:
        raise AppError(409, MSG_STATE_CHANGED, reason="conflict")
    ops = cmd.get("ops") or []
    _validate_ops(ops)
    _validate_json(cmd.get("proposal"))
    for op in ops:
        meta = op.get("metadata") if isinstance(op.get("metadata"), dict) else {}
        key = _string_value(meta.get("storageKey"))
        if key:
            if not key.startswith("resource:"):
                raise AppError(400, "已有素材必须来自当前账号资源库", reason="invalid_argument")
            res = _rows(conn, "SELECT status FROM resources WHERE id = ? AND user_id = ? LIMIT 1",
                        (key[len("resource:"):], user_id))
            if not res:
                raise AppError(404, MSG_NOT_FOUND, reason="not_found")
            if res[0]["status"] != "ready":
                raise AppError(400, "已有素材尚未就绪", reason="invalid_argument")
    hash_ = _proposal_hash(cmd.get("_raw_proposal"), ops)
    approved_version = run["approved_proposal_version"] or 0
    if version <= approved_version:
        if version == approved_version and hash_ == run["approved_proposal_hash"]:
            return True
        raise AppError(409, MSG_STATE_CHANGED, reason="conflict")
    _revoke_submissions(conn, run["id"])
    run["approved_operations_json"] = encode_struct(_ops_structs(ops))
    run["approved_proposal_version"] = version
    run["approved_proposal_hash"] = hash_
    run["approved_at"] = _fmt(now_dt)
    run["approved_canvas_json"] = ""
    if run["canvas_id"]:
        canvas = _rows(conn, "SELECT payload_json FROM canvas_projects WHERE id = ? AND user_id = ? LIMIT 1",
                       (run["canvas_id"], user_id))
        if not canvas:
            raise AppError(404, MSG_NOT_FOUND, reason="not_found")
        run["approved_canvas_json"] = _approval_baseline(canvas[0]["payload_json"] or "", ops)
    return False


def _invalidate_proposal(conn, run, cmd):
    if (cmd.get("revision") or 0) != run["revision"]:
        raise AppError(409, MSG_STATE_CHANGED, reason="conflict")
    _revoke_submissions(conn, run["id"])
    run["approved_at"] = None
    run["approved_proposal_hash"] = ""
    run["approved_operations_json"] = ""
    run["approved_canvas_json"] = ""