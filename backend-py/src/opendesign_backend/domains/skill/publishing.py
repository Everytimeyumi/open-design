"""技能投稿生命周期。

ArchiveSHA256 取 Python canonical ZIP 字节哈希（域内自洽）。plan 存于
dataDir/skill-market/<sha256(user)>/plans/<planId>.json + .zip。幂等键
<planId>-create / <planId>-submit-<digest> 防重复投稿，重试不另建键。
"""
import base64
import glob
import hashlib
import os
import re
import secrets
from datetime import datetime, timezone

from ...kernel.errors import AppError
from ...kernel.timestamps import format_rfc3339
from ..skill import archive as skill_archive
from .auth import market_user_dir, read_market_json, write_market_json, market_token
from ..skillmarket import (RESOURCE_ID, HubError, _hub_archive, _hub_base, _hub_json, _hub_upload)

_PLAN_ID = RESOURCE_ID


def _now():
    return format_rfc3339(datetime.now(timezone.utc))


def plan_file(data_dir, user, plan_id):
    if not _PLAN_ID.match(plan_id or ""):
        raise AppError(400, "投稿草稿编号无效")
    return os.path.join(market_user_dir(data_dir, user), "plans", plan_id + ".json")


def publish_plan(data_dir, user, plan_id):
    file = plan_file(data_dir, user, plan_id)
    try:
        return read_market_json(file)
    except (FileNotFoundError, AppError, ValueError) as e:
        raise AppError(400, "投稿草稿不存在") from e


def publish_plans(data_dir, user):
    files = glob.glob(os.path.join(market_user_dir(data_dir, user), "plans", "*.json"))
    plans = []
    for file in files:
        plans.append(read_market_json(file))
    plans.sort(key=lambda p: p.get("createdAt", ""), reverse=True)
    return plans


def _normalize_metadata(meta):
    meta = dict(meta or {})
    out = {"name": meta.get("name", ""), "description": meta.get("description", ""),
           "license": meta.get("license", ""), "sourceUrl": meta.get("sourceUrl", ""),
           "versionLabel": meta.get("versionLabel", ""),
           "requirements": meta.get("requirements") if meta.get("requirements") is not None else [],
           "showcase": meta.get("showcase") if meta.get("showcase") is not None else []}
    if meta.get("skillId"):
        out["skillId"] = meta["skillId"]
    if meta.get("requirementNotes"):
        out["requirementNotes"] = meta["requirementNotes"]
    if meta.get("minClientVersion"):
        out["minClientVersion"] = meta["minClientVersion"]
    if meta.get("tags"):
        out["tags"] = meta["tags"]
    if meta.get("aliases"):
        out["aliases"] = meta["aliases"]
    return out


def resolve_publication_target(local_id, meta, target):
    def invalid(message):
        return AppError(400, message, reason="invalid_publication_target")
    if meta.get("skillId"):
        raise invalid("metadata.skillId 不能填写本机或市场编号。新技能请选择 publicationTarget=new；已有市场技能的新版本请选择 existing，并将市场编号填写到 marketSkillId。请重新准备投稿。")
    kind = target.get("publicationTarget") or ""
    if not kind:
        kind = "new"
        target["publicationTarget"] = kind
    market_skill_id = target.get("marketSkillId") or ""
    if kind == "new":
        if market_skill_id:
            raise invalid("新技能不能指定已有市场技能编号；请明确选择投稿目标后重新准备。")
    elif kind == "existing":
        if market_skill_id == local_id or not _PLAN_ID.match(market_skill_id):
            raise invalid("marketSkillId 必须是你在技能市场已发布的技能编号，不能使用本机技能编号；新投稿请选择 new。")
        meta["skillId"] = market_skill_id
    else:
        raise invalid("publicationTarget 只接受 new（新技能）或 existing（已有市场技能的新版本）。")


def _validate_requirements(requirements):
    for required in requirements or []:
        if required not in ("opendesign.canvas", "model.image", "model.video", "model.audio"):
            raise AppError(400, "requirements 只接受 opendesign.canvas、model.image、model.video、model.audio。纯文字技能请使用空数组 []，其他条件写入 requirementNotes；修正后重新准备投稿。",
                           reason="invalid_skill_requirements")


def _same_files(left, right):
    if len(left) != len(right):
        return False
    by_path = {}
    for file in left:
        if file["path"] in by_path:
            return False
        by_path[file["path"]] = file
    for file in right:
        other = by_path.get(file["path"])
        if other is None or other["size"] != file["size"] or other["sha256"] != file["sha256"]:
            return False
        del by_path[file["path"]]
    return not by_path


