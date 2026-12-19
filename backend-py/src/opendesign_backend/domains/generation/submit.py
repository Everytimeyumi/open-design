"""生成提交花钱闸门。

spend grant（assistant_turns.generation_authorization_json）只能由可信确认端点创建
（confirm_production，owner 触发）；agent 后续调用不能把未确认提案提升为授权。submit
校验 grant 存在/owner 未撤销/会话一致/targets 深比较（不一致即 production_changed）→准入任务
→标记生成单 submitted+taskIds。agent 不能自批。
"""
import json

from ..task import admission as task_admission
from .order_store import (STATUS_APPROVED, STATUS_SUBMITTED, lookup_generation_order,
                                     mark_generation_order_submitted, upsert_generation_order)
from ..operations.errors import precondition_failed
from ..projects import _tx
from ...runtime.dbutil import _db_now


def _target_execution_view(target):
    """生成目标的执行视图：只比较真正影响生成的字段。

    estimate/pricing 是内部计费数据，公开投影里已被去掉；比较时忽略它们，
    既不让前端回传的公开 targets 被误判为「超出已确认的制作方案」，
    也不放松提示词、参数与参考素材这些真正决定结果的字段的校验。
    """
    if not isinstance(target, dict):
        return None
    view = {key: value for key, value in target.items() if key not in ("estimate", "pricing")}
    return view


def _targets_match(approved, requested):
    """逐节点比较执行视图；节点集合、顺序与字段都必须一致。"""
    if len(requested) != len(approved):
        return False
    for node_id, target in approved.items():
        other = requested.get(node_id)
        if other is None:
            return False
        if _target_execution_view(target) != _target_execution_view(other):
            return False
    return True


def _turn_row(conn, user_id, turn_id, canvas_id):
    row = conn.execute("SELECT * FROM assistant_turns WHERE turn_id = ? AND user_id = ? AND canvas_id = ? LIMIT 1",
                       (turn_id, user_id, canvas_id)).fetchone()
    if row is None:
        return None
    columns = [d[0] for d in conn.execute("SELECT * FROM assistant_turns LIMIT 0").description]
    return dict(zip(columns, row))


def parked_submit_proposal_ids(conn, session_id):
    """返回该会话里停泊中的 canvas.generation.submit 提案标识集合。

    只有真正停泊等用户确认的 external 提交调用才允许武装自动继续；
    仅提出方案（propose）而没有停泊提交的回合不能产生 continuation，
    否则会出现没有上游结果可等的孤儿 continuation。
    """
    session_id = (session_id or "").strip()
    if not session_id:
        return set()
    try:
        row = conn.execute("SELECT parked_tool_calls_json FROM assistant_agent_states "
                           "WHERE session_id = ? LIMIT 1", (session_id,)).fetchone()
    except Exception:
        return set()
    if row is None or not row[0]:
        return set()
    try:
        calls = json.loads(row[0])
    except (TypeError, ValueError):
        return set()
    ids = set()
    for call in calls or []:
        if not isinstance(call, dict) or call.get("name") != "canvas.generation.submit":
            continue
        raw = call.get("input")
        try:
            args = json.loads(raw) if isinstance(raw, str) else raw
        except (TypeError, ValueError):
            args = None
        if not isinstance(args, dict):
            continue
        proposal_id = (args.get("proposalId") or args.get("orderId") or "").strip()
        if proposal_id:
            ids.add(proposal_id)
    return ids


