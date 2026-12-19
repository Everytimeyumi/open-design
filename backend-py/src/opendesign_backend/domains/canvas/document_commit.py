"""ops/canvas.document.commit：overlay 顶层合并 + 复用 upsert 落库（revision CAS + 历史快照）。

id/revision/viewport/remoteContentHash 由服务端裁决。
完整 caller 审批/撤销/幂等台账属 P3-B3/P4；本地调试以 require_user + revision CAS
保障并发安全（重复提交因 revision 已 bump 而冲突，不会二次覆盖）。
storyboard 行调和仅对分镜节点生效，普通画布保存为 no-op，暂略。
"""
import json

from ...kernel.errors import AppError
from .projects import _canvas_payload, _canvas_row, upsert_canvas_project

_SERVER_KEYS = ("id", "revision", "remoteContentHash", "viewport")


def commit_canvas_document(conn, user_id, canvas_id, expected_revision, document):
    canvas_id = (canvas_id or "").strip()
    if not canvas_id:
        raise AppError(400, "canvasId 必填", reason="invalid_params")
    if isinstance(expected_revision, bool) or not isinstance(expected_revision, int) \
            or expected_revision < 0:
        raise AppError(400, "expectedRevision 无效", reason="invalid_params")
    if not isinstance(document, dict):
        raise AppError(400, "document 必填", reason="invalid_params")
    row = _canvas_row(conn, user_id, canvas_id)
    if row is None:
        raise AppError(404, "画布不存在或无权访问")
    base = _canvas_payload(row)
    for key, value in document.items():
        if key in _SERVER_KEYS:
            continue
        base[key] = value
    base["id"] = canvas_id
    base["revision"] = expected_revision
    base.pop("remoteContentHash", None)
    merged = json.dumps(base, ensure_ascii=False).encode("utf-8")
    summary = upsert_canvas_project(conn, user_id, merged, reason="automatic")
    return {"canvasId": canvas_id, "revision": summary["revision"],
            "title": summary["title"], "updatedAt": summary["updatedAt"]}