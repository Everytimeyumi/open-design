"""成功信封构建器：统一响应形状（成功 code=0/msg=ok；失败 data=null；未匹配路由不带 data 键）。

错误语义（AppError/REASON_BY_STATUS/reason_for_status/error_response/hub_failure）已于
2026-12-03 架构清理 S2 下沉至 kernel/errors.py；时间序列化在 kernel/timestamps.py。
"""
from fastapi.responses import ORJSONResponse


def ok(data, msg: str = "ok") -> ORJSONResponse:
    return ORJSONResponse({"code": 0, "data": data, "msg": msg})


def fail(status: int, msg: str, reason: str | None = None) -> ORJSONResponse:
    body = {"code": status, "data": None, "msg": msg}
    if reason is not None:
        body["reason"] = reason
    return ORJSONResponse(body, status_code=status)


def not_found() -> ORJSONResponse:
    return ORJSONResponse({"code": 404, "msg": "请求不存在"}, status_code=404,
                          media_type="application/json; charset=utf-8")


def ops_fail(status: int, msg: str, reason: str = "", details: dict | None = None) -> ORJSONResponse:
    body = {"code": status, "reason": reason, "msg": msg}
    if details:
        body["details"] = details
    return ORJSONResponse(body, status_code=status)