def confirm_production(conn, user_id, turn_id, canvas_id, proposal_id):
    """可信确认端点：owner 确认提案→创建 spend grant+标记生成单 approved。"""
    order = lookup_generation_order(conn, user_id, proposal_id)
    if order is None:
        raise precondition_failed("proposal_not_found", "生成提案不存在")
    if (order.get("canvasId") or "").strip() != canvas_id or (order.get("sourceTurnId") or "").strip() != turn_id:
        raise precondition_failed("production_changed", "生成提案不属于当前画布或轮次")
    source = _turn_row(conn, user_id, turn_id, canvas_id)
    if source is None:
        raise precondition_failed("turn_not_found", "轮次不存在")
    session_id = source["durable_session_id"]
    grant = {"sourceTurnId": turn_id, "canvasId": canvas_id, "sessionId": session_id,
             "proposalId": proposal_id, "targets": order.get("targets") or []}
    with _tx(conn):
        conn.execute("UPDATE assistant_turns SET generation_authorization_json = ?, updated_at = ? "
                     "WHERE turn_id = ? AND user_id = ? AND canvas_id = ?",
                     (json.dumps(grant, ensure_ascii=False), _db_now(), turn_id, user_id, canvas_id))
    order["status"] = STATUS_APPROVED
    order["approvedBy"] = "owner"
    order["approvedAt"] = _db_now()
    upsert_generation_order(conn, user_id, order)
    return order


def _split_model_key(value):
    trimmed = (value or "").strip()
    idx = trimmed.find("::")
    if idx >= 0:
        return trimmed[:idx].strip(), trimmed[idx + 2:].strip()
    return "", trimmed


def _assistant_generation_config(data_dir, target):
    # 读本地模型配置渠道→baseUrl/apiKey/apiFormat/interfaceType/
    # credentialRef+model+profile protocol/capabilityConfig+参数映射+count 默认。
    # 官方算力通道已下线：这里只直连用户自己的渠道，不写 config.channelId，
    # 否则会被判成系统渠道而走系统渠道表重建。
    from ..assistant import provider as assistant_provider
    from ..operations.errors import precondition_failed as _pf
    snapshot = assistant_provider.assistant_config(data_dir)
    channel_id, model_id = _split_model_key(target.get("modelKey") or "")
    config = {}
    found = False
    for channel in snapshot.get("channels") or []:
        if channel.get("id") == channel_id:
            found = True
            config["baseUrl"] = channel.get("baseUrl") or ""
            config["apiKey"] = channel.get("apiKey") or ""
            config["apiFormat"] = channel.get("apiFormat") or ""
            config["interfaceType"] = channel.get("interfaceType") or ""
            if channel.get("credentialRef"):
                config["credentialRef"] = channel["credentialRef"]
            break
    if not found:
        raise _pf("generation_model_unavailable", "制作模型已不可用")
    config["model"] = model_id
    for channel in snapshot.get("channels") or []:
        if channel.get("id") != channel_id:
            continue
        for profile in channel.get("modelProfiles") or []:
            if profile.get("model") == model_id and profile.get("enabled", True):
                if profile.get("protocol"):
                    config["interfaceType"] = profile["protocol"]
                if profile.get("capabilityConfig") is not None:
                    config["capabilityConfig"] = profile["capabilityConfig"]
                break
        break
    for key, value in (target.get("parameters") or {}).items():
        if key in ("videoStartFrameNodeId", "videoEndFrameNodeId", "videoMiddleFrameNodeId"):
            continue
        mapped = {"seconds": "videoSeconds", "generateAudio": "videoGenerateAudio", "watermark": "videoWatermark"}.get(key, key)
        config[mapped] = value
    if not str(config.get("count") or "").strip():
        config["count"] = "1"
    return config


def _production_operation_id(proposal_id, node_id):
    return f"proposal:{proposal_id}:{node_id}"


