"""应用错误与错误响应构造。

本模块是纯错误语义基座（异常类 + 状态码 reason 映射 + 错误信封序列化），
允许 api/、domains/、runtime/ 共同依赖；成功响应构建器
（ok/fail/not_found/ops_fail）仍留在 api/serialization.py（仅 api 使用）。
"""
from fastapi.responses import ORJSONResponse

REASON_BY_STATUS = {
    400: "invalid_argument", 401: "unauthorized", 403: "forbidden", 404: "not_found",
    409: "conflict", 429: "rate_limited", 502: "bad_gateway", 503: "unavailable", 504: "timeout",
}

# 请求字段类型声明用的标识 → 面向用户的中文类型名。
TYPE_LABELS = {
    "string": "字符串", "*string": "字符串", "bool": "布尔",
    "int": "整数", "int64": "整数", "*int64": "整数",
    "[]string": "字符串数组", "raw": "原始 JSON 文本",
    "map[string]interface {}": "JSON 对象",
    "[]map[string]interface {}": "JSON 对象数组",
}


def value_type_name(value: object) -> str:
    """描述实际收到的值属于哪一类，用于类型不匹配的提示文案。"""
    if isinstance(value, bool):
        return "布尔值"
    if isinstance(value, str):
        return "字符串"
    if isinstance(value, list):
        return "数组"
    if isinstance(value, dict):
        return "对象"
    return "数字"


def type_label(declared: str) -> str:
    """把字段类型声明翻译成中文类型名；未知形式去掉限定名后原样返回。"""
    label = TYPE_LABELS.get(declared)
    if label is not None:
        return label
    if declared.startswith("[]"):
        return f"{type_label(declared[2:])}数组"
    return declared.rsplit(".", 1)[-1]


def reason_for_status(status: int) -> str:
    # 未映射的 <500 状态一律 invalid_argument（含 428）。
    return REASON_BY_STATUS.get(status, "internal" if status >= 500 else "invalid_argument")


class AppError(Exception):
    def __init__(self, status: int, message: str, code: int | None = None,
                 reason: str | None = None, details: dict | None = None):
        super().__init__(message)
        self.status = status
        self.code = code or status
        self.reason = reason if reason is not None else reason_for_status(status)
        self.message = message
        self.details = details


def error_response(e: AppError) -> ORJSONResponse:
    body = {"code": e.code, "data": None, "msg": e.message.strip()}
    if e.details is not None:
        body["details"] = e.details
    if e.reason:
        body["reason"] = e.reason
    resp = ORJSONResponse(body, status_code=e.status)
    retry_after = getattr(e, "retry_after", "")
    if retry_after:
        resp.headers["Retry-After"] = retry_after
    return resp


def hub_failure(status: int, msg: str, reason: str, retry_after: str = "") -> ORJSONResponse:
    if status < 400 or status > 599:
        status = 502
    resp = ORJSONResponse({"code": status, "msg": msg, "reason": reason}, status_code=status)
    if retry_after:
        resp.headers["Retry-After"] = retry_after
    return resp
