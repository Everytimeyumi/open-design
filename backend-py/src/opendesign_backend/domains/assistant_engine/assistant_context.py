"""把界面明确指定的技能 pin 与附加素材渲染进模型上下文。

准入层已校验归属，但引擎端口只收文本（`engine_port.reply_stream(text)` 是跨 AgentScope
版本的窄口，不为这件事加宽）。因此技能与素材必须在进程内显式渲染进文本，
否则技能选择与 @素材对模型完全不可见（静默失效）。
历史里的 userText 仍是用户原文，渲染只作用于送给模型的那一份。
"""


def _skill_lines(skills):
    lines = []
    for item in skills or []:
        if not isinstance(item, dict):
            continue
        skill_id = (item.get("skillId") or "").strip()
        if not skill_id:
            continue
        version = (item.get("versionId") or "").strip()
        digest = item.get("contentHash") or ""
        label = f"{skill_id}@{version}" if version else skill_id
        lines.append(f"- {label}" + (f" contentHash={digest}" if digest else ""))
    return lines


def _attachment_lines(attachments):
    lines = []
    for item in attachments or []:
        if not isinstance(item, dict):
            continue
        resource_id = (item.get("resourceId") or "").strip()
        if not resource_id:
            continue
        name = (item.get("name") or "").strip() or resource_id
        kind = (item.get("kind") or "").strip()
        purpose = (item.get("purpose") or "").strip()
        segment = ""
        if item.get("start") is not None or item.get("end") is not None:
            start = item.get("start") if item.get("start") is not None else 0
            end = item.get("end")
            segment = f"，片段 {start}s–{end}s" if end is not None else f"，自 {start}s 起"
        lines.append(f"- {name}（{kind}/{purpose}{segment}）resourceId={resource_id}")
    return lines


def render_user_text(message, skills=None, attachments=None):
    parts = [message or ""]
    skill_lines = _skill_lines(skills)
    if skill_lines:
        parts.append("本轮指定技能（按 pin 的版本使用，不要改用其它版本）：\n" + "\n".join(skill_lines))
    attachment_lines = _attachment_lines(attachments)
    if attachment_lines:
        parts.append("本轮附加素材（仅有文字引用，尚未提供像素或音视频观察）：\n" + "\n".join(attachment_lines))
    return "\n\n".join(part for part in parts if part)
