"""ops external-writes undo。

本地撤销：找外部写入记录 → 已撤销冲突 → 读当前画布 → canvas.create 删画布 / 否则还原快照（同版本直接还原，
高版本外科还原未再改动的节点/连线）→ CAS 提交 → 记录置 write:undone。无上游、无扣费。
"""
import json
from datetime import datetime, timezone

from ..canvas import document_commit as canvas_document_commit

from ..canvas import projects as canvas_projects
from ..operations.errors import (conflict, internal_error, invalid_arg, not_found,
                                permission_denied, precondition_failed)
from .misc import _is_external_write, _public_write_view
from ..operations import OperationError


def _op_record_id(op_id):
    return "external-write:" + (op_id or "").strip()


def _revision(doc):
    v = doc.get("revision")
    if isinstance(v, bool):
        return 0
    if isinstance(v, (int, float)):
        return int(v)
    return 0


def _nodes(doc):
    n = doc.get("nodes")
    return n if isinstance(n, list) else []


def _edges(doc):
    e = doc.get("connections")
    return e if isinstance(e, list) else []


def _index(items):
    out = {}
    for raw in items:
        if isinstance(raw, dict) and raw.get("id"):
            out[raw["id"]] = raw
    return out


def _find_write(conn, user_id, canvas_id, op_id, required_client):
    op_id = (op_id or "").strip()
    canvas_id = (canvas_id or "").strip()
    if op_id and op_id != "latest":
        # 指定 id 时只按 external-write:<id> 主键取记录，
        # 不做 IsExternal/canvasId 过滤；归属校验只在客户端限制（注册表外部客户端路径）里做。
        row = conn.execute("SELECT result_json FROM agent_op_records WHERE user_id=? AND op_id=? LIMIT 1",
                           (user_id, _op_record_id(op_id))).fetchone()
        if row is None:
            raise not_found("external_write_not_found", "未找到对应的外部写入记录")
        try:
            write = json.loads(row[0])
        except ValueError:
            raise internal_error("operation_failed", "外部写入记录损坏")
        if not isinstance(write, dict):
            raise not_found("external_write_not_found", "未找到对应的外部写入记录")
        if required_client and (write.get("clientId") or "").strip() != required_client:
            raise permission_denied("permission_denied", "外部客户端只能撤销自己发起的写入")
        return write
    if not canvas_id:
        raise invalid_arg("invalid_params", "需要指定 opId 或 canvasId")
    query = ("SELECT result_json FROM agent_op_records WHERE user_id=? AND op='canvas.external.write' "
             "AND payload_hash=? AND status='write:active'")
    params = [user_id, canvas_id]
    if required_client:
        query += " AND client_id=?"
        params.append(required_client)
    query += " ORDER BY created_at DESC LIMIT 50"
    for row in conn.execute(query, params).fetchall():
        try:
            write = json.loads(row[0])
        except ValueError:
            continue
        if isinstance(write, dict) and _is_external_write(write) and not write.get("undone"):
            return write
    raise not_found("external_write_not_found", "当前画布没有可撤销的外部写入")


def _can_surgical(write, before_doc, after_doc, current_doc):
    after_nodes, current_nodes, before_nodes = _index(_nodes(after_doc)), _index(_nodes(current_doc)), _index(_nodes(before_doc))
    for nid in write.get("createdNodeIds") or []:
        if after_nodes.get(nid) != current_nodes.get(nid):
            return False
    for nid in write.get("updatedNodeIds") or []:
        if before_nodes.get(nid) is None or after_nodes.get(nid) != current_nodes.get(nid):
            return False
    for nid in write.get("deletedNodeIds") or []:
        if before_nodes.get(nid) is None or current_nodes.get(nid) is not None:
            return False
    after_edges, current_edges, before_edges = _index(_edges(after_doc)), _index(_edges(current_doc)), _index(_edges(before_doc))
    for eid in write.get("createdEdgeIds") or []:
        if after_edges.get(eid) != current_edges.get(eid):
            return False
    for eid in write.get("deletedEdgeIds") or []:
        if before_edges.get(eid) is None or current_edges.get(eid) is not None:
            return False
    return True


