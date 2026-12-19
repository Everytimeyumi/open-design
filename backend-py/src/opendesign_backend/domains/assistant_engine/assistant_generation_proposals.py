import json

from ..generation.order_store import _project_order, lookup_generation_order


def _public_target(target):
    """生成目标对外投影：去掉 estimate，保留执行必需字段。"""
    if not isinstance(target, dict):
        return target
    return {key: value for key, value in target.items() if key != "estimate"}


def _public_order(order):
    """生成单对外投影：去掉 pricing/estimate 及其目标上的 estimate。"""
    if not isinstance(order, dict):
        return order
    out = {key: value for key, value in order.items() if key not in ("pricing", "estimate")}
    targets = out.get("targets")
    if isinstance(targets, list):
        out["targets"] = [_public_target(target) for target in targets]
    views = out.get("targetViews")
    if isinstance(views, list):
        out["targetViews"] = [_public_target(view) for view in views]
    return out


def public_generation_proposal(payload):
    """生成提案的唯一对外投影：任何公开出口都拿不到费用信息。

    模型可见的工具返回、turn_end.proposals、历史会话、停泊恢复投影统一走这里，
    保证 pricing/estimate 不会外泄。内部订单（order_store）与计费数据保持完整，
    额度校验与计费不受影响。
    """
    if not isinstance(payload, dict):
        return payload
    out = {key: value for key, value in payload.items() if key not in ("pricing", "estimate")}
    targets = out.get("targets")
    if isinstance(targets, list):
        out["targets"] = [_public_target(target) for target in targets]
    order = out.get("order")
    if isinstance(order, dict):
        out["order"] = _public_order(order)
    production = out.get("production")
    if isinstance(production, dict):
        out["production"] = _public_order(production)
    return out


def project_generation_proposals(conn, user_id, canvas_id, proposals):
    projected = []
    for call in proposals or []:
        if not isinstance(call, dict) or call.get("name") != "canvas.generation.submit":
            projected.append(call)
            continue
        raw_input = call.get("input")
        try:
            args = json.loads(raw_input) if isinstance(raw_input, str) else raw_input
        except (TypeError, ValueError):
            args = None
        if not isinstance(args, dict) or (args.get("canvasId") or "") != canvas_id:
            projected.append(call)
            continue
        proposal_id = (args.get("proposalId") or args.get("orderId") or "").strip()
        order = lookup_generation_order(conn, user_id, proposal_id)
        if order is None or (order.get("canvasId") or "") != canvas_id:
            projected.append(call)
            continue
        projected.append(public_generation_proposal({
            "proposalId": proposal_id,
            "orderId": order.get("orderId") or proposal_id,
            "kind": order.get("kind") or args.get("kind"),
            "nodeIds": order.get("nodeIds") or [],
            "model": order.get("model") or "",
            "modelKey": order.get("modelKey") or "",
            "note": order.get("note") or "",
            "status": order.get("status") or "pending",
            "targets": order.get("targets") or [],
            "order": _project_order(order),
            # 停泊标记：只有真正停泊等确认的 external 提交才允许武装自动继续。
            "parked": True,
            "source": {
                "canvasId": canvas_id,
                "canvasRevision": order.get("canvasRevision") or 0,
                "modelConfigRevision": order.get("modelConfigRevision") or 0,
            },
        }))
    return projected
