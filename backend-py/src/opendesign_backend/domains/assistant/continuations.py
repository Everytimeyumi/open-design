"""助手自动继续读写路径：continuation 的登记、清单绑定、取消、领取与投影。

GET /assistant/continuations：按 user/canvas/session 查活跃回执及最近终态；waiting 行回读最新
任务结果刷新 task_ids_json（CAS revision+1）；再投影为界面视图（模型字段 +
taskIds + nodeIds + message + 安全错误文案）。终态保留给前端展示，不参与 worker 领取。

写路径由本模块权威实现：arm/register_manifest/cancel/claim 保持状态机与 CAS 语义；
scope 检查改用 session-currency（skill-context 域未落地）——current 会话即 active，
scope_id=session_id、scope_revision=会话行 counter，会话切换或降级即 scope_changed。
"""
import hashlib
import json
from datetime import datetime, timezone

from ..canvas import projects as canvas_projects

from ..task import reads as task_reads
from ..projects import _tx
from ..failure.classify import classify_text
from ..failure.base import REQUEST_NOT_SENT
from ..operations.errors import conflict as _conflict, invalid_arg, not_found

CONTINUATION_MESSAGE = "【自动继续】本次生成状态已更新。先看制作现场摘要核对原任务与实际结果（仅在需要完整长文或时间线细节时才调 canvas_get），不把旧媒体当成本次产物。单批生成完成或用户要求生成后复查时，用 media_overview / media_inspect 检查新生成画面质量（如手部畸形、五官崩坏、文字错乱等），发现问题则修改提示词并重新提交生成提议。整片授权内的素材已由任务调度按就绪依赖推进；素材齐后直接完成声音、字幕、剪辑、成片和可编辑工程。成功绑定节点的durationMs是实际时长，顺序剪辑无需逐份审片，集中检查最终成片。失败或结果未知时检查并恢复原任务，不重复提交。新增或修改已确认的生成内容才重新确认。不要改动或发送我的未发送草稿。"

_CONTINUATION_MSG = "暂不能自动继续，请查看本次生成或手动继续"


def _continuation_error(reason):
    """统一的 continuation 错误：409 conflict + reason="continuation_"+reason。"""
    return _conflict("continuation_" + reason, _CONTINUATION_MSG)


def _now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _encode_list(values):
    return json.dumps(list(values), ensure_ascii=False, separators=(",", ":"))


def _continuation_id(user_id, source_turn_id, proposal_id):
    digest = hashlib.sha256((user_id + "\x00" + source_turn_id + "\x00" + proposal_id).encode("utf-8"))
    return digest.hexdigest()[:48]


def _session_scope(conn, user_id, canvas_id, session_id):
    """以会话货币给出 (scope_id, revision, active)，界定写范围是否仍然有效。

    语义是「默认 active，仅显式降级或会话切换才失效」：
    这里以 assistant_sessions.current 作会话货币——行缺失（首次 arm / 无 durable 会话）
    等同新建即 active；存在但非 current（用户切走会话）视为 scope_changed。
    返回 (scope_id, scope_revision, active)。
    """
    row = conn.execute("SELECT current FROM assistant_sessions WHERE user_id = ? AND canvas_id = ? "
                       "AND session_id = ? LIMIT 1", (user_id, canvas_id, session_id)).fetchone()
    if row is None:
        return session_id, 1, True   # 无行即新建 context：lifecycle active，初始 currency 用 1 表示
    current = bool(row["current"]) if isinstance(row, dict) else bool(row[0])
    return session_id, 1 if current else 0, current


def _load_source_turn(conn, source_turn_id):
    row = task_reads._rows(conn, "SELECT * FROM assistant_turns WHERE turn_id = ? LIMIT 1", (source_turn_id,))
    return row[0] if row else None


def _continuation_row(conn, cont_id, user_id):
    return task_reads._rows(
        conn, "SELECT * FROM assistant_continuations WHERE id = ? AND user_id = ? LIMIT 1", (cont_id, user_id))


def ensure_worker_schema(conn):
    owns_transaction = not conn.in_transaction
    columns = {row[1] for row in conn.execute("PRAGMA table_info(assistant_continuations)")}
    additions = {
        "lease_owner": "text",
        "lease_until": "datetime",
        "attempt_count": "integer NOT NULL DEFAULT 0",
        "last_error": "text",
        "reply_id": "text",
        "parked_tool_calls_json": "text",
        "resume_results_json": "text",
    }
    try:
        for name, declaration in additions.items():
            if name not in columns:
                conn.execute(f"ALTER TABLE assistant_continuations ADD COLUMN {name} {declaration}")
        if owns_transaction:
            conn.commit()
    except BaseException:
        if owns_transaction:
            conn.rollback()
        raise