def _ensure_production_continuation(conn, user_id, turn_id, canvas_id, session_id, order, task_ids):
    from ..assistant import continuations as assistant_continuations
    proposal_id = order["proposalId"]
    view = assistant_continuations.arm_continuation(conn, user_id, {
        "canvasId": canvas_id, "sessionId": session_id, "sourceTurnId": turn_id,
        "proposalId": proposal_id, "kind": order.get("kind"),
        "nodeIds": order.get("nodeIds") or [],
    })
    if order.get("continuationId") and order["continuationId"] != view["id"]:
        raise precondition_failed("production_changed", "生成提案的自动继续标识不一致")
    if view["state"] == "waiting":
        if set(view["taskIds"]) != set(task_ids):
            assistant_continuations.attach_task_ids(conn, user_id, view["id"], task_ids)
        for target in order.get("targets") or []:
            node_id = target.get("nodeId")
            assistant_continuations.register_manifest(conn, user_id, view["id"], {
                "sourceNodeId": node_id,
                "submissions": [{"operationId": _production_operation_id(proposal_id, node_id),
                                 "outputNodeIds": [node_id]}],
            })
    return view["id"]


def submit_generation(conn, user_id, turn_id, canvas_id, targets, config_resolver=None, data_dir=None):
    source = _turn_row(conn, user_id, turn_id, canvas_id)
    if source is None:
        raise precondition_failed("turn_not_found", "轮次不存在")
    try:
        plan = json.loads(source["generation_authorization_json"]) if source["generation_authorization_json"] else {}
    except ValueError:
        plan = {}
    if not plan.get("sourceTurnId"):
        raise precondition_failed("production_authorization_required", "请先在确认卡片中确认本次制作方案")
    owner = _turn_row(conn, user_id, plan["sourceTurnId"], canvas_id)
    if owner is None:
        raise precondition_failed("production_revoked", "本次制作授权已停止")
    if (owner["undone"] or owner["continuation_invalidated"]
            or owner["durable_session_id"] != source["durable_session_id"]
            or plan.get("canvasId") != canvas_id
            or plan.get("sessionId") != source["durable_session_id"]
            or owner["generation_authorization_json"] != source["generation_authorization_json"]):
        raise precondition_failed("production_revoked", "本次制作授权已停止")
    order = lookup_generation_order(conn, user_id, plan["proposalId"])
    approved = {t.get("nodeId"): t for t in plan.get("targets") or []}
    requested = {t.get("nodeId"): t for t in targets}
    if len(requested) != len(targets) or set(requested) != set(approved) \
            or not _targets_match(approved, requested):
        raise precondition_failed("production_changed", "素材或参数超出已确认的制作方案，请重新确认")
    task_ids = []
    for node_id in order.get("nodeIds") or []:
        target = approved[node_id]
        kind = target.get("kind") or "image"
        task_type = "canvas_" + kind
        config = _assistant_generation_config(data_dir, target)
        operation_id = _production_operation_id(plan["proposalId"], target.get("nodeId"))
        metadata = {"nodeId": target.get("nodeId"), "sourceNodeId": target.get("nodeId"),
                    "outputNodeIds": [target.get("nodeId")], "source": "assistant-production",
                    "clientOperationId": operation_id}
        metadata.update(target.get("metadata") or {})
        metadata.update({"nodeId": target.get("nodeId"), "sourceNodeId": target.get("nodeId"),
                         "outputNodeIds": [target.get("nodeId")], "clientOperationId": operation_id})
        input_ = {"mode": kind, "prompt": target.get("prompt") or "", "config": config, "metadata": metadata}
        summary = task_admission.admit(conn, user_id, {
            "type": task_type, "prompt": target.get("prompt") or "", "projectId": canvas_id,
            "provider": "managed", "model": target.get("modelKey") or "",
            "input": input_}, data_dir)
        task_ids.append(summary["id"])
    if order is not None:
        order = mark_generation_order_submitted(conn, user_id, plan["proposalId"], task_ids, approved_by="owner")
    return {"taskIds": task_ids, "orderId": plan["proposalId"], "order": order}


