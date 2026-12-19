"""asset 只读 ops：agent 列素材库。

asset.list：op args(page/pageSize/query/kind/category/favorite/recent/project/generated)
→assets_page query dict（query→q，bool→flag）→分页素材+facet 计数。
"""
from . import assets
from .canvas.ops_read import _decode, _map_domain_error, sanitize_for_client
from .operations.errors import invalid_arg, not_found
from .operations.registry import Op
from ..kernel.errors import AppError


def _flag(value):
    return "true" if value else "false"


def op_asset_list(ctx, params):
    args = _decode(params)
    query = {"page": str(args.get("page") or 1), "pageSize": str(args.get("pageSize") or 40)}
    if args.get("query"):
        query["q"] = args["query"]
    for key in ("kind", "category", "project"):
        if args.get(key):
            query[key] = args[key]
    for key in ("favorite", "recent", "generated"):
        if args.get(key):
            query[key] = _flag(args[key])
    result = assets.assets_page(ctx.domain.conn, ctx.user_id, query)
    return sanitize_for_client(result)


def register_asset_ops(registry):
    import json
    schema = json.dumps({"type": "object", "properties": {
        "page": {"type": "integer"}, "pageSize": {"type": "integer"}, "query": {"type": "string"},
        "kind": {"type": "string"}, "category": {"type": "string"}, "favorite": {"type": "boolean"},
        "recent": {"type": "boolean"}, "project": {"type": "string"}, "generated": {"type": "boolean"}}}).encode()
    registry.register(Op(id="asset.list", summary="列出素材库中的素材", read_only=True,
                         scope="workspace_read", params=schema, handler=op_asset_list))
    get_schema = json.dumps({"type": "object", "properties": {"assetId": {"type": "string"}},
                             "required": ["assetId"]}).encode()
    registry.register(Op(id="asset.get", summary="按 ID 读取单个素材", read_only=True,
                         scope="workspace_read", assistant_canvas=True, params=get_schema,
                         handler=op_asset_get))


def op_asset_get(ctx, params):
    args = _decode(params)
    asset_id = (args.get("assetId") or "").strip()
    if not asset_id:
        raise invalid_arg("invalid_params", "assetId 必填")
    try:
        asset = assets.asset_detail(ctx.domain.conn, ctx.user_id, asset_id)
    except AppError as e:
        if e.status == 404:
            raise not_found("not_found", "资源不存在")
        raise _map_domain_error(e)
    return sanitize_for_client({"assetId": asset_id, "asset": asset})