def arm_continuation(conn, user_id, input_):
    """登记自动继续：校验→定位 id→事务内源轮次/scope/canvas 校验→幂等回放或插入 waiting。"""
    node_ids = [n for n in (input_.get("nodeIds") or []) if (n or "").strip()]
    ensure_worker_schema(conn)
    kind = (input_.get("kind") or "").strip()
    proposal_id = (input_.get("proposalId") or "").strip()
    canvas_id = (input_.get("canvasId") or "").strip()
    session_id = (input_.get("sessionId") or "").strip()
    source_turn_id = (input_.get("sourceTurnId") or "").strip()
    if not node_ids or len(node_ids) > 8 or kind not in ("image", "video", "audio") \
            or not (proposal_id.startswith("prop-") or proposal_id.startswith("gp-")):
        raise _continuation_error("invalid")
    cont_id = _continuation_id(user_id, source_turn_id, proposal_id)
    with _tx(conn):
        source = _load_source_turn(conn, source_turn_id)
        if source is None:
            raise _continuation_error("not_found")
        from ..assistant import turns as assistant_turns
        src = assistant_turns.record_from_row(source)
        if src.user_id != user_id or src.canvas_id != canvas_id or src.durable_session_id != session_id \
                or src.undone or src.effective_state() != assistant_turns.STATE_SETTLED \
                or assistant_turns.mode(src.permission_mode) == assistant_turns.PERMISSION_READ_ONLY:
            raise _continuation_error("scope_changed")
        if src.continuation_invalidated:
            raise _continuation_error("intent_changed")
        scope_id, scope_rev, active = _session_scope(conn, user_id, canvas_id, session_id)
        if not active:
            raise _continuation_error("scope_changed")
        existing = _continuation_row(conn, cont_id, user_id)
        if existing:
            row = existing[0]
            if row["session_id"] != session_id or row["kind"] != kind \
                    or row["source_node_ids"] != _encode_list(sorted(node_ids)):
                raise _continuation_error("conflict")
            if row["state"] == "cancelled":
                raise _continuation_error("cancelled")
            return _continuation_view(row)
        raw = canvas_projects.get_canvas_project(conn, user_id, canvas_id)
        owned = {}
        for node in raw.get("nodes") or []:
            if isinstance(node, dict) and node.get("id"):
                owned[node["id"]] = node.get("type")
        for nid in node_ids:
            if owned.get(nid) != kind:
                raise _continuation_error("target_changed")
        now = _now()
        encoded_nodes = _encode_list(sorted(node_ids))
        conn.execute(
            "INSERT INTO assistant_continuations (id, user_id, canvas_id, session_id, scope_id, scope_revision, "
            "source_turn_id, proposal_id, kind, permission_mode, source_node_ids, manifest_json, request_id, "
            "turn_id, state, revision, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (cont_id, user_id, canvas_id, session_id, scope_id, scope_rev, source_turn_id, proposal_id, kind,
             src.permission_mode, encoded_nodes, "{}", "generation_" + cont_id, cont_id, "waiting", 1, now, now))
        row = _continuation_row(conn, cont_id, user_id)[0]
    return _continuation_view(row)


def _check_continuation_scope(conn, row):
    """continuation 是否仍可推进：源轮次未撤销、会话匹配、scope active、非 cancelled/stopping。"""
    from ..assistant import turns as assistant_turns
    source = _load_source_turn(conn, row["source_turn_id"])
    if source is None:
        raise _continuation_error("not_found")
    src = assistant_turns.record_from_row(source)
    if src.undone or src.durable_session_id != row["session_id"]:
        raise _continuation_error("scope_changed")
    scope_id, _rev, active = _session_scope(conn, row["user_id"], row["canvas_id"], row["session_id"])
    if scope_id != row["scope_id"] or not active:
        raise _continuation_error("scope_changed")
    if row["state"] in ("cancelled", "stopping"):
        raise _continuation_error("cancelled")


def attach_task_ids(conn, user_id, cont_id, task_ids):
    with _tx(conn):
        rows = _continuation_row(conn, cont_id, user_id)
        if not rows:
            raise _continuation_error("not_found")
        row = rows[0]
        _check_continuation_scope(conn, row)
        if row["state"] != "waiting":
            raise _continuation_error("already_claimed")
        merged = _unique_sorted(list(json.loads(row["task_ids_json"] or "[]")) + list(task_ids or []))
        conn.execute("UPDATE assistant_continuations SET task_ids_json=?, revision=revision+1, updated_at=? WHERE id=?",
                     (_encode_list(merged), _now(), cont_id))