def _prepare_bundle(conn, data_dir, user, skill_id, canvas, meta, target, bundle):
    from ..skill import packages as skill_packages
    meta = _normalize_metadata(meta)
    target = dict(target or {})
    if bundle.get("marketRelease") and not target.get("publicationTarget"):
        raise AppError(400, "这份技能来自市场，请明确选择发布新技能，或为你本人已发布的市场技能更新版本。",
                       reason="invalid_publication_target")
    resolve_publication_target(skill_id, meta, target)
    files = {}
    manifest = []
    for file in bundle["files"]:
        content = base64.b64decode(file["contentBase64"])
        if not skill_archive.data_file_path(file["path"]) or skill_archive.contains_private_data(content):
            raise AppError(400, "请移除私有配置或密钥后再投稿")
        files[file["path"]] = content
        manifest.append({"path": file["path"], "sha256": hashlib.sha256(content).hexdigest(),
                         "size": len(content), "mimeType": file["mimeType"]})
    data = skill_archive.encode_skill_archive(files)
    if len(data) > skill_archive.MAX_ARCHIVE_BYTES:
        raise AppError(400, "投稿包超过100MiB")
    if not meta.get("name"):
        meta["name"] = bundle["name"]
    if not meta.get("description"):
        meta["description"] = bundle["description"]
    if not meta.get("versionLabel"):
        meta["versionLabel"] = bundle["version"]
    source = bundle.get("marketRelease")
    if source:
        if not meta.get("license"):
            meta["license"] = source.get("license", "")
        if not meta.get("sourceUrl"):
            meta["sourceUrl"] = source.get("sourceUrl") or (
                _hub_base() + "/skills/" + source["skillId"])
        if meta.get("requirements") is None:
            meta["requirements"] = source.get("requirements")
        if not meta.get("requirementNotes"):
            meta["requirementNotes"] = source.get("requirementNotes", "")
        if not meta.get("minClientVersion"):
            meta["minClientVersion"] = source.get("minClientVersion", "")
    if not (meta.get("license") or "").strip():
        raise AppError(400, "请为投稿选择许可证")
    if meta.get("requirements") is None:
        meta["requirements"] = []
    _validate_requirements(meta["requirements"])
    if meta.get("showcase") is None:
        meta["showcase"] = []
    manifest.sort(key=lambda f: f["path"])
    plan = {"publicationTarget": target.get("publicationTarget", "new"),
            "instruction": files["SKILL.md"].decode("utf-8", "replace"),
            "planId": secrets.token_hex(16),
            "skillId": skill_id, "versionId": bundle["versionId"], "contentHash": bundle["contentHash"],
            "archiveSha256": hashlib.sha256(data).hexdigest(), "metadata": _normalize_metadata(meta),
            "files": manifest, "status": "awaiting_upload_confirmation", "createdAt": _now()}
    if target.get("marketSkillId"):
        plan["marketSkillId"] = target["marketSkillId"]
    if source:
        plan["source"] = source
    if canvas:
        plan["canvasId"] = canvas
    file = plan_file(data_dir, user, plan["planId"])
    os.makedirs(os.path.dirname(file), mode=0o700, exist_ok=True)
    zip_path = file[:-5] + ".zip"
    with open(zip_path, "wb") as fh:
        fh.write(data)
    os.chmod(zip_path, 0o600)
    write_market_json(file, plan)
    return plan


def publish_prepare(conn, data_dir, user, skill_id, meta, target):
    from ..skill import packages as skill_packages
    bundle = skill_packages.skill_package_bundle(conn, data_dir, user, skill_id)
    return _prepare_bundle(conn, data_dir, user, skill_id, "", meta, target, bundle)


def publish_reprepare(conn, data_dir, user, source_plan_id, meta, target):
    from ..skill import packages as skill_packages
    source = publish_plan(data_dir, user, source_plan_id)
    if source.get("submissionId") or source.get("status") != "awaiting_upload_confirmation":
        raise AppError(409, "这份稿件已有上传记录，请刷新状态并在官网修改")
    bundle = skill_packages.skill_package_bundle(conn, data_dir, user, source["skillId"])
    if bundle["versionId"] != source["versionId"] or bundle["contentHash"] != source["contentHash"]:
        raise AppError(409, "本机技能已更新，原稿仍保留；请检查当前文件后重新准备投稿")
    return _prepare_bundle(conn, data_dir, user, source["skillId"], source.get("canvasId", ""),
                           meta, target, bundle)