def _apply_surgical(write, before_doc, current_doc, current_rev):
    before_nodes = _index(_nodes(before_doc))
    created = set(write.get("createdNodeIds") or [])
    updated = set(write.get("updatedNodeIds") or [])
    next_nodes = []
    for raw in _nodes(current_doc):
        if not isinstance(raw, dict):
            next_nodes.append(raw)
            continue
        nid = raw.get("id")
        if nid in created:
            continue
        if nid in updated and before_nodes.get(nid) is not None:
            next_nodes.append(before_nodes[nid])
            continue
        next_nodes.append(raw)
    for nid in write.get("deletedNodeIds") or []:
        if before_nodes.get(nid) is not None:
            next_nodes.append(before_nodes[nid])
    current_doc["nodes"] = next_nodes
    created_edges = set(write.get("createdEdgeIds") or [])
    before_edges = _index(_edges(before_doc))
    next_edges = []
    for raw in _edges(current_doc):
        if isinstance(raw, dict) and raw.get("id") in created_edges:
            continue
        next_edges.append(raw)
    for eid in write.get("deletedEdgeIds") or []:
        if before_edges.get(eid) is not None:
            next_edges.append(before_edges[eid])
    current_doc["connections"] = next_edges
    current_doc["id"] = write["canvasId"]
    current_doc["revision"] = current_rev
    return current_doc


def _build_restored(write, current_doc, current_rev):
    before_raw = write.get("beforeDocument")
    if not before_raw:
        raise precondition_failed("missing_undo_snapshot", "该次写入缺少撤销快照")
    before_doc = json.loads(before_raw) if isinstance(before_raw, str) else before_raw
    rev_after = write.get("revisionAfter") or 0
    if current_rev == rev_after:
        before_doc["id"] = write["canvasId"]
        before_doc["revision"] = current_rev
        return before_doc
    if current_rev < rev_after or write.get("documentUpdated") or write.get("timelineUpdated") or not write.get("afterDocument"):
        raise conflict("canvas_changed_since_write", "画布在该次外部写入后又被修改，已停止覆盖",
                       {"currentRevision": current_rev, "writeRevision": rev_after})
    after_raw = write["afterDocument"]
    after_doc = json.loads(after_raw) if isinstance(after_raw, str) else after_raw
    if not _can_surgical(write, before_doc, after_doc, current_doc):
        raise conflict("canvas_changed_since_write", "画布在该次外部写入后又修改了相关节点，已停止覆盖",
                       {"currentRevision": current_rev, "writeRevision": rev_after})
    return _apply_surgical(write, before_doc, current_doc, current_rev)


def _upsert_write(conn, user_id, write):
    status = "write:undone" if write.get("undone") else "write:active"
    encoded = json.dumps(write, ensure_ascii=False)
    conn.execute("UPDATE agent_op_records SET payload_hash=?, status=?, result_json=?, caller_kind=?, "
                 "client_id=?, client_label=?, updated_at=? WHERE user_id=? AND op_id=?",
                 ((write.get("canvasId") or "").strip(), status, encoded, write.get("callerKind") or "",
                  write.get("clientId") or "", write.get("clientLabel") or "", write.get("updatedAt") or "",
                  user_id, _op_record_id(write.get("opId"))))


def _now_rfc3339():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def undo_external_canvas_write(conn, user_id, canvas_id, op_id, required_client=""):
    write = _find_write(conn, user_id, canvas_id, op_id, required_client)
    if write.get("undone"):
        raise conflict("already_undone", "这次外部改动已经撤销过了",
                       {"opId": write.get("opId"), "undoneRevision": write.get("undoneRevision")})
    try:
        current_doc = canvas_projects.get_canvas_project(conn, user_id, write["canvasId"])
    except Exception as e:
        raise not_found("not_found", "资源不存在")
    if current_doc is None:
        raise not_found("not_found", "资源不存在")
    current_rev = _revision(current_doc)
    rev_after = write.get("revisionAfter") or 0
    if write.get("op") == "canvas.create":
        created_match = True
        after_raw = write.get("afterDocument")
        if after_raw:
            after_doc = json.loads(after_raw) if isinstance(after_raw, str) else after_raw
            created_match = after_doc == current_doc
        if current_rev != rev_after or not created_match:
            raise conflict("canvas_changed_since_write", "画布在该次外部创建后又被修改，已停止删除",
                           {"currentRevision": current_rev, "writeRevision": rev_after})
        canvas_projects.delete_canvas_project(conn, user_id, write["canvasId"])
        write["undone"] = True
        write["undoneRevision"] = 0
        write["updatedAt"] = _now_rfc3339()
        _upsert_write(conn, user_id, write)
        conn.commit()
        return _result(write, 0, [])
    restored = _build_restored(write, current_doc, current_rev)
    summary = canvas_document_commit.commit_canvas_document(conn, user_id, write["canvasId"], current_rev, restored)
    write["undone"] = True
    write["undoneRevision"] = summary["revision"]
    write["updatedAt"] = _now_rfc3339()
    _upsert_write(conn, user_id, write)
    conn.commit()
    return _result(write, summary["revision"], write.get("changedNodeIds"))