def register_manifest(conn, user_id, cont_id, manifest):
    """登记 continuation 清单：锁行+scope 校验→operationId 语法→深比较回放→merge。"""
    source_node_id = (manifest.get("sourceNodeId") or "").strip()
    submissions = manifest.get("submissions") or []
    with _tx(conn):
        rows = _continuation_row(conn, cont_id, user_id)
        if not rows:
            raise _continuation_error("not_found")
        row = rows[0]
        _check_continuation_scope(conn, row)
        try:
            sources = json.loads(row["source_node_ids"] or "[]")
        except ValueError:
            raise RuntimeError("continuation snapshot corrupt")
        if source_node_id not in sources or not submissions or len(submissions) > 8:
            raise _continuation_error("invalid")
        prefix = "proposal:" + row["proposal_id"] + ":" + source_node_id
        seen = set()
        normalized = []
        for i, submission in enumerate(submissions):
            want = ("%s:%d" % (prefix, i)) if len(submissions) > 1 else prefix
            op_id = (submission.get("operationId") or "").strip()
            outputs = [o for o in (submission.get("outputNodeIds") or [])]
            if op_id != want or not outputs or len(outputs) > 8:
                raise _continuation_error("invalid")
            for node in outputs:
                if not (node or "").strip() or node in seen:
                    raise _continuation_error("invalid")
                seen.add(node)
            normalized.append({"operationId": op_id, "outputNodeIds": outputs})
        try:
            manifests = json.loads(row["manifest_json"] or "{}")
        except ValueError:
            raise RuntimeError("continuation snapshot corrupt")
        canonical = {"sourceNodeId": source_node_id, "submissions": normalized}
        previous = manifests.get(source_node_id)
        if previous is not None:
            if _deep_equal_manifest(previous, canonical):
                return
            raise _continuation_error("conflict")
        if row["state"] != "waiting":
            raise _continuation_error("already_claimed")
        manifests[source_node_id] = canonical
        conn.execute("UPDATE assistant_continuations SET manifest_json = ?, revision = ?, updated_at = ? WHERE id = ?",
                     (json.dumps(manifests, ensure_ascii=False, separators=(",", ":")), row["revision"] + 1,
                      _now(), cont_id))


def _deep_equal_manifest(a, b):
    def norm(m):
        subs = [{"operationId": s.get("operationId"), "outputNodeIds": list(s.get("outputNodeIds") or [])}
                for s in (m.get("submissions") or [])]
        return {"sourceNodeId": m.get("sourceNodeId"), "submissions": subs}
    return norm(a) == norm(b)


def cancel_continuations(conn, user_id, canvas_id, session_id, pending_only=False):
    """取消 continuation：先围栏源轮次 continuation_invalidated（防延迟 arm 复活旧计划），
    再把 waiting/claimed(+running unless pendingOnly) 置 cancelled，非 waiting 行的业务轮次 settle。"""
    if not canvas_id or not session_id:
        raise invalid_arg("invalid_argument", "canvasId 与 sessionId 必填")
    from ..assistant import turns as assistant_turns
    states = ["waiting", "claimed"] + ([] if pending_only else ["running"])
    placeholders = ",".join("?" * len(states))
    with _tx(conn):
        conn.execute("UPDATE assistant_turns SET continuation_invalidated = 1 WHERE user_id = ? AND canvas_id = ? "
                     "AND durable_session_id = ?", (user_id, canvas_id, session_id))
        rows = task_reads._rows(
            conn, "SELECT * FROM assistant_continuations WHERE user_id = ? AND canvas_id = ? AND session_id = ? "
            "AND state IN (%s)" % placeholders,
            tuple([user_id, canvas_id, session_id] + states))
        now = _now()
        for row in rows:
            conn.execute("UPDATE assistant_continuations SET state = 'cancelled', revision = revision + 1, "
                         "updated_at = ? WHERE id = ? AND state IN (%s)" % placeholders,
                         tuple([now, row["id"]] + states))
            if row["state"] != "waiting":
                conn.execute("UPDATE assistant_turns SET state = ? WHERE turn_id = ?",
                             (assistant_turns.STATE_SETTLED, row["turn_id"]))


def check_proposal_runnable(conn, user_id, turn_id, canvas_id):
    """校验提案是否可运行：归属不符→404，已撤销→409 undone，作用域失效→409 intent_changed。"""
    from ..generation import submit as generation_submit
    row = generation_submit._turn_row(conn, user_id, turn_id, canvas_id)
    if row is None:
        raise not_found("turn_not_found", "轮次不存在")
    if row["undone"]:
        raise _conflict("turn_undone", "这一轮已撤销，不会生成。")
    if row["continuation_invalidated"]:
        raise _conflict("continuation_intent_changed", _CONTINUATION_MSG)