def _refresh(conn, data_dir, user, plan):
    file = plan_file(data_dir, user, plan["planId"])
    draft = _hub_json("GET", "submissions/" + plan["submissionId"], token=market_token(data_dir, user))
    plan["reviewReason"] = draft.get("reviewReason", "")
    plan["preview"] = None
    plan["revision"] = draft.get("revision", 0)
    plan["metadata"] = draft.get("metadata", {})
    plan["files"] = draft.get("files", [])
    plan["instruction"] = ""
    plan["status"] = "needs_preview"
    write_market_json(file, plan)
    if draft.get("status") in ("submitted", "in_review", "published", "withdrawn", "rejected"):
        plan["status"] = draft["status"]
        write_market_json(file, plan)
        return plan
    token = market_token(data_dir, user)
    draft = _hub_json("POST", "submissions/" + plan["submissionId"] + "/validate", token=token,
                      input_value={"revision": draft.get("revision", 0)})
    preview = _hub_json("GET", "submissions/" + plan["submissionId"] + "/preview", token=token)
    data = _hub_archive("submissions/" + plan["submissionId"] + "/archive", token=token)
    if hashlib.sha256(data).hexdigest() != draft.get("archiveSha256") or len(data) != draft.get("archiveBytes"):
        raise AppError(409, "稿件文件已变化，请重新读取预览")
    archive = skill_archive.archive_from_zip(data, "")
    if (archive["content_hash"] != draft.get("contentHash")
            or len(archive["files"]) != len(preview.get("files", []))
            or preview.get("revision") != draft.get("revision")):
        raise AppError(409, "稿件预览已变化，请重新读取")
    seen = set()
    for file_entry in preview.get("files", []):
        content = archive["files"].get(file_entry["path"])
        if (content is None or file_entry["path"] in seen or len(content) != file_entry["size"]
                or hashlib.sha256(content).hexdigest() != file_entry["sha256"]):
            raise AppError(409, "稿件预览与文件不一致")
        seen.add(file_entry["path"])
    plan["preview"] = preview
    plan["metadata"] = preview.get("metadata", {})
    plan["files"] = preview.get("files", [])
    plan["instruction"] = archive["files"]["SKILL.md"].decode("utf-8", "replace")
    plan["revision"] = preview.get("revision", 0)
    plan["status"] = "awaiting_submit_confirmation"
    write_market_json(file, plan)
    return plan


def refresh_publication(conn, data_dir, user, plan_id):
    plan = publish_plan(data_dir, user, plan_id)
    if not plan.get("submissionId"):
        raise AppError(400, "请先确认上传文件")
    return _refresh(conn, data_dir, user, plan)


def publish_upload(conn, data_dir, user, plan_id, expected_hash):
    plan = publish_plan(data_dir, user, plan_id)
    if plan.get("archiveSha256") != expected_hash:
        raise AppError(409, "待上传文件已变化，请重新确认")
    if plan.get("status") == "submitted":
        return plan
    _validate_requirements(plan["metadata"].get("requirements"))
    file = plan_file(data_dir, user, plan_id)
    token = market_token(data_dir, user)
    if not plan.get("submissionId"):
        metadata = dict(plan["metadata"])
        if plan.get("publicationTarget") == "existing" and metadata.get("skillId") == plan.get("marketSkillId"):
            metadata["skillId"] = ""
        target = {"publicationTarget": plan.get("publicationTarget", "new"),
                  "marketSkillId": plan.get("marketSkillId", "")}
        resolve_publication_target(plan["skillId"], metadata, target)
        draft = _hub_json("POST", "submissions", token=token, key=plan_id + "-create", input_value=plan["metadata"])
        plan["submissionId"] = draft.get("submissionId", "")
        plan["revision"] = draft.get("revision", 0)
        plan["status"] = "uploading"
        write_market_json(file, plan)
    draft = _hub_json("GET", "submissions/" + plan["submissionId"], token=token)
    plan["revision"] = draft.get("revision", 0)
    if draft.get("contentHash") and (draft["contentHash"] != plan["contentHash"]
                                     or not _same_files(draft.get("files", []), plan["files"])):
        raise AppError(409, "服务器草稿与确认上传的文件不同，请检查并刷新公开预览")
    if plan.get("preview") or plan.get("status") == "needs_preview" or (draft.get("files") and draft.get("contentHash")):
        return _refresh(conn, data_dir, user, plan)
    if draft.get("status") in ("submitted", "in_review", "published"):
        plan["status"] = draft["status"]
        write_market_json(file, plan)
        return plan
    with open(file[:-5] + ".zip", "rb") as fh:
        data = fh.read()
    if hashlib.sha256(data).hexdigest() != expected_hash:
        raise AppError(409, "待上传文件校验失败")
    _hub_upload("submissions/" + plan["submissionId"] + "/uploads", token, data, plan["revision"])
    return _refresh(conn, data_dir, user, plan)


def publish_submit(conn, data_dir, user, plan_id, revision, digest):
    plan = publish_plan(data_dir, user, plan_id)
    preview = plan.get("preview")
    if not preview or preview.get("revision") != revision or preview.get("previewDigest") != digest:
        raise AppError(409, "预览已变化，请重新确认公开内容")
    token = market_token(data_dir, user)
    current = _hub_json("GET", "submissions/" + plan["submissionId"] + "/preview", token=token)
    if current.get("revision") != revision or current.get("previewDigest") != digest:
        raise AppError(409, "服务器预览已变化，请重新确认公开内容")
    draft = _hub_json("POST", "submissions/" + plan["submissionId"] + "/submit", token=token,
                      key=plan_id + "-submit-" + digest, input_value={"revision": revision, "previewDigest": digest})
    plan["status"] = draft.get("status", "")
    plan["revision"] = draft.get("revision", 0)
    write_market_json(plan_file(data_dir, user, plan_id), plan)
    return plan


def market_submissions(data_dir, user):
    token = market_token(data_dir, user)
    return _hub_json("GET", "submissions", token=token)