"""外部业务工具目录。

catalog 由三部分构成：挂载的路由图（按业务路由白名单过滤）、openapi.yaml
的 $ref 解析结果，以及静态补充的 body schema 与查询元数据
（business_body_schemas.json 与随包元数据表）；条目按 id 排序。
路由图是固定集合，business_catalog.json 的 method/path 全集必须与它保持一致。
"""
import json
from pathlib import Path

import yaml

_API = Path(__file__).resolve().parent.parent / "api"
_ROUTES = json.loads((_API / "business_catalog.json").read_text(encoding="utf-8"))
_BODY_SCHEMAS = json.loads((Path(__file__).resolve().parent / "business_body_schemas.json").read_text(encoding="utf-8"))
_OPENAPI = yaml.safe_load((_API / "openapi.yaml").read_text(encoding="utf-8"))

_ALLOWED_PREFIXES = (
    "/assets", "/asset-folders", "/resources", "/canvas-projects", "/canvas-folders",
    "/projects", "/project-folders", "/voice-profiles", "/style-profiles", "/tasks",
    "/timeline", "/depth-captures", "/creation-runs", "/creation-conversations",
    "/skills", "/plugins", "/settings/prompt-templates",
)
_MARKET_GET = {
    "/skills/market/search", "/skills/market/public", "/skills/market/catalog",
    "/skills/market/releases/:skillId/:releaseId", "/skills/market/versions/:skillId",
}
_QUERIES = {
    "GET /resources": "pageSize=200",
    "GET /resources/:id/file": "direct proxy variant",
    "GET /assets": "page=1 pageSize=40 folderId kind category uncategorized status q favorite recent project generated",
    "DELETE /assets/:id": "expectedStatus",
    "GET /canvas-projects": "page=1 pageSize=40 projectId q sort",
    "GET /projects": "page=1 pageSize=50",
    "GET /projects/:id/assets": "page=1 pageSize=40 folderId category mediaType status q usage",
    "GET /projects/:id/asset-candidates": "page=1 pageSize=100 unitId status category q",
    "GET /projects/:id/chapter-apply-receipts": "taskIds",
    "GET /tasks": "pageSize=50 projectId activeOnly",
    "GET /tasks/:id/text-events": "after",
    "GET /skills": "page=1 pageSize=20 scope=public search tag sort=popular",
    "GET /skills/:id/file": "path",
    "GET /skills/:id/file/raw": "path",
    "GET /skills/:id/search": "q",
    "DELETE /creation-conversations/:id": "expectedRevision",
    "GET /plugins/catalog": "scope=user.custom-channel capability",
    "GET /plugins/opendesign-plugin-eagle-asset-connector/library": "baseUrl",
    "GET /plugins/opendesign-plugin-eagle-asset-connector/items": "baseUrl folderId keyword limit=60 offset=0",
    "GET /plugins/opendesign-plugin-eagle-asset-connector/items/:itemId/file": "baseUrl",
    "GET /plugins/opendesign-plugin-eagle-asset-connector/items/:itemId/thumbnail": "baseUrl",
    "POST /plugins/opendesign-plugin-eagle-asset-connector/items": "baseUrl",
    "POST /plugins/opendesign-plugin-eagle-asset-connector/folders": "baseUrl",
    "GET /plugins/eagle/library": "baseUrl",
    "GET /plugins/eagle/items": "baseUrl folderId keyword limit=60 offset=0",
    "GET /plugins/eagle/items/:itemId/file": "baseUrl",
    "GET /plugins/eagle/items/:itemId/thumbnail": "baseUrl",
    "POST /plugins/eagle/items": "baseUrl",
    "POST /plugins/eagle/folders": "baseUrl",
    "GET /plugins/eagle-asset-connector/library": "baseUrl",
    "GET /plugins/eagle-asset-connector/items": "baseUrl folderId keyword limit=60 offset=0",
    "GET /plugins/eagle-asset-connector/items/:itemId/file": "baseUrl",
    "GET /plugins/eagle-asset-connector/items/:itemId/thumbnail": "baseUrl",
    "POST /plugins/eagle-asset-connector/items": "baseUrl",
    "POST /plugins/eagle-asset-connector/folders": "baseUrl",
}


def _route_allowed(method, p):
    if p == "/skills/market" or p.startswith("/skills/market/"):
        return method == "GET" and p in _MARKET_GET
    for prefix in _ALLOWED_PREFIXES:
        if p == prefix or p.startswith(prefix + "/"):
            return True
    return p in ("/workspace/model-config", "/workspace/bootstrap", "/ai/models")


def _fmt_scalar(v):
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float):
        if v == int(v):
            return str(int(v))
        return repr(v)
    return str(v)