def confirm_and_submit_production(conn, user_id, turn_id, canvas_id, proposal_id, targets,
                                  kind, node_ids, session_id="", continue_plan=False, data_dir=None):
    from ..operations.errors import invalid_arg
    order = lookup_generation_order(conn, user_id, proposal_id)
    if order is None:
        raise precondition_failed("proposal_not_found", "生成提案不存在")
    if (order.get("canvasId") or "").strip() != canvas_id or (order.get("sourceTurnId") or "").strip() != turn_id:
        raise precondition_failed("production_changed", "生成提案不属于当前画布或轮次")
    requested_nodes = [node_id for node_id in (node_ids or []) if (node_id or "").strip()]
    if len(requested_nodes) != len(set(requested_nodes)) \
            or set(requested_nodes) != set(order.get("nodeIds") or []) \
            or (kind or "").strip() != (order.get("kind") or "").strip():
        raise precondition_failed("production_changed", "生成提案范围已变化，请重新确认")
    approved = {target.get("nodeId"): target for target in order.get("targets") or []}
    requested = {target.get("nodeId"): target for target in targets}
    if len(requested) != len(targets) or set(requested) != set(approved) \
            or not _targets_match(approved, requested):
        raise precondition_failed("production_changed", "素材或参数超出已确认的制作方案，请重新确认")
    if continue_plan and not (session_id or "").strip():
        raise invalid_arg("invalid_argument", "自动继续需要当前会话")
    source = _turn_row(conn, user_id, turn_id, canvas_id)
    if source is None:
        raise precondition_failed("turn_not_found", "轮次不存在")
    if continue_plan and source["durable_session_id"] != session_id:
        raise precondition_failed("production_changed", "生成提案不属于当前会话")
    if continue_plan:
        # 交叉校验：本回合必须有停泊中的 canvas.generation.submit 才有可等的外部结果。
        # 自定义助手/团队领导只提出方案（propose），没有停泊提交，一律不武装 continuation。
        if proposal_id not in parked_submit_proposal_ids(conn, source["durable_session_id"]):
            continue_plan = False
    if order.get("status") == STATUS_SUBMITTED and continue_plan \
            and (order.get("continuationId") or "") \
            and (order.get("sessionId") or source["durable_session_id"]) != session_id:
        raise precondition_failed("production_changed", "生成提案不属于当前会话")
    with _tx(conn):
        if order.get("status") == STATUS_SUBMITTED:
            outcome = {"taskIds": list(order.get("taskIds") or []), "orderId": proposal_id, "order": order}
        else:
            confirm_production(conn, user_id, turn_id, canvas_id, proposal_id)
            outcome = submit_generation(conn, user_id, turn_id, canvas_id, targets, data_dir=data_dir)
        if continue_plan:
            continuation_id = _ensure_production_continuation(
                conn, user_id, turn_id, canvas_id, session_id, outcome["order"], outcome["taskIds"])
            outcome["order"] = mark_generation_order_submitted(
                conn, user_id, proposal_id, outcome["taskIds"], continuation_id=continuation_id,
                approved_by="owner")
            outcome["continuationId"] = continuation_id
        else:
            outcome["continuationId"] = outcome["order"].get("continuationId") or ""
        outcome["order"] = lookup_generation_order(conn, user_id, proposal_id)
    return outcome


def _submitted_order_response(order):
    return {"canvasId": order.get("canvasId") or "", "orderId": order.get("orderId") or "",
            "proposalId": order.get("proposalId") or "", "status": order.get("status") or "",
            "taskIds": order.get("taskIds") or [], "nodeIds": order.get("nodeIds") or [],
            "continuationId": order.get("continuationId") or "", "order": order}


