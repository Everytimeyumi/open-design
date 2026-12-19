"""生成单存储。

op_id="generation-order:"+proposal_id，op="canvas.generation.order"，payload_hash=canvas_id，
status="order:"+状态(pending/approved/submitted)，result_json=生成单 JSON。花钱闸门持久层：
propose 写 pending → 用户确认 approved → submit 写 submitted+taskIds（不重复扣费的基础）。
"""
import json

from ..operations import encode_struct
from ..projects import _tx
from ...runtime.dbutil import _db_now

OP_NAME = "canvas.generation.order"
STATUS_PENDING = "pending"
STATUS_APPROVED = "approved"
STATUS_SUBMITTED = "submitted"


def _op_id(proposal_id):
    return "generation-order:" + (proposal_id or "").strip()


def upsert_generation_order(conn, user_id, order):
    proposal_id = (order.get("proposalId") or "").strip() or (order.get("orderId") or "").strip()
    if not proposal_id:
        return
    order = dict(order)
    order["proposalId"] = proposal_id
    if not (order.get("orderId") or "").strip():
        order["orderId"] = proposal_id
    encoded = encode_struct(order)
    op_id = _op_id(proposal_id)
    status = "order:" + (order.get("status") or STATUS_PENDING)
    canvas_id = (order.get("canvasId") or "").strip()
    now = _db_now()
    with _tx(conn):
        existing = conn.execute("SELECT 1 FROM agent_op_records WHERE user_id = ? AND op_id = ? LIMIT 1",
                                (user_id, op_id)).fetchone()
        if existing is None:
            conn.execute("INSERT INTO agent_op_records (user_id, op_id, op, payload_hash, status, "
                         "result_json, turn_id, caller_kind, client_id, client_label, created_at, updated_at) "
                         "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                         (user_id, op_id, OP_NAME, canvas_id, status, encoded, "", "", "", "", now, now))
        else:
            conn.execute("UPDATE agent_op_records SET payload_hash = ?, status = ?, result_json = ?, "
                         "updated_at = ? WHERE user_id = ? AND op_id = ?",
                         (canvas_id, status, encoded, now, user_id, op_id))


def lookup_generation_order(conn, user_id, proposal_id):
    proposal_id = (proposal_id or "").strip()
    if not proposal_id:
        return None
    row = conn.execute("SELECT result_json FROM agent_op_records WHERE user_id = ? AND op_id = ? LIMIT 1",
                       (user_id, _op_id(proposal_id))).fetchone()
    if row is None or not row[0]:
        return None
    try:
        return json.loads(row[0])
    except ValueError:
        return None


def _set_status(conn, user_id, proposal_id, status, extra=None):
    order = lookup_generation_order(conn, user_id, proposal_id)
    if order is None:
        return None
    order["status"] = status
    order["updatedAt"] = _db_now()
    if extra:
        order.update(extra)
    upsert_generation_order(conn, user_id, order)
    return order


def approve_generation_order(conn, user_id, proposal_id, approved_by="owner"):
    return _set_status(conn, user_id, proposal_id, STATUS_APPROVED,
                       {"approvedBy": approved_by, "approvedAt": _db_now()})


def mark_generation_order_submitted(conn, user_id, proposal_id, task_ids, continuation_id="", approved_by="owner"):
    return _set_status(conn, user_id, proposal_id, STATUS_SUBMITTED,
                       {"taskIds": task_ids, "continuationId": continuation_id,
                        "approvedBy": approved_by, "approvedAt": _db_now()})


_ORDER_ALWAYS = ("orderId", "proposalId", "canvasId", "canvasRevision", "modelConfigRevision",
                 "callerKind", "approvalMode", "status", "kind", "model", "modelKey", "pricing",
                 "nodeIds", "targets", "createdAt", "updatedAt")
_ORDER_OMITEMPTY = ("callerClient", "approvedBy", "approvedAt", "note", "productionNodeIds",
                    "targetViews", "sourceTurnId", "taskIds", "regenerate", "continuationId")


def _project_order(raw):
    """投影生成订单：必填键缺省补默认值、可选键为空则省略、按键排序。"""
    out = {}
    for key in _ORDER_ALWAYS:
        if key in ("canvasRevision", "modelConfigRevision"):
            out[key] = raw.get(key, 0)
        elif key == "pricing":
            out[key] = raw.get(key)
        else:
            out[key] = raw.get(key, "")
    for key in _ORDER_OMITEMPTY:
        value = raw.get(key)
        if value:
            out[key] = value
    return json.loads(json.dumps(out, sort_keys=True))


def list_generation_orders(conn, user_id, canvas_id):
    # canvasId 为空则不过滤画布；created_at DESC + op_id DESC 提供稳定次排序，限 100 条。
    canvas_id = (canvas_id or "").strip()
    if canvas_id:
        rows = conn.execute("SELECT result_json FROM agent_op_records WHERE user_id = ? AND op = ? "
                            "AND payload_hash = ? ORDER BY created_at DESC, op_id DESC LIMIT 100",
                            (user_id, OP_NAME, canvas_id)).fetchall()
    else:
        rows = conn.execute("SELECT result_json FROM agent_op_records WHERE user_id = ? AND op = ? "
                            "ORDER BY created_at DESC, op_id DESC LIMIT 100",
                            (user_id, OP_NAME)).fetchall()
    orders = []
    for row in rows:
        try:
            orders.append(_project_order(json.loads(row[0])))
        except ValueError:
            continue
    return orders


def list_generation_orders_page(conn, user_id, canvas_id, status, page, page_size):
    """分页查询生成订单：按画布/状态过滤，回 {orders, page, pageSize, total}。"""
    where = "user_id = ? AND op = ?"
    params = [user_id, OP_NAME]
    if canvas_id:
        where += " AND payload_hash = ?"
        params.append(canvas_id)
    if status:
        where += " AND status = ?"
        params.append("order:" + status)
    total = conn.execute(f"SELECT COUNT(*) FROM agent_op_records WHERE {where}", params).fetchone()[0]
    rows = conn.execute(f"SELECT result_json FROM agent_op_records WHERE {where} "
                        "ORDER BY created_at DESC, op_id DESC LIMIT ? OFFSET ?",
                        params + [page_size, (page - 1) * page_size]).fetchall()
    orders = []
    for row in rows:
        try:
            orders.append(_project_order(json.loads(row[0])))
        except ValueError:
            continue
    return {"orders": orders, "page": page, "pageSize": page_size, "total": total}