"""提示词偏好读路径：偏好投影、模板查询序与内置模板补齐。"""
import json
import re
import uuid
from datetime import datetime
from pathlib import Path

from ..kernel.errors import AppError
from ..kernel.timestamps import format_ts, parse_ts
from ..runtime.dbutil import _db_now

DEFINITIONS = json.loads((Path(__file__).parent / "assets" / "prompt_definitions.json").read_text(encoding="utf-8"))

TEMPLATE_COLUMNS = ["id", "operation", "name", "version", "content", "output_type",
                    "enabled", "created_by", "created_at", "updated_at"]
CUSTOM_COLUMNS = ["id", "user_id", "operation", "mode", "content", "base_template_id",
                  "created_at", "updated_at"]


def _row_to_dict(columns, row):
    out = {}
    for key, value in zip(columns, row):
        if key in ("created_at", "updated_at"):
            out["createdAt" if key == "created_at" else "updatedAt"] = format_ts(parse_ts(value))
        elif key == "output_type":
            out["outputType"] = value
        elif key == "created_by":
            out["createdBy"] = value
        elif key == "user_id":
            out["userId"] = value
        elif key == "base_template_id":
            out["baseTemplateId"] = value
        else:
            out[key] = bool(value) if key == "enabled" else value
    return out


def local_user_id(conn):
    row = conn.execute("SELECT id FROM workspaces ORDER BY created_at ASC LIMIT 1").fetchone()
    return row[0] if row else None


def public_definition(definition):
    """对外投影时剔除 defaultContent：它只用于初始化内置模板，不暴露给客户端。"""
    return {key: value for key, value in definition.items() if key != "defaultContent"}


def preferences(conn):
    user_id = local_user_id(conn)
    if not user_id:
        raise ValueError("请先登录")
    customizations = {}
    for row in conn.execute(
        "SELECT id, user_id, operation, mode, content, base_template_id, created_at, updated_at "
        "FROM user_prompt_customizations WHERE user_id = ? ORDER BY operation ASC", (user_id,)
    ):
        item = _row_to_dict(CUSTOM_COLUMNS, row)
        customizations[item["operation"]] = item
    result = []
    for definition in DEFINITIONS:
        row = conn.execute(
            "SELECT id, operation, name, version, content, output_type, enabled, created_by, created_at, updated_at "
            "FROM prompt_templates WHERE operation = ? AND enabled = 1 ORDER BY version DESC LIMIT 1",
            (definition["operation"],),
        ).fetchone()
        template = _row_to_dict(TEMPLATE_COLUMNS, row) if row else None
        customization = customizations.get(definition["operation"])
        preference = {"definition": public_definition(definition), "template": template}
        if customization is not None:
            preference["customization"] = customization
        preference["outdated"] = bool(
            customization and customization["mode"] == "rewrite" and template
            and customization["baseTemplateId"] != template["id"]
        )
        result.append(preference)
    return result


PLACEHOLDER = re.compile(r"\{\{[^{}]+\}\}")
MODES = ("inherit", "append", "rewrite")


LEGACY_STORYBOARD_VIDEO_PREAMBLE = (
    "生成单一连续镜头的视频执行提示词。一个镜头只保留一个叙事目标、一个主运镜和一条主要动作链；"
    "摄影机运动必须有起点、动机和停止点。优先保证角色身份、表演、关键动作和连续性，次要环境效果可以简化。\n\n"
)