def approve_order(conn, user_id, proposal_id, approved_by="owner", data_dir=None):
    """批准生成单。

    submitted→原回执（不重复扣费）；assistant 来源（sourceTurnId 非空）→提案可运行前置门
    + confirm_production + submit_generation（spend-grant 制作路径）；外部来源→只设 approved
    （外部生成准入路径未实现，已标记）。
    """
    from .order_store import approve_generation_order
    from ..operations.errors import conflict, not_found
    proposal_id = (proposal_id or "").strip()
    order = lookup_generation_order(conn, user_id, proposal_id)
    if order is None:
        raise not_found("generation_order_not_found", "生成单不存在: " + proposal_id)
    if order.get("status") == STATUS_SUBMITTED:
        return _submitted_order_response(order)
    source_turn_id = (order.get("sourceTurnId") or "").strip()
    if source_turn_id:
        canvas_id = (order.get("canvasId") or "").strip()
        row = _turn_row(conn, user_id, source_turn_id, canvas_id)
        if row is None:
            raise not_found("turn_not_found", "轮次不存在")
        if row["undone"]:
            raise conflict("turn_undone", "这一轮已撤销，不会生成。")
        if row["continuation_invalidated"]:
            raise conflict("continuation_intent_changed", "暂不能自动继续，请查看本次生成或手动继续")
        confirm_production(conn, user_id, source_turn_id, canvas_id, proposal_id)
        targets = order.get("targets") or []
        return submit_generation(conn, user_id, source_turn_id, canvas_id, targets, data_dir=data_dir)
    approved = approve_generation_order(conn, user_id, proposal_id, approved_by)
    return _submitted_order_response(approved)

def op_canvas_generation_submit(ctx, params, data_dir=None):
    """ops 生成提交：凭已批准生成单执行并走任务准入；未批准拒绝（agent 不能自批），
    节点范围须整单一致。"""
    from ..operations.errors import invalid_arg, permission_denied
    try:
        args = json.loads(params) if params else {}
    except ValueError:
        raise invalid_arg("invalid_params", "参数必须是 JSON 对象")
    canvas_id = (args.get("canvasId") or "").strip()
    proposal_id = (args.get("proposalId") or "").strip() or (args.get("orderId") or "").strip()
    node_ids = args.get("nodeIds") or []
    if not canvas_id or not (1 <= len(node_ids) <= 8):
        raise invalid_arg("invalid_batch", "canvasId 和 1 至 8 个 nodeIds 必填")
    order = lookup_generation_order(conn_of(ctx), ctx.user_id, proposal_id)
    if order is None or (order.get("canvasId") or "") != canvas_id:
        raise not_found("generation_order_not_found", "生成单不存在")
    if order.get("status") == STATUS_SUBMITTED:
        return _submitted_order_response(order)
    if order.get("status") != STATUS_APPROVED:
        raise permission_denied("generation_approval_required",
                                "当前凭据设为「每次问我」，请先在 OpenDesign 界面确认或运行 opendesign approve "
                                + (proposal_id or "<proposalId>") + " 批准生成单；Agent 自身凭据不能自批")
    if set(node_ids) != set(order.get("nodeIds") or []):
        raise invalid_arg("generation_scope_mismatch", "原地重做必须覆盖整张生成单的节点；请只为要重做的节点提出新生成单")
    source_turn = (order.get("sourceTurnId") or "").strip()
    targets = order.get("targets") or []
    return submit_generation(conn_of(ctx), ctx.user_id, source_turn, canvas_id, targets, data_dir=data_dir)


def conn_of(ctx):
    return ctx.domain.conn


def register_generation_submit_op(registry, data_dir=None):
    from ..operations.registry import Op
    registry.register(Op(id="canvas.generation.submit", summary="凭已批准生成单执行画布生成",
                         scope="canvas", assistant_canvas=True, replay_safe=True, submits_generation=True,
                         params=b'{"type":"object","properties":{"canvasId":{"type":"string"},"proposalId":{"type":"string"},"orderId":{"type":"string"},"nodeIds":{"type":"array","minItems":1,"maxItems":8,"items":{"type":"string"}},"kind":{"type":"string"},"expectedRevision":{"type":"integer"},"expectedModelConfigRevision":{"type":"integer"}},"required":["canvasId","nodeIds"]}',
                         handler=lambda ctx, params: op_canvas_generation_submit(ctx, params, data_dir)))
