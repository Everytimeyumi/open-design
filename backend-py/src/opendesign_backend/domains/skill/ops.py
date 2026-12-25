"""skill 读 ops。agent 列已安装技能。

skill.catalog：added_skills→{pin:{skillId},name,description}→按 id/q 过滤→offset/
limit 分页→截断描述→{skills,total,offset,limit}。skill.get/file 正文读取随 B11。
"""
from .. import skills
from ..canvas.ops_read import _decode
from ..operations.errors import invalid_arg
from ..operations.registry import Op

SKILL_CATALOG_LIMIT = 50
_DESC_LIMIT = 200


def op_skill_catalog(ctx, params):
    args = _decode(params)
    sid = args.get("id") or ""
    query = (args.get("q") or "").strip().lower()
    offset = args.get("offset") or 0
    limit = args.get("limit") or 0
    if offset < 0 or limit < 0 or limit > SKILL_CATALOG_LIMIT or len(sid) > 80 or len(query) > 300:
        raise invalid_arg("invalid_skill_catalog_query", "技能查询参数无效")
    if limit == 0:
        limit = SKILL_CATALOG_LIMIT
    items = skills.added_skills(ctx.domain.conn)
    filtered = []
    for item in items:
        if sid and item.get("id") != sid:
            continue
        if query and query not in ((item.get("name") or "") + "\n" + (item.get("description") or "")).lower():
            continue
        filtered.append({"pin": {"skillId": item.get("id")}, "name": item.get("name") or "",
                         "description": (item.get("description") or "")[:_DESC_LIMIT]})
    total = len(filtered)
    offset = min(offset, total)
    end = min(offset + limit, total)
    return {"skills": filtered[offset:end], "total": total, "offset": offset, "limit": limit}


def op_skill_get(ctx, params, data_dir=None):
    args = _decode(params)
    skill_id = (args.get("skillId") or "").strip()
    if not skill_id:
        raise invalid_arg("invalid_skill_read", "skillId 必填")
    try:
        if "versionId" in args or "contentHash" in args:
            from .packages import pinned_instruction
            return pinned_instruction(ctx.domain.conn, data_dir, ctx.user_id, skill_id,
                                      args.get("versionId"), args.get("contentHash", ""))
        item = skills.skill_detail(ctx.domain.conn, skill_id)
    except Exception as err:
        from ..canvas.ops_read import _map_domain_error
        raise _map_domain_error(err)
    return {"skillId": skill_id, "name": item.get("name") or "",
            "description": item.get("description") or "", "instruction": item.get("instruction") or ""}


def register_skill_ops(registry, data_dir=None):
    import json
    schema = json.dumps({"type": "object", "properties": {
        "id": {"type": "string"}, "q": {"type": "string"},
        "offset": {"type": "integer"}, "limit": {"type": "integer"}}}).encode()
    registry.register(Op(id="skill.catalog", summary="列出已安装技能", read_only=True,
                         scope="workspace_read", assistant_canvas=True, params=schema,
                         handler=op_skill_catalog))
    get_schema = json.dumps({"type": "object", "properties": {
        "skillId": {"type": "string"}, "versionId": {"type": "string"},
        "contentHash": {"type": "string"}}, "required": ["skillId"]}).encode()
    registry.register(Op(id="skill.get", summary="读取选定技能正文", read_only=True,
                         scope="canvas", assistant_canvas=True, params=get_schema,
                         handler=lambda ctx, params: op_skill_get(ctx, params, data_dir)))