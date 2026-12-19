"""canvas 读 ops。

经 B1 注册表执行；Domain binder 包装 canvas_projects 域。密钥字段递归洗敏。
"""
import json
import re

from ...kernel.errors import AppError
from ..canvas import projects as canvas_projects
from ..canvas import document_commit as canvas_document_commit
from ..operations.errors import as_error, conflict, invalid_arg, not_found, permission_denied, precondition_failed
from ..operations.registry import Op
from ..projects import NotFound

_SECRET_KEY = re.compile(r"(api[_-]?key|secret|token|authorization|password|credential|private[_-]?key)", re.I)


def sanitize_for_client(value):
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            key_str = key if isinstance(key, str) else ("" if key is None else str(key))
            if _SECRET_KEY.search(key_str):
                out[key_str] = "[redacted]"
            else:
                out[key_str] = sanitize_for_client(item)
        return out
    if isinstance(value, list):
        return [sanitize_for_client(item) for item in value]
    if isinstance(value, str):
        if "?" in value and _SECRET_KEY.search(value):
            idx = value.index("?")
            if idx > 0:
                return value[:idx]
        return value
    return value


def _map_domain_error(err):
    if isinstance(err, NotFound):
        return not_found("canvas_not_found", "画布不存在或无权访问")
    if isinstance(err, AppError):
        reason = err.reason or ""
        if err.status == 404:
            return not_found(reason if reason not in ("", "not_found") else "not_found", err.message)
        if err.status == 409:
            return conflict(reason if reason not in ("", "conflict") else "stale_revision", err.message,
                            err.details)
        if err.status == 412:
            return precondition_failed(reason or "precondition_failed", err.message)
        if err.status == 403:
            return permission_denied(reason or "permission_denied", err.message)
        if err.status == 400:
            if reason == "unsupported_field":
                return invalid_arg("unsupported_field", err.message)
            return invalid_arg(reason or "invalid_request", err.message)
        return as_error(err)
    return as_error(err)


class CanvasDomain:
    def __init__(self, conn):
        self.conn = conn

    def user_canvas_project(self, user_id, canvas_id):
        row = canvas_projects._canvas_row(self.conn, user_id, canvas_id)
        if row is None:
            raise not_found("canvas_not_found", "画布不存在或无权访问")
        return canvas_projects._canvas_payload(row)

    def user_canvas_projects_page(self, user_id, page, size, canvas_id, query, sort):
        return canvas_projects.canvas_projects_page(self.conn, user_id, page, size, canvas_id, query, sort)

    def commit_user_canvas_document(self, user_id, canvas_id, expected_revision, document):
        return canvas_document_commit.commit_canvas_document(
            self.conn, user_id, canvas_id, expected_revision, document)


def _decode(params):
    try:
        args = json.loads(params) if params else {}
    except ValueError:
        raise invalid_arg("invalid_params", "参数必须是 JSON 对象")
    if not isinstance(args, dict):
        raise invalid_arg("invalid_params", "参数必须是 JSON 对象")
    return args


def op_canvas_get(ctx, params):
    args = _decode(params)
    canvas_id = (args.get("canvasId") or "").strip()
    if not canvas_id:
        raise invalid_arg("invalid_params", "canvasId 必填")
    try:
        doc = ctx.domain.user_canvas_project(ctx.user_id, canvas_id)
    except Exception as err:
        raise _map_domain_error(err)
    return {"canvasId": canvas_id, "canvas": sanitize_for_client(doc)}


def op_canvas_search(ctx, params):
    args = _decode(params)
    page = args.get("page") or 0
    page = page if page > 0 else 1
    size = args.get("pageSize") or 0
    size = size if size > 0 else 20
    size = min(size, 100)
    try:
        result = ctx.domain.user_canvas_projects_page(
            ctx.user_id, page, size, args.get("canvasId") or "", args.get("query") or "", args.get("sort") or "")
    except Exception as err:
        raise _map_domain_error(err)
    return sanitize_for_client(result)


