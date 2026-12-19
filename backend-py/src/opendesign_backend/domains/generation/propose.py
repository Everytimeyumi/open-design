"""生成提案 op。

冻结生成单：校验节点归属/kind/批量(1-8)→逐节点解析模型(节点显式优先全局默认，kind
冲突/混模拒绝)→冻结 targets(prompt/parameters/referenceNodeIds)→记录内部估算→
非只读调用方记录 pending 生成单。agent 不能自批；真正生成由用户确认后 submit。
对外投影（assistant_generation_proposals.public_generation_proposal）会去掉费用字段。
"""
import secrets

from .. import pricing

from ..generation import model as generation_model
from ..canvas.ops_read import _decode, _map_domain_error
from .order_store import STATUS_PENDING, upsert_generation_order
from ..operations.errors import invalid_arg, precondition_failed
from ..operations.identity import CALLER_ASSISTANT
from ..operations.registry import Op
from ...runtime.dbutil import _db_now

_PARAM_KEYS = ("size", "quality", "count", "transparentBackground", "seconds", "vquality",
               "generateAudio", "watermark", "audioVoice", "audioFormat", "audioSpeed",
               "audioPitch", "audioVolume", "audioInstructions", "audioLyrics", "audioDuration",
               "videoStartFrameNodeId",
               "videoEndFrameNodeId", "videoMiddleFrameNodeId")


def _node_map(doc):
    return {n["id"]: n for n in doc.get("nodes") or [] if isinstance(n, dict) and n.get("id")}


def _node_prompt(node):
    meta = node.get("metadata") or {}
    return (meta.get("composerContent") or meta.get("prompt") or node.get("prompt") or "")


def _node_params(node):
    meta = node.get("metadata") or {}
    params = {}
    for key in _PARAM_KEYS:
        if key in meta and meta[key] is not None and str(meta[key]) != "":
            params[key] = str(meta[key])
    return params


def _reference_ids(doc, node_id):
    refs = []
    for edge in doc.get("connections") or []:
        if isinstance(edge, dict) and edge.get("toNodeId") == node_id:
            frm = edge.get("fromNodeId")
            if frm and frm not in refs:
                refs.append(frm)
    return refs


def _node_selected_model(node):
    meta = node.get("metadata") or {}
    return meta.get("model") or meta.get("modelKey") or node.get("model") or ""