def ensure_default_prompt_templates(conn):
    """只为还没有任何模板的操作补内置版本，用户已有模板不动。"""
    for definition in DEFINITIONS:
        operation = definition["operation"]
        count = conn.execute("SELECT COUNT(*) FROM prompt_templates WHERE operation = ?", (operation,)).fetchone()[0]
        if count:
            if operation == "storyboard_video":
                row = conn.execute(
                    "SELECT id, content, created_by FROM prompt_templates WHERE operation = ? AND enabled = 1 "
                    "ORDER BY version DESC LIMIT 1", (operation,),
                ).fetchone()
                if row and not (row[2] or "") and (row[1] or "").startswith(LEGACY_STORYBOARD_VIDEO_PREAMBLE):
                    conn.execute(
                        "UPDATE prompt_templates SET content = ?, updated_at = ? WHERE id = ?",
                        (row[1][len(LEGACY_STORYBOARD_VIDEO_PREAMBLE):], _db_now(), row[0]),
                    )
            continue
        now = _db_now()
        conn.execute(
            "INSERT INTO prompt_templates (id,operation,name,version,content,output_type,enabled,created_by,created_at,updated_at) "
            "VALUES (?, ?, ?, 1, ?, ?, 1, '', ?, ?)",
            (uuid.uuid4().hex, operation, "默认" + definition["label"] + "模板",
             definition["defaultContent"], definition["outputType"], now, now),
        )


def _definition(operation):
    op = operation.strip()
    for definition in DEFINITIONS:
        if definition["operation"] == op:
            return definition
    raise AppError(400, "不支持的提示词模板类型")


def _validate_placeholders(definition, content):
    allowed = {v["placeholder"] for v in definition["variables"]}
    unknown = sorted({p for p in PLACEHOLDER.findall(content) if p not in allowed})
    if unknown:
        raise AppError(400, "模板包含不支持的变量：" + "、".join(unknown))


def _active_template(conn, operation):
    row = conn.execute(
        "SELECT id, operation, name, version, content, output_type, enabled, created_by, created_at, updated_at "
        "FROM prompt_templates WHERE operation = ? AND enabled = 1 ORDER BY version DESC LIMIT 1",
        (operation,),
    ).fetchone()
    if row is None:
        raise AppError(500, "当前模板类型没有启用版本")
    return _row_to_dict(TEMPLATE_COLUMNS, row)


def update_customization(conn, operation, mode, content):
    user_id = local_user_id(conn)
    if not user_id:
        raise AppError(400, "请先登录")
    definition = _definition(operation)
    mode = (mode or "").strip()
    if mode not in MODES:
        raise AppError(400, "不支持的提示词定制方式")
    content = (content or "").strip()
    if mode == "inherit":
        content = ""
    if mode != "inherit" and not content:
        raise AppError(400, "请填写个人提示词要求")
    if len(content) > 12000:
        raise AppError(400, "个人提示词最多 12000 个字符")
    _validate_placeholders(definition, content)
    active = _active_template(conn, definition["operation"])
    row = conn.execute(
        "SELECT id FROM user_prompt_customizations WHERE user_id = ? AND operation = ?",
        (user_id, definition["operation"]),
    ).fetchone()
    now = _db_now()
    if row is None:
        cid = uuid.uuid4().hex
        conn.execute(
            "INSERT INTO user_prompt_customizations (id, user_id, operation, mode, content, base_template_id, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (cid, user_id, definition["operation"], mode, content, active["id"], now, now),
        )
    else:
        cid = row[0]
        conn.execute(
            "UPDATE user_prompt_customizations SET mode = ?, content = ?, base_template_id = ?, updated_at = ? WHERE id = ?",
            (mode, content, active["id"], now, cid),
        )
    conn.commit()
    saved = conn.execute(
        "SELECT id, user_id, operation, mode, content, base_template_id, created_at, updated_at "
        "FROM user_prompt_customizations WHERE id = ?", (cid,)
    ).fetchone()
    return _row_to_dict(CUSTOM_COLUMNS, saved)


def reset_customization(conn, operation):
    user_id = local_user_id(conn)
    if not user_id:
        raise AppError(400, "请先登录")
    definition = _definition(operation)
    conn.execute(
        "DELETE FROM user_prompt_customizations WHERE user_id = ? AND operation = ?",
        (user_id, definition["operation"]),
    )
    conn.commit()