def claim_continuation(conn, user_id, cont_id, data_dir=None, expected_revision=None,
                       lease_owner="", lease_seconds=120, barrier_ids=(), reply_id="",
                       parked_calls=(), resume_results=()):
    """领取 continuation：CAS waiting→claimed + 同事务插入业务轮次（复用源 generation_authorization），
    回执齐备才授权，缺失绝不新建付费提交。返回 (view, submit_needed)；submit_needed=False 表示幂等回放无需新 run_chat。"""
    from ..assistant import turns as assistant_turns
    from ..generation import submit as generation_submit
    from ..assistant_engine import assistant_agent_state
    ensure_worker_schema(conn)
    result = {}
    with _tx(conn):
        rows = _continuation_row(conn, cont_id, user_id)
        if not rows:
            raise _continuation_error("not_found")
        row = rows[0]
        _check_continuation_scope(conn, row)
        if row["state"] in ("claimed", "running", "done"):
            return _continuation_view(row), False   # 幂等：不产生第二个业务轮次/付费提交
        if row["state"] != "waiting":
            raise _continuation_error("conflict")
        busy = conn.execute(
            "SELECT 1 FROM assistant_turns WHERE user_id=? AND durable_session_id=? "
            "AND state=? AND undone=0 AND turn_id<>? LIMIT 1",
            (user_id, row["session_id"], assistant_turns.STATE_OPEN, cont_id),
        ).fetchone()
        if busy is not None:
            raise _continuation_error("session_busy")
        if expected_revision is not None and row["revision"] != expected_revision:
            raise _continuation_error("conflict")
        if reply_id or parked_calls or resume_results:
            current_blob, current_reply, current_parked = assistant_agent_state.load_resume(conn, row["session_id"])
            state_owner = conn.execute("SELECT user_id FROM assistant_agent_states WHERE session_id=? LIMIT 1",
                                       (row["session_id"],)).fetchone()
            current_barrier = continuation_ids_for_calls(
                conn, user_id, current_parked, row["canvas_id"], row["session_id"])
            expected_results, result_reason = build_resume_results(
                conn, user_id, current_parked, row["canvas_id"], row["session_id"])
            if (not current_blob or current_reply != reply_id or current_parked != list(parked_calls)
                    or state_owner is None or state_owner[0] != user_id
                    or row["id"] not in current_barrier or set(current_barrier) != set(barrier_ids)
                    or result_reason is not None or expected_results != list(resume_results)):
                raise _continuation_error("continuation_state_mismatch")
        ids, selected, reason = _continuation_results(conn, row)
        if reason == "waiting":
            raise _continuation_error("waiting")
        if reason in ("task_mismatch",):
            raise _continuation_error(reason)
        raw = json.dumps(canvas_projects.get_canvas_project(conn, user_id, row["canvas_id"])).encode()
        assets, tasks = assistant_turns.associated_references(raw)
        doc = json.loads(raw)
        # 会话历史按毫秒展示。这里只提高业务轮次时间精度，租约计时仍沿用原格式。
        created = datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
        rec = assistant_turns.Record(turn_id=row["turn_id"], user_id=user_id, canvas_id=row["canvas_id"],
                                     permission_mode=row["permission_mode"],
                                     revision_before=assistant_turns.document_revision(doc),
                                     state=assistant_turns.STATE_OPEN, created_at=created,
                                     selected_node_ids=selected, associated_asset_ids=assets,
                                     associated_task_ids=assistant_turns.unique_sorted(list(tasks) + list(ids)),
                                     document=raw, durable_session_id=row["session_id"])
        source = _load_source_turn(conn, row["source_turn_id"])
        rec.generation_authorization_json = source["generation_authorization_json"] or ""
        assistant_turns._insert(conn, rec, _now())
        previous = row["revision"]
        encoded = json.dumps(ids, ensure_ascii=False, separators=(",", ":"))
        lease_until = datetime.fromtimestamp(
            datetime.now(timezone.utc).timestamp() + lease_seconds, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        cur = conn.execute(
            "UPDATE assistant_continuations SET state='claimed', revision = revision + 1, revision_before = ?, "
            "task_ids_json = ?, lease_owner = ?, lease_until = ?, attempt_count = attempt_count + 1, "
            "last_error = NULL, reply_id = ?, parked_tool_calls_json = ?, resume_results_json = ?, "
            "updated_at = ? WHERE id = ? AND revision = ? AND state = 'waiting'",
            (rec.revision_before, encoded, lease_owner or None, lease_until,
             reply_id or "", json.dumps(list(parked_calls), ensure_ascii=False, separators=(",", ":")),
             json.dumps(list(resume_results), ensure_ascii=False, separators=(",", ":")),
             _now(), cont_id, previous))
        if cur.rowcount != 1:
            raise _continuation_error("conflict")
        for other_id in barrier_ids:
            if other_id == cont_id:
                continue
            other_rows = _continuation_row(conn, other_id, user_id)
            if other_rows and other_rows[0]["session_id"] == row["session_id"]:
                if other_rows[0]["state"] != "waiting":
                    raise _continuation_error("conflict")
                conn.execute("UPDATE assistant_continuations SET state='satisfied', revision=revision+1, "
                             "lease_owner=NULL, lease_until=NULL, updated_at=? WHERE id=? AND state='waiting'",
                             (_now(), other_id))
        row = dict(row, state="claimed", revision=previous + 1, task_ids_json=encoded,
                   revision_before=rec.revision_before, lease_owner=lease_owner or None,
                   lease_until=lease_until, attempt_count=(row.get("attempt_count") or 0) + 1)
        result["view"] = _continuation_view(row)
    return result["view"], True


def load_claim_snapshot(conn, user_id, cont_id, lease_owner=""):
    rows = _continuation_row(conn, cont_id, user_id)
    if not rows:
        return None
    row = rows[0]
    if row["state"] not in ("claimed", "running") \
            or (lease_owner and row["lease_owner"] != lease_owner) \
            or not row["reply_id"] or not row["parked_tool_calls_json"] \
            or not row["resume_results_json"]:
        return None
    return {
        "replyId": row["reply_id"],
        "parkedToolCalls": json.loads(row["parked_tool_calls_json"]),
        "results": json.loads(row["resume_results_json"]),
    }


def verify_continuation(conn, user_id, cont_id, turn_id, session_id, lease_owner=""):
    """校验 continuation 运行权（宿主令牌，claimed→running）：归属→err，非本业务轮次/会话或状态不符
    →cancelled，scope 与结果齐备后置 running。"""
    ensure_worker_schema(conn)
    with _tx(conn):
        rows = _continuation_row(conn, cont_id, user_id)
        if not rows:
            raise not_found("not_found", "继续任务不存在")
        row = rows[0]
        if row["turn_id"] != turn_id or row["session_id"] != session_id \
                or row["state"] not in ("claimed", "running"):
            raise _continuation_error("cancelled")
        _check_continuation_scope(conn, row)
        _ids, _sel, reason = _continuation_results(conn, row)
        if reason not in (None, "target_changed"):
            raise _continuation_error(reason)
        conditions = "id = ? AND state IN ('claimed','running')"
        args = [_now(), cont_id]
        if lease_owner:
            conditions += " AND lease_owner = ?"
            args.append(lease_owner)
        cur = conn.execute("UPDATE assistant_continuations SET state = 'running', revision = revision + 1, "
                           "updated_at = ? WHERE " + conditions, tuple(args))
        if cur.rowcount != 1:
            raise _continuation_error("conflict")


def pending_continuations(conn, after_id="", limit=16):
    """后台 scanner 按游标领取 waiting 行（created_at/id ASC，默认每批 16 条）。"""
    ensure_worker_schema(conn)
    sql = "SELECT id, user_id, canvas_id, session_id FROM assistant_continuations WHERE state = 'waiting'"
    args = []
    if after_id:
        sql += " AND id > ?"
        args.append(after_id)
    sql += " ORDER BY id ASC LIMIT ?"
    args.append(limit)
    return task_reads._rows(conn, sql, tuple(args))


def mark_continuation_done(conn, cont_id, lease_owner=""):
    ensure_worker_schema(conn)
    sql = "UPDATE assistant_continuations SET state = 'done', revision = revision + 1, lease_owner = NULL, " \
          "lease_until = NULL, last_error = NULL, updated_at = ? WHERE id = ? AND state IN ('claimed','running')"
    args = [_now(), cont_id]
    if lease_owner:
        sql += " AND lease_owner = ?"
        args.append(lease_owner)
    return conn.execute(sql, tuple(args)).rowcount


def mark_continuation_failed(conn, cont_id, error="", lease_owner="", cancelled=False):
    ensure_worker_schema(conn)
    state = "cancelled" if cancelled else "failed"
    sql = "UPDATE assistant_continuations SET state = ?, revision = revision + 1, lease_owner = NULL, " \
          "lease_until = NULL, last_error = ?, updated_at = ? WHERE id = ? AND state IN ('waiting','claimed','running')"
    args = [state, error[:2000], _now(), cont_id]
    if lease_owner:
        sql += " AND lease_owner = ?"
        args.append(lease_owner)
    changed = conn.execute(sql, tuple(args)).rowcount
    if changed:
        from ..assistant import turns as assistant_turns
        row = task_reads._rows(
            conn, "SELECT turn_id FROM assistant_continuations WHERE id = ?", (cont_id,))
        if row:
            conn.execute("UPDATE assistant_turns SET state = ? WHERE turn_id = ?",
                         (assistant_turns.STATE_SETTLED, row[0]["turn_id"]))
    conn.commit()
    return changed


def release_continuation(conn, cont_id, lease_owner=""):
    ensure_worker_schema(conn)
    with _tx(conn):
        sql = "UPDATE assistant_continuations SET state='waiting', revision=revision+1, lease_owner=NULL, " \
              "lease_until=NULL, updated_at=? WHERE id=? AND state='claimed'"
        args = [_now(), cont_id]
        if lease_owner:
            sql += " AND lease_owner=?"
            args.append(lease_owner)
        changed = conn.execute(sql, tuple(args)).rowcount
        if changed:
            from ..assistant import turns as assistant_turns
            conn.execute("DELETE FROM assistant_turns WHERE turn_id=? AND state=?",
                         (cont_id, assistant_turns.STATE_OPEN))
    return changed


def renew_continuation(conn, cont_id, lease_owner, lease_seconds):
    ensure_worker_schema(conn)
    until = datetime.fromtimestamp(
        datetime.now(timezone.utc).timestamp() + lease_seconds, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    changed = conn.execute("UPDATE assistant_continuations SET lease_until=?, updated_at=? WHERE id=? "
                           "AND lease_owner=? AND state IN ('claimed','running')", (until, _now(), cont_id, lease_owner)).rowcount
    conn.commit()
    return changed == 1


def recover_orphaned_continuations(conn):
    ensure_worker_schema(conn)
    rows = task_reads._rows(conn, "SELECT id FROM assistant_continuations WHERE state IN ('claimed','running')")
    for row in rows:
        mark_continuation_failed(conn, row["id"], "worker_restart")
    return len(rows)


def fail_expired_continuations(conn):
    ensure_worker_schema(conn)
    now = _now()
    rows = task_reads._rows(conn, "SELECT id, turn_id FROM assistant_continuations WHERE state IN ('claimed','running') "
                            "AND (lease_until IS NULL OR lease_until < ?)", (now,))
    for row in rows:
        mark_continuation_failed(conn, row["id"], "worker_restart")
    return len(rows)


def _unique_sorted(values):
    seen, out = set(), []
    for value in values:
        trimmed = (value or "").strip()
        if not trimmed or trimmed in seen:
            continue
        seen.add(trimmed)
        out.append(trimmed)
    return sorted(out)


def _materialized_asset_id(task_id, index):
    key = "materialize:" + (task_id or "").strip() + ":" + str(index)
    return "generation_" + hashlib.sha256(key.encode("utf-8")).hexdigest()


def _project_task(conn, task):
    """投影任务状态：返回 (outcome, stored_by_index, ready_resources, mismatch)。"""
    task_reads._hydrate_provider_request_ids(conn, [task])
    by_task, errs = task_reads._stored_outputs(conn, [task["id"]])
    binding = task_reads._target_binding_from_input(task.get("input_json") or "")
    stored = [task_reads._bind_output(o, task["id"], binding) for o in by_task.get(task["id"], [])]
    stored_by_index, ready = {}, {}
    for output in stored:
        idx = output.get("outputIndex")
        if idx in stored_by_index:
            return None, None, None, True
        rid = output.get("resourceId") or ""
        if rid and not output.get("materializationErrorCode"):
            row = conn.execute("SELECT id FROM resources WHERE id=? AND user_id=? AND status='ready' LIMIT 1",
                               (rid, task["user_id"])).fetchone()
            if row is not None:
                ready[rid] = True
                if not output.get("materializedAssetId"):
                    output["materializedAssetId"] = _materialized_asset_id(task["id"], idx)
            else:
                output["materializedAssetId"] = ""
        stored_by_index[idx] = output
    facts = task_reads._outcome_facts(conn, [task])[task["id"]]
    stage = task.get("stage") or ""
    blocked = stage != REQUEST_NOT_SENT and (stage == "submission_unknown" or classify_text(task.get("error") or "").blocks_manual_retry())
    _outputs, _state, outcome, _stage = task_reads.project_with_facts(task, stored, errs.get(task["id"]), blocked, facts)
    return outcome, stored_by_index, ready, False


def _inspect_task_targets(conn, task, expected_kind, primary_node_id, target_node_ids, nodes):
    """检查任务目标节点：返回状态 waiting/ready/failed/target_changed。"""
    for node_id in target_node_ids:
        meta = nodes.get(node_id)
        if meta is None:
            return "target_changed"
        bound = (meta.get("taskId") or "").strip()
        if not bound:
            # 确认回执先提交，客户端收到后才逐节点持久化 taskId。
            # 只短暂等待尚未绑定的节点，不接受其他任务的资源。
            try:
                created = datetime.fromisoformat(task.get("created_at") or "")
                age = (datetime.now(timezone.utc) - created).total_seconds()
            except (TypeError, ValueError, OverflowError):
                age = None
            if age is not None and 0 <= age < 30:
                return "waiting"
        if bound != task["id"]:
            return "target_changed"
    outcome, stored_by_index, ready, mismatch = _project_task(conn, task)
    if mismatch:
        return "task_mismatch"
    status = task.get("status")
    if status == "cancelled":
        return "failed"
    if status != "succeeded":
        if outcome.get("phase") in ("running", "fetching", "retrievable"):
            return "waiting"
        return "failed"
    if len(stored_by_index) > len(target_node_ids):
        return "task_mismatch"
    waiting = failed = target_changed = False
    for index, node_id in enumerate(target_node_ids):
        output = stored_by_index.get(index)
        if output is None:
            waiting = True
            continue
        if output.get("materializationErrorCode"):
            binding = output.get("targetBinding") or {}
            if output.get("mediaType") == expected_kind and binding.get("nodeId") == primary_node_id:
                failed = True
            else:
                waiting = True
            continue
        meta = nodes.get(node_id) or {}
        key = meta.get("storageKey") or ""
        if not output.get("resourceId") or not key.startswith("resource:") \
                or meta.get("status") != "success" or meta.get("resourceReloadAvailable") is True:
            waiting = True
            continue
        binding = output.get("targetBinding") or {}
        if key != "resource:" + output["resourceId"] or binding.get("nodeId") != primary_node_id \
                or output.get("mediaType") != expected_kind:
            target_changed = True
            continue
        if not ready.get(output["resourceId"]):
            waiting = True
            continue
    if waiting:
        return "waiting"
    if target_changed:
        return "target_changed"
    if failed or outcome.get("phase") == "failed":
        return "failed"
    if outcome.get("phase") != "ready":
        return "waiting"
    return "ready"


def _continuation_results(conn, row):
    """取 continuation 的最新结果：返回 (ids, selected, reason)；reason 为预期 continuation 错误（列表忽略）。"""
    try:
        sources = json.loads(row["source_node_ids"] or "[]")
        manifests = json.loads(row["manifest_json"] or "{}")
    except ValueError:
        raise RuntimeError("continuation snapshot corrupt")
    if not isinstance(sources, list) or not isinstance(manifests, dict) or len(manifests) != len(sources):
        return [], [], "waiting"
    raw = canvas_projects.get_canvas_project(conn, row["user_id"], row["canvas_id"])
    nodes = {}
    for n in raw.get("nodes") or []:
        if isinstance(n, dict) and n.get("id"):
            nodes[n["id"]] = n.get("metadata") or {}
    ids, selected = [], []
    waiting = target_changed = False
    for source in sources:
        manifest = manifests.get(source)
        if not isinstance(manifest, dict):
            return [], [], "waiting"
        for submission in manifest.get("submissions") or []:
            task = _task_for_submission(conn, row, source, submission)
            if task is None:
                waiting = True
                continue
            if task.get("type") != "canvas_" + (row["kind"] or ""):
                return [], [], "task_mismatch"
            try:
                input_doc = json.loads(task.get("input_json") or "{}")
            except ValueError:
                raise RuntimeError("task input corrupt")
            metadata = input_doc.get("metadata") or {}
            targets = metadata.get("outputNodeIds") or []
            if not targets:
                targets = [metadata.get("nodeId")]
            if metadata.get("sourceNodeId") != source or targets != (submission.get("outputNodeIds") or []):
                return [], [], "task_mismatch"
            ids.append(task["id"])
            state = _inspect_task_targets(conn, task, row["kind"], metadata.get("nodeId"), targets, nodes)
            if state == "task_mismatch":
                return ids, [], "task_mismatch"
            if state == "target_changed":
                target_changed = True
            elif state == "waiting":
                waiting = True
            elif state in ("ready", "failed"):
                selected.extend(targets)
    if waiting:
        return _unique_sorted(ids), [], "waiting"
    if target_changed:
        return _unique_sorted(ids), [], "target_changed"
    admitted = []
    if row["task_ids_json"]:
        try:
            admitted = json.loads(row["task_ids_json"])
        except ValueError:
            raise RuntimeError("continuation task ids corrupt")
    for admitted_id in admitted:
        if admitted_id not in ids:
            return ids, [], "task_mismatch"
    return _unique_sorted(ids), _unique_sorted(selected), None


def _task_for_submission(conn, row, source, submission):
    task_row = conn.execute(
        "SELECT * FROM tasks WHERE user_id=? AND project_id=? AND client_operation_id=? LIMIT 1",
        (row["user_id"], row["canvas_id"], submission.get("operationId"))).fetchone()
    if task_row is not None:
        cols = [d[0] for d in conn.execute("SELECT * FROM tasks LIMIT 0").description]
        return dict(zip(cols, task_row))
    try:
        admitted = json.loads(row["task_ids_json"] or "[]")
    except ValueError:
        return None
    for task_id in admitted:
        candidate = conn.execute("SELECT * FROM tasks WHERE user_id=? AND id=? LIMIT 1",
                                 (row["user_id"], task_id)).fetchone()
        if candidate is None:
            continue
        cols = [d[0] for d in conn.execute("SELECT * FROM tasks LIMIT 0").description]
        task = dict(zip(cols, candidate))
        metadata = json.loads(task.get("input_json") or "{}").get("metadata") or {}
        targets = metadata.get("outputNodeIds") or [metadata.get("nodeId")]
        if metadata.get("sourceNodeId") == source and targets == (submission.get("outputNodeIds") or []):
            return task
    return None


def _submission_states(conn, row):
    states = []
    manifests = json.loads(row["manifest_json"] or "{}")
    for source in json.loads(row["source_node_ids"] or "[]"):
        for submission in manifests.get(source, {}).get("submissions") or []:
            task = _task_for_submission(conn, row, source, submission)
            if task is None:
                return None
            metadata = json.loads(task.get("input_json") or "{}").get("metadata") or {}
            targets = metadata.get("outputNodeIds") or [metadata.get("nodeId")]
            nodes = {node.get("id"): node.get("metadata") or {}
                     for node in canvas_projects.get_canvas_project(conn, row["user_id"], row["canvas_id"]).get("nodes", [])}
            state = _inspect_task_targets(conn, task, row["kind"], metadata.get("nodeId"), targets, nodes)
            if state == "task_mismatch":
                return None
            fact = {"taskId": task["id"], "nodeIds": targets, "state": state}
            if targets:
                fact["nodeId"] = targets[0]
            if state == "ready":
                _outcome, outputs, ready, mismatch = _project_task(conn, task)
                if not mismatch:
                    for index, node_id in enumerate(targets):
                        output = outputs.get(index) or {}
                        resource_id = output.get("resourceId") or ""
                        if resource_id and ready.get(resource_id):
                            fact.setdefault("resources", []).append({
                                "nodeId": node_id, "resourceId": resource_id,
                                "mediaType": output.get("mediaType") or row["kind"],
                            })
            states.append(fact)
    return states


def _parked_proposal_id(call):
    try:
        value = call.get("input")
        parsed = json.loads(value) if isinstance(value, str) else value
    except (TypeError, ValueError):
        return ""
    return (parsed or {}).get("proposalId") or "" if isinstance(parsed, dict) else ""


def continuation_ids_for_calls(conn, user_id, parked_calls, canvas_id="", session_id="",
                               include_cancelled=False):
    ids = []
    states = "('waiting','claimed','running','cancelled')" if include_cancelled \
        else "('waiting','claimed','running')"
    for call in parked_calls:
        proposal_id = _parked_proposal_id(call)
        sql = ("SELECT id FROM assistant_continuations WHERE user_id=? AND proposal_id=? "
               "AND state IN " + states)
        args = [user_id, proposal_id]
        if canvas_id:
            sql += " AND canvas_id=?"
            args.append(canvas_id)
        if session_id:
            sql += " AND session_id=?"
            args.append(session_id)
        rows = task_reads._rows(conn, sql + " ORDER BY created_at ASC LIMIT 1", tuple(args))
        if not rows:
            return []
        ids.append(rows[0]["id"])
    return list(dict.fromkeys(ids))


def build_resume_results(conn, user_id, parked_calls, canvas_id="", session_id=""):
    """把已终结的业务任务映射为原 external ToolCall 的 SUCCESS/ERROR 结果。"""
    results = []
    for call in parked_calls:
        if call.get("name") != "canvas.generation.submit":
            return [], "task_mismatch"
        proposal_id = _parked_proposal_id(call)
        sql = ("SELECT * FROM assistant_continuations WHERE user_id=? AND proposal_id=? "
               "AND state IN ('waiting','claimed','running')")
        args = [user_id, proposal_id]
        if canvas_id:
            sql += " AND canvas_id=?"
            args.append(canvas_id)
        if session_id:
            sql += " AND session_id=?"
            args.append(session_id)
        rows = task_reads._rows(conn, sql + " ORDER BY created_at ASC LIMIT 1", tuple(args))
        if not rows:
            return [], "waiting"
        row = rows[0]
        ids, _selected, reason = _continuation_results(conn, row)
        if reason == "waiting":
            return [], "waiting"
        if reason not in (None, "target_changed"):
            return [], reason
        states = _submission_states(conn, row)
        if states is None or any(item["state"] == "waiting" for item in states):
            return [], "waiting"
        failed = reason == "target_changed" or any(
            item["state"] in ("failed", "target_changed") for item in states)
        results.append({
            "id": call.get("id"), "name": call.get("name"),
            "state": "error" if failed else "success",
            "output": json.dumps({"proposalId": proposal_id,
                                  "status": "failed" if failed else "succeeded",
                                  "taskIds": ids, "submissions": states},
                                 ensure_ascii=False, separators=(",", ":")),
        })
    return results, None


def _continuation_error_message(row):
    if row["state"] != "failed":
        return ""
    if row.get("last_error") == "worker_restart":
        return "后端重启后自动继续已停止，请核对结果后手动继续。"
    if row.get("last_error") == "task_mismatch":
        return "生成结果与已确认方案不一致，自动继续已停止；已完成的任务不会重复提交。"
    return "自动继续失败，请查看历史后手动继续。"


def _continuation_view(row):
    try:
        ids = json.loads(row["task_ids_json"] or "[]")
    except ValueError:
        ids = []
    if not isinstance(ids, list):
        ids = []
    try:
        manifests = json.loads(row["manifest_json"] or "{}")
    except ValueError:
        manifests = {}
    selected = []
    if isinstance(manifests, dict):
        for manifest in manifests.values():
            for submission in (manifest or {}).get("submissions") or []:
                selected.extend(submission.get("outputNodeIds") or [])
    return {"id": row["id"], "canvasId": row["canvas_id"], "sessionId": row["session_id"],
            "sourceTurnId": row["source_turn_id"], "proposalId": row["proposal_id"],
            "permissionMode": row["permission_mode"], "requestId": row["request_id"],
            "turnId": row["turn_id"], "state": row["state"], "revision": row["revision"],
            "taskIds": ids, "nodeIds": _unique_sorted(selected), "message": CONTINUATION_MESSAGE,
            "error": _continuation_error_message(row)}


def list_continuations(conn, user_id, canvas_id, session_id):
    rows = task_reads._rows(
        conn, "SELECT * FROM assistant_continuations WHERE user_id=? AND canvas_id=? AND session_id=? "
        "AND state IN ('waiting','claimed','running','done','failed','cancelled') "
        "ORDER BY CASE WHEN state IN ('waiting','claimed','running') THEN 0 ELSE 1 END, "
        "updated_at DESC, id ASC LIMIT 16",
        (user_id, canvas_id, session_id))
    views = []
    for row in rows:
        if row["state"] == "waiting":
            ids, _selected, _reason = _continuation_results(conn, row)
            if ids:
                ids = _unique_sorted(list(ids) + (_continuation_view(row)["taskIds"]))
                encoded = json.dumps(ids, ensure_ascii=False, separators=(",", ":"))
                if encoded != (row["task_ids_json"] or ""):
                    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                    conn.execute("UPDATE assistant_continuations SET task_ids_json=?, revision=?, updated_at=? "
                                 "WHERE id=? AND revision=? AND state='waiting'",
                                 (encoded, row["revision"] + 1, now, row["id"], row["revision"]))
                    conn.commit()
                    row = dict(row, task_ids_json=encoded)
        views.append(_continuation_view(row))
    return views