def propose_generation(conn, user_id, canvas_id, args, snapshot, pricing_resolver,
                       caller_kind="manual", caller_read_only=False, turn_id=""):
    canvas_id = (canvas_id or "").strip()
    if not canvas_id:
        raise invalid_arg("invalid_params", "canvasId 必填")
    kind = args.get("kind")
    if kind not in ("image", "video", "audio"):
        raise invalid_arg("invalid_kind", "kind 只能是 image、video 或 audio")
    node_ids = args.get("nodeIds") or []
    if not isinstance(node_ids, list) or len(node_ids) == 0 or len(node_ids) > 8:
        raise invalid_arg("invalid_batch", "nodeIds 必须是 1..8 项的数组")
    from ..canvas.ops_read import CanvasDomain
    domain = CanvasDomain(conn)
    try:
        doc = domain.user_canvas_project(user_id, canvas_id)
    except Exception as err:
        raise _map_domain_error(err)
    owned = _node_map(doc)
    seen, deduped = set(), []
    for nid in node_ids:
        if nid not in owned:
            raise invalid_arg("node_not_in_canvas", "节点不属于当前画布: " + str(nid))
        if nid not in seen:
            seen.add(nid)
            deduped.append(nid)
    resolved = None
    for nid in deduped:
        choice = generation_model.resolve_assistant_generation_model(snapshot, kind, _node_selected_model(owned[nid]))
        if choice.get("kindMismatch"):
            raise invalid_arg("generation_model_kind_mismatch", "这个节点当前的模型不能用来生成" + kind)
        if not choice.get("display") or not choice.get("modelKey"):
            if _node_selected_model(owned[nid]):
                raise precondition_failed("generation_model_unavailable", "当前节点的模型暂不可用，请重新选择模型后再生成")
            raise precondition_failed("generation_model_not_configured", "还没有设置默认的" + kind + "模型")
        if resolved is None:
            resolved = choice
        elif choice["modelKey"] != resolved["modelKey"]:
            raise invalid_arg("mixed_generation_models", "这些节点当前选用了不同的模型，请按模型分开提出生成")
    pricing_table = pricing_resolver(resolved["modelKey"]) if pricing_resolver else None
    model_pricing = pricing_table  # 目录行价格表（propose 回执 pricing 字段）
    targets, estimates = [], []
    for nid in deduped:
        node = owned[nid]
        params = _node_params(node)
        refs = _reference_ids(doc, nid)
        target = {"nodeId": nid, "title": node.get("title") or "", "kind": kind,
                  "model": resolved["display"], "modelKey": resolved["modelKey"],
                  "prompt": _node_prompt(node), "parameters": params, "referenceNodeIds": refs}
        estimate_target = {"modelKey": resolved["modelKey"], "kind": kind, "parameters": params,
                           "referenceImages": len(refs), "text": _node_prompt(node)}
        try:
            estimate_target["count"] = int(params.get("count") or 0)
        except ValueError:
            estimate_target["count"] = 0
        est = pricing.quote(pricing_table, estimate_target)
        target["estimate"] = est
        targets.append(target)
        estimates.append(est)
    proposal_id = "prop-" + secrets.token_hex(12)
    now = _db_now()
    result = {"proposalId": proposal_id, "orderId": proposal_id, "kind": kind, "nodeIds": deduped,
              "model": resolved["display"], "modelKey": resolved["modelKey"], "pricing": model_pricing,
              "estimate": pricing.summarize(estimates), "approvalMode": "ask" if caller_kind == CALLER_ASSISTANT else "caller",
              "status": STATUS_PENDING, "note": (args.get("note") or "").strip(), "targets": targets,
              "source": {"canvasId": canvas_id, "canvasRevision": doc.get("revision"),
                         "modelConfigRevision": snapshot.get("revision", 0)}}
    if not caller_read_only:
        order = {"orderId": proposal_id, "proposalId": proposal_id, "canvasId": canvas_id,
                 "canvasRevision": doc.get("revision") or 0, "modelConfigRevision": snapshot.get("revision", 0),
                 "callerKind": caller_kind, "approvalMode": result["approvalMode"], "status": STATUS_PENDING,
                 "kind": kind, "model": resolved["display"], "modelKey": resolved["modelKey"],
                 "pricing": model_pricing, "note": result["note"], "nodeIds": deduped,
                 "targets": targets, "sourceTurnId": (turn_id or "").strip(), "createdAt": now, "updatedAt": now}
        upsert_generation_order(conn, user_id, order)
        result["order"] = order
    return result


def make_propose_handler(snapshot_getter, pricing_resolver):
    def handler(ctx, params):
        args = _decode(params)
        return propose_generation(ctx.domain.conn, ctx.user_id, args.get("canvasId"), args,
                                  snapshot_getter(), pricing_resolver,
                                  caller_kind=ctx.caller.kind if ctx.caller else "manual",
                                  caller_read_only=ctx.caller.read_only if ctx.caller else False,
                                  turn_id=ctx.turn_id)
    return handler


def register_generation_propose_op(registry, snapshot_getter, pricing_resolver):
    import json
    schema = json.dumps({"type": "object", "properties": {
        "canvasId": {"type": "string"},
        "nodeIds": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 8},
        "kind": {"type": "string", "enum": ["image", "video", "audio"]},
        "note": {"type": "string"}}, "required": ["canvasId", "nodeIds", "kind"]}).encode()
    registry.register(Op(id="canvas.generation.propose", summary="按节点已保存参数冻结生成单",
                         read_only=True, scope="canvas", assistant_canvas=True, assistant_proposal=True,
                         params=schema, handler=make_propose_handler(snapshot_getter, pricing_resolver)))