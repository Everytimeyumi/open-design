"""独立 continuation worker：领取就绪回执，恢复同一 AgentScope reply，消费完整 NDJSON。"""
import asyncio
import json
import secrets

from ..assistant import continuations as continuations
from ..task import reads as task_reads
from ..assistant_engine import assistant_agent_state, assistant_chat, engine_registry


async def interrupt_parked(conn, data_dir, user_id, canvas_id, session_id, request_id):
    rows = task_reads._rows(
        conn,
        "SELECT * FROM assistant_continuations WHERE user_id=? AND canvas_id=? AND session_id=? "
        "AND request_id=? AND state IN ('waiting','claimed','cancelled') LIMIT 1",
        (user_id, canvas_id, session_id, request_id))
    if not rows:
        return False
    row = rows[0]
    snapshot = continuations.load_claim_snapshot(conn, user_id, row["id"])
    state_blob, reply_id, parked = assistant_agent_state.load_resume(conn, session_id)
    owner = conn.execute("SELECT user_id FROM assistant_agent_states WHERE session_id=? LIMIT 1",
                         (session_id,)).fetchone()
    if not state_blob or not reply_id or not parked or owner is None or owner[0] != user_id:
        return False
    if snapshot is not None:
        if snapshot["replyId"] != reply_id or snapshot["parkedToolCalls"] != parked:
            return False
    elif row["id"] not in continuations.continuation_ids_for_calls(
            conn, user_id, parked, canvas_id, session_id, include_cancelled=True):
        return False
    provider, _reason = assistant_chat.resolve_assistant_provider(data_dir)
    if provider is None:
        return False
    engine = assistant_chat.AgentScopeEngine(
        assistant_chat.build_model(provider), [], assistant_chat.SYSTEM_PROMPT, state_blob=state_blob)
    await engine.interrupt()
    assistant_agent_state.save_state(conn, session_id, user_id, engine.dump_state(),
                                     reply_id=engine.reply_id, parked_tool_calls=None)
    return True


async def _heartbeat(conn, cont_id, owner, lease_seconds, turn_id):
    try:
        while True:
            await asyncio.sleep(max(1, lease_seconds // 3))
            if not continuations.renew_continuation(conn, cont_id, owner, lease_seconds):
                break
    except asyncio.CancelledError:
        return
    except Exception:
        pass
    task = engine_registry.task_for(turn_id)
    if task is not None and not task.done():
        task.cancel()


async def process_one(conn, data_dir, pending, owner, lease_seconds=120):
    rows = continuations._continuation_row(conn, pending["id"], pending["user_id"])
    if not rows:
        return False
    row = rows[0]
    if row["state"] != "waiting":
        return False
    _state, reply_id, parked = assistant_agent_state.load_resume(conn, row["session_id"])
    state_owner = conn.execute("SELECT user_id FROM assistant_agent_states WHERE session_id=? LIMIT 1",
                               (row["session_id"],)).fetchone()
    if not parked or not reply_id or state_owner is None or state_owner[0] != row["user_id"]:
        continuations.mark_continuation_failed(conn, row["id"], "parked_state_missing")
        return True
    results, reason = continuations.build_resume_results(
        conn, row["user_id"], parked, row["canvas_id"], row["session_id"])
    if reason == "waiting":
        return False
    if reason is not None:
        continuations.mark_continuation_failed(conn, row["id"], reason)
        return True
    barrier_ids = continuations.continuation_ids_for_calls(
        conn, row["user_id"], parked, row["canvas_id"], row["session_id"])
    try:
        view, claimed = continuations.claim_continuation(
            conn, row["user_id"], row["id"], data_dir, expected_revision=row["revision"],
            lease_owner=owner, lease_seconds=lease_seconds, barrier_ids=barrier_ids,
            reply_id=reply_id, parked_calls=parked, resume_results=results)
    except Exception as err:
        reason = getattr(err, "reason", "")
        if reason in ("continuation_waiting", "continuation_session_busy"):
            return False
        if reason == "continuation_conflict":
            return False
        raise
    if not claimed:
        return False
    turn_id = view["turnId"]
    heartbeat = None
    try:
        snapshot = continuations.load_claim_snapshot(conn, row["user_id"], row["id"], owner)
        if snapshot is None:
            raise RuntimeError("continuation_snapshot_missing")
        results = snapshot["results"]
        continuations.verify_continuation(
            conn, row["user_id"], row["id"], turn_id, row["session_id"], lease_owner=owner)
        heartbeat = asyncio.create_task(_heartbeat(conn, row["id"], owner, lease_seconds, turn_id))
        end = None
        async for line in assistant_chat.run_resume(
                conn, data_dir, row["user_id"], row["canvas_id"], turn_id, row["session_id"],
                results, request_id=view["requestId"], expected_resume=snapshot):
            payload = json.loads(line)
            if payload.get("type") == "turn_end":
                end = payload
        if end is None:
            continuations.mark_continuation_failed(conn, row["id"], "turn_end_missing", owner)
        elif end.get("cancelled"):
            continuations.mark_continuation_failed(conn, row["id"], "cancelled", owner, cancelled=True)
        elif end.get("status") == "done" and not end.get("error"):
            continuations.mark_continuation_done(conn, row["id"], owner)
            conn.commit()
        else:
            continuations.mark_continuation_failed(
                conn, row["id"], end.get("errorReason") or end.get("error") or "resume_failed", owner)
        return True
    except asyncio.CancelledError:
        raise
    except Exception as err:
        if getattr(err, "reason", "") == "continuation_waiting":
            continuations.release_continuation(conn, row["id"], owner)
            return False
        continuations.mark_continuation_failed(conn, row["id"], str(err)[:2000], owner)
        return True
    finally:
        if heartbeat is not None:
            heartbeat.cancel()
            await asyncio.gather(heartbeat, return_exceptions=True)


async def run_worker_loop(conn, data_dir, owner=None, lease_seconds=120, max_iterations=None):
    owner = owner or "continuation:" + secrets.token_hex(8)
    continuations.recover_orphaned_continuations(conn)
    iterations = 0
    cursor = ""
    while max_iterations is None or iterations < max_iterations:
        iterations += 1
        continuations.fail_expired_continuations(conn)
        pending = continuations.pending_continuations(conn, cursor)
        if not pending and cursor:
            cursor = ""
            pending = continuations.pending_continuations(conn)
        if not pending:
            await asyncio.sleep(0.5)
            continue
        active_sessions = set()
        progressed = False
        for row in pending:
            if row["session_id"] in active_sessions:
                continue
            active_sessions.add(row["session_id"])
            progressed = await process_one(conn, data_dir, row, owner, lease_seconds) or progressed
        cursor = pending[-1]["id"]
        if not active_sessions or not progressed:
            await asyncio.sleep(0.5)