def _result(write, revision, restored_ids):
    out = {"canvasId": write["canvasId"], "opId": write["opId"], "clientLabel": write.get("clientLabel") or "",
           "revision": revision, "restoredNodeIds": restored_ids, "undone": True, "write": _public_write_view(write)}
    if write.get("clientId"):
        out["clientId"] = write["clientId"]
    return out

# ── 注册表形态 op──────

_UNDO_MAX_BYTES = 1 << 20


def _undo_decode(params):
    if len(params or b"") > _UNDO_MAX_BYTES:
        raise invalid_arg("invalid_params", "参数过大")
    try:
        args = json.loads(params) if params else {}
    except ValueError:
        raise invalid_arg("invalid_params", "参数必须是 JSON 对象")
    if not isinstance(args, dict):
        raise invalid_arg("invalid_params", "参数必须是 JSON 对象")
    for key in args:
        if key not in ("canvasId", "writeOpId"):
            # 未知字段要带上字段名 details.field，按参数无效拒绝。
            err = invalid_arg("unknown_field", "参数包含未知字段: " + str(key))
            err.details = {"field": key}
            raise err
    canvas_id = args.get("canvasId")
    if canvas_id is not None and not isinstance(canvas_id, str):
        raise invalid_arg("invalid_params", "参数类型不正确: 字段 canvasId")
    write_op_id = args.get("writeOpId")
    if write_op_id is not None and not isinstance(write_op_id, str):
        raise invalid_arg("invalid_params", "参数类型不正确: 字段 writeOpId")
    return (canvas_id or "").strip(), (write_op_id or "").strip()


def op_canvas_external_write_undo(ctx, params):
    canvas_id, write_op_id = _undo_decode(params)
    if not write_op_id:
        raise invalid_arg("invalid_params", "writeOpId 必填；可用 canvas.external.write.list 查询")
    caller = ctx.caller
    restrict = ""
    if caller is not None and caller.kind == "external":
        restrict = (caller.client_id or "").strip()
        if not restrict:
            raise permission_denied("permission_denied", "外部客户端缺少客户端标识，不能撤销画布写入")
    result = undo_external_canvas_write(ctx.domain.conn, ctx.user_id, canvas_id, write_op_id,
                                        required_client=restrict)
    # 收尾统一补顶层 revision。
    result["revision"] = result.get("revision") or 0
    return result


def register_external_write_undo_op(registry):
    from ..operations.registry import Op
    registry.register(Op(id="canvas.external.write.undo",
                         summary="撤销一次外部写入。外部客户端只能撤销自己发起的改动；画布在那次改动后又被修改时拒绝撤销并说明原因",
                         scope="canvas", external_only=True, replay_safe=True,
                         params=b'{"type":"object","additionalProperties":false,"properties":{"canvasId":{"type":"string","description":"\xe6\x94\xb9\xe5\x8a\xa8\xe6\x89\x80\xe5\x9c\xa8\xe7\x9a\x84\xe7\x94\xbb\xe5\xb8\x83\xef\xbc\x9b\xe7\x9c\x81\xe7\x95\xa5\xe6\x97\xb6\xe6\x8c\x89\xe5\x86\x99\xe5\x85\xa5\xe8\xae\xb0\xe5\xbd\x95\xe6\x9f\xa5\xe6\x89\xbe"},"writeOpId":{"type":"string","description":"\xe8\xa6\x81\xe6\x92\xa4\xe9\x94\x80\xe7\x9a\x84\xe5\xa4\x96\xe9\x83\xa8\xe5\x86\x99\xe5\x85\xa5 ID\xef\xbc\x9b\xe5\xa1\xab latest \xe8\xa1\xa8\xe7\xa4\xba\xe8\xaf\xa5\xe7\x94\xbb\xe5\xb8\x83\xe6\x9c\x80\xe8\xbf\x91\xe4\xb8\x80\xe6\xac\xa1\xe5\x8f\xaf\xe6\x92\xa4\xe9\x94\x80\xe7\x9a\x84\xe5\xa4\x96\xe9\x83\xa8\xe5\x86\x99\xe5\x85\xa5"}},"required":["writeOpId"]}',
                         handler=op_canvas_external_write_undo))