def op_canvas_create(ctx, params):
    from ...kernel.json_wire import canonical_json
    args = _decode(params)
    title = (args.get("title") or "").strip() or "未命名画布"
    doc = {"revision": 0, "title": title, "nodes": [], "connections": [],
           "viewport": {"x": 0, "y": 0, "k": 1}}
    canvas_id = (args.get("canvasId") or "").strip()
    if canvas_id:
        try:
            ctx.domain.user_canvas_project(ctx.user_id, canvas_id)
        except NotFound:
            pass
        else:
            raise conflict("canvas_already_exists", "画布已存在")
        doc["id"] = canvas_id
    if (args.get("projectId") or "").strip():
        doc["projectId"] = args["projectId"].strip()
    if (args.get("folderId") or "").strip():
        doc["folderId"] = args["folderId"].strip()
    try:
        summary = canvas_projects.upsert_canvas_project(ctx.domain.conn, ctx.user_id, canonical_json(doc).encode())
    except Exception as err:
        raise _map_domain_error(err)
    return {"canvasId": summary["id"], "title": summary["title"], "revision": summary["revision"],
            "createdAt": summary["createdAt"], "updatedAt": summary["updatedAt"]}


def register_canvas_read_ops(registry):
    registry.register(Op(id="canvas.get", summary="读取画布内容（节点与连线）", read_only=True,
                         scope="canvas", assistant_canvas=True,
                         params=b'{"type":"object","properties":{"canvasId":{"type":"string"}},"required":["canvasId"]}',
                         handler=op_canvas_get))
    registry.register(Op(id="canvas.search", summary="搜索工作区内的画布", read_only=True,
                         scope="workspace_read",
                         params=b'{"type":"object","properties":{"page":{"type":"integer"},"pageSize":{"type":"integer"},"query":{"type":"string"},"canvasId":{"type":"string"},"sort":{"type":"string"}}}',
                         handler=op_canvas_search))
    import json as _json
    nodes_get_schema = _json.dumps({"type": "object", "additionalProperties": False,
                                    "properties": {"canvasId": {"type": "string"},
                                                   "nodeIds": {"type": "array", "minItems": 1, "maxItems": 50,
                                                               "items": {"type": "string"}}},
                                    "required": ["canvasId", "nodeIds"]}, sort_keys=True,
                                   separators=(",", ":")).encode()
    registry.register(Op(id="canvas.nodes.get", summary="一次读取指定的多个画布节点", read_only=True,
                         scope="canvas", external_only=True, params=nodes_get_schema,
                         handler=op_canvas_nodes_get))
    registry.register(Op(id="canvas.create", summary="创建新画布", scope="canvas",
                         external_only=True, replay_safe=True,
                         params=b'{"type":"object","properties":{"title":{"type":"string"},"canvasId":{"type":"string"},"projectId":{"type":"string"},"folderId":{"type":"string"}}}',
                         handler=op_canvas_create))


def op_canvas_nodes_get(ctx, params):
    args = _decode(params)
    canvas_id = (args.get("canvasId") or "").strip()
    if not canvas_id:
        raise invalid_arg("invalid_params", "canvasId 必填")
    node_ids = args.get("nodeIds")
    if not isinstance(node_ids, list) or not (1 <= len(node_ids) <= 50):
        raise invalid_arg("invalid_batch", "nodeIds 必须是 1..50 项的数组")
    for nid in node_ids:
        if not isinstance(nid, str) or not nid.strip():
            raise invalid_arg("invalid_params", "nodeIds 不能包含空值")
    try:
        doc = ctx.domain.user_canvas_project(ctx.user_id, canvas_id)
    except Exception as err:
        if isinstance(err, NotFound):
            raise not_found("not_found", "资源不存在")
        raise _map_domain_error(err)
    nodes_by_id = {n.get("id"): n for n in doc.get("nodes") or [] if isinstance(n, dict)}
    nodes, missing, seen = [], [], set()
    for nid in node_ids:
        if nid in seen:
            continue
        seen.add(nid)
        node = nodes_by_id.get(nid)
        if node is None:
            missing.append(nid)
        else:
            nodes.append(sanitize_for_client(node))
    return {"canvasId": canvas_id, "revision": doc.get("revision") or 0,
            "nodes": nodes, "missingNodeIds": missing}