def _resolve(value, depth):
    if depth > 12:
        return {"type": "object"}
    if isinstance(value, dict):
        ref = value.get("$ref")
        if isinstance(ref, str) and ref.startswith("#/"):
            target = _OPENAPI
            for part in ref[2:].split("/"):
                if not isinstance(target, dict):
                    return {}
                target = target.get(part)
            return _resolve(target, depth + 1)
        return {k: _resolve(x, depth + 1) for k, x in value.items()}
    if isinstance(value, list):
        return [_resolve(x, depth + 1) for x in value]
    return value


def _enrich_queries(tool):
    text = _QUERIES.get(tool["method"] + " " + tool["path"])
    if text is None:
        return
    properties = tool["params"]["properties"]
    query = properties["query"]
    fields = query.get("properties")
    if fields is None:
        fields = {}
        query["properties"] = fields
    for token in text.split():
        name, sep, default = token.partition("=")
        if name in fields:
            continue
        field = {"type": "string", "description": "URL query value; validated by the existing business handler"}
        if sep:
            field["default"] = default
        fields[name] = field
    if tool["method"] == "DELETE" and tool["path"] == "/creation-conversations/:id":
        query["required"] = ["expectedRevision"]


def _enrich_schemas(tools):
    paths = _OPENAPI.get("paths") or {}
    for tool in tools:
        parts = ["{" + p[1:] + "}" if p.startswith(":") else p for p in tool["path"].split("/")]
        path = paths.get("/".join(parts)) or {}
        operation = path.get(tool["method"].lower()) or {}
        if not operation:
            continue
        summary = operation.get("summary")
        if isinstance(summary, str):
            tool["summary"] = summary + " (" + tool["method"] + " " + tool["path"] + ")"
        for container in (path, operation):
            for raw in container.get("parameters") or []:
                parameter = _resolve(raw, 0)
                if not isinstance(parameter, dict) or parameter.get("in") != "query":
                    continue
                name = parameter.get("name") or ""
                if not name:
                    continue
                properties = tool["params"]["properties"]
                query = properties["query"]
                fields = query.get("properties")
                if fields is None:
                    fields = {}
                    query["properties"] = fields
                schema = _resolve(parameter.get("schema"), 0)
                if not isinstance(schema, dict):
                    schema = {}
                field = {"type": "string", "description": parameter.get("description") or "", "x-value-schema": schema}
                if schema.get("default") is not None:
                    field["default"] = _fmt_scalar(schema["default"])
                fields[name] = field
                if parameter.get("required") is True:
                    query["required"] = (query.get("required") or []) + [name]
        request = operation.get("requestBody") or {}
        content = request.get("content") or {}
        json_body = content.get("application/json") or {}
        if "schema" in json_body:
            tool["params"]["properties"]["body"] = _resolve(json_body["schema"], 0)
    for tool in tools:
        _enrich_queries(tool)
        override = _BODY_SCHEMAS.get(tool["method"] + " " + tool["path"])
        if override is not None:
            tool["params"]["properties"]["body"] = override


def build_catalog():
    tools = []
    for route in _ROUTES:
        method, p = route["method"], route["path"]
        if not _route_allowed(method, p):
            continue
        read_only = method == "GET" or p == "/timeline/render-plan"
        properties = {
            "path": {"type": "object", "additionalProperties": {"type": "string"}},
            "query": {"type": "object", "additionalProperties": {"type": "string"}},
            "body": {"type": "object", "additionalProperties": True},
        }
        path_properties = {}
        required = []
        for part in p.split("/"):
            if part.startswith(":"):
                n = part[1:]
                path_properties[n] = {"type": "string", "minLength": 1}
                required.append(n)
        properties["path"] = {"type": "object", "properties": path_properties, "required": required, "additionalProperties": False}
        if (p == "/resources" and method == "POST") or p == "/skills/install" or (p == "/plugins" and method == "POST"):
            properties["file"] = {"type": "object", "properties": {
                "name": {"type": "string"}, "mimeType": {"type": "string"},
                "data": {"type": "string", "description": "Base64 file bytes"}},
                "required": ["name", "data"], "additionalProperties": False}
        ident = "business_" + method.lower() + "_" + p.lstrip("/").replace("/", "_").replace(":", "").replace("-", "_")
        tools.append({"id": ident, "summary": method + " " + p, "method": method, "path": p,
                      "readOnly": read_only, "submitsGeneration": False,
                      "params": {"type": "object", "properties": properties, "additionalProperties": False}})
    tools.sort(key=lambda t: t["id"])
    _enrich_schemas(tools)
    for tool in tools:
        if tool["method"] == "POST" and tool["path"] in ("/tasks", "/tasks/:id/retry", "/creation-runs/:id/execute"):
            tool["submitsGeneration"] = True
            tool["cost"] = "selected-channel"
            tool["summary"] += "；提交生成，按所选渠道计费，由外部调用方审批"
    return tools


CATALOG = build_catalog()