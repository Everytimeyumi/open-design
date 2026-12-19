"""素材传输预检（gate17）：判定素材以本地字节、URL 还是上传引用送给供应商。
不读文件字节/不上传/不建供应商任务。

策略由 interfaceType + config 推导（builtin 协议）：preferURL/requireURL 协议开关 + agnes 传输策略 +
引用传输覆盖 + HTTPS/asset URL 校验。managed/OpenDesign 视频的 keepLocal 由 providerpreset.is_opendesign_endpoint 判定。
本地模式 resources 恒 local、对象存储未启用（reference_storage 恒关闭）。协议适配器 metadata 完整注册表
（需公网 URL / 自定义上传的协议）随后续批；本批覆盖 builtin 协议常见路径。
"""
from urllib.parse import urlparse

from ...kernel.errors import AppError
from .. import providerpreset

_ARK_VIDEO_PROTOCOLS = ("volcengine-ark-video", "volcengine-ark-agent-plan-video")
_REQUIRE_URL_PROTOCOLS = ("newapi-video", "newapi-channel-1", "newapi-channel-2",
                          "volcengine-ark-video", "volcengine-ark-agent-plan-video", "minimax-video")
_PREFER_URL_PROTOCOLS = ("chat-completion", "openai-response", "claude-api", "grok-image",
                         "volcengine-ark-image", "volcengine-ark-agent-plan-image", "xai-video",
                         "novita-video", "minimax-video", "newapi-video", "newapi-channel-1",
                         "newapi-channel-2", "volcengine-ark-video", "volcengine-ark-agent-plan-video")


def _is_ark_video_protocol(interface_type):
    return interface_type in _ARK_VIDEO_PROTOCOLS


def _is_seedance_video_config(config):
    model = (config.get("model") or "").lower()
    return "seedance" in model or "doubao-seedance" in model or _is_ark_plan_video_config(config)


def _is_ark_plan_video_config(config):
    return (config.get("interfaceType") or "") == "volcengine-ark-agent-plan-video"


def _is_grok_video_config(config):
    return (config.get("interfaceType") or "") == "grok-video"


def _is_opendesign_video_config(config):
    return providerpreset.is_opendesign_endpoint(config.get("baseUrl") or "")


def _managed_connection(config):
    return (config.get("credentialRef") or "") == "opendesign"


def _prefers_media_urls(interface_type, input_):
    if input_.get("mode") == "image" and input_.get("mask") is not None:
        return False
    if (interface_type or "").strip() in _PREFER_URL_PROTOCOLS:
        return True
    config = input_.get("config") or {}
    return _is_grok_video_config(config) or _is_seedance_video_config(config) or _is_ark_plan_video_config(config)


def _requires_opendesign_http_references(config):
    contract, ok = providerpreset.opendesign_video_contract(config.get("model") or "")
    return ok and contract.get("requiresHTTPReferences") and _is_opendesign_video_config(config)


def _hydration_policy(input_):
    config = input_.get("config") or {}
    interface_type = (config.get("interfaceType") or "").strip()
    mode = input_.get("mode")
    policy = {"manualURL": False, "requireURL": False, "preferURL": False, "preferHTTPS": False, "keepLocal": False}
    if _managed_connection(config) and mode in ("image", "video"):
        return {**policy, "keepLocal": True}
    if mode == "video" and _is_opendesign_video_config(config):
        return {**policy, "keepLocal": True}
    if interface_type == "full-video":
        return {**policy, "keepLocal": True}
    if _requires_opendesign_http_references(config):
        return {**policy, "keepLocal": True}
    # agnes 适配器自带媒体上传，是 builtin 里唯一显式声明传输方式的协议 → keepLocal。
    if interface_type == "agnes-video":
        return {**policy, "keepLocal": True}
    policy["preferURL"] = _prefers_media_urls(interface_type, input_)
    if _is_ark_video_protocol(interface_type):
        return {**policy, "preferHTTPS": True}
    if interface_type == "newapi-channel-1":
        policy["requireURL"] = False
        policy["preferURL"] = False
        return policy
    if interface_type in _REQUIRE_URL_PROTOCOLS:
        policy["requireURL"] = True
        policy["preferURL"] = True
    # agnes 适配器的元数据要求媒体走公网 URL。
    if interface_type == "agnes-video":
        policy["requireURL"] = True
        policy["preferURL"] = True
    if mode == "image" and input_.get("mask") is not None:
        policy["requireURL"] = False
        policy["preferURL"] = False
    return policy


def _adapter_media_transport(interface_type, kind):
    # builtin 适配器的媒体传输方式：仅 agnes 显式声明（image inline/video url/audio url）。
    if interface_type == "agnes-video":
        return {"image": "inline", "video": "url", "audio": "url"}.get(kind, "")
    return ""


def _policy_for_kind(input_, kind, policy):
    if policy["keepLocal"]:
        return policy
    config = input_.get("config") or {}
    interface_type = (config.get("interfaceType") or "").strip()
    if kind == "mask":
        if input_.get("mode") == "image" and interface_type == "openai-image":
            return {"manualURL": False, "requireURL": False, "preferURL": False, "preferHTTPS": False, "keepLocal": False}
        kind = "image"
    transport = _adapter_media_transport(interface_type, kind)
    if (config.get("channelId") or "") == "":
        override = (config.get("referenceMediaTransport") or {}).get(kind, "")
        if override != "" and override != "auto":
            transport = override
    policy = dict(policy)
    if transport == "inline":
        policy["requireURL"] = policy["preferURL"] = policy["preferHTTPS"] = False
    elif transport in ("url", "link"):
        policy["requireURL"] = policy["preferURL"] = True
        policy["preferHTTPS"] = False
        policy["manualURL"] = transport == "link"
    if kind == "video" and _is_byteplus_video_input(input_):
        policy["requireURL"] = policy["preferURL"] = True
        policy["preferHTTPS"] = False
    return policy


def _is_byteplus_video_input(input_):
    config = input_.get("config") or {}
    if not _is_ark_video_protocol(config.get("interfaceType") or ""):
        return False
    try:
        host = (urlparse((config.get("baseUrl") or "").strip()).hostname or "").lower().strip()
    except ValueError:
        return False
    return host == "ark.ap-southeast.bytepluses.com" or (
        host.startswith("ark.") and (host.endswith(".bytepluses.com") or host.endswith(".byteplusapi.com")))


def _https_url(url):
    try:
        address = urlparse((url or "").strip())
    except ValueError:
        return False
    return address.scheme == "https" and bool(address.hostname) and address.username is None and address.password is None


def _asset_url(url):
    try:
        address = urlparse((url or "").strip())
    except ValueError:
        return False
    return (address.scheme == "asset" and bool(address.hostname) and address.username is None
            and address.password is None and address.path == "" and address.query == "" and address.fragment == "")


def _reference_storage_enabled():
    # 本地模式对象存储未启用（reference_storage Enabled=False）；托管存储分支随后续批。
    return False


def validate_media_transport(input_):
    config = input_.get("config") or {}
    if _managed_connection(config):
        return
    for kind, transport in (config.get("referenceMediaTransport") or {}).items():
        if kind not in ("image", "video", "audio") or transport not in ("", "auto", "inline", "url", "link"):
            raise AppError(400, "参考素材传输方式无效，请重新选择", reason="invalid_reference_transport")
    _validate_byteplus_video_transport(input_)
    policy = _hydration_policy(input_)
    groups = [("参考图片", "image", input_.get("referenceImages") or []),
              ("参考视频", "video", input_.get("referenceVideos") or []),
              ("参考音频", "audio", input_.get("referenceAudios") or [])]
    if input_.get("mask") is not None:
        groups.append(("遮罩", "image", [input_["mask"]]))
    blocked, required = [], []
    for label, kind, items in groups:
        policy_kind = "mask" if label == "遮罩" else kind
        group_policy = _policy_for_kind(input_, policy_kind, policy)
        if not group_policy["requireURL"] or group_policy["keepLocal"]:
            continue
        for i, media in enumerate(items):
            storage_key = media.get("storageKey") or ""
            if kind == "video" and _is_byteplus_video_input(input_) and not storage_key.startswith("resource:"):
                continue
            if storage_key.startswith("resource:"):
                # 本地模式 resources 恒 local；对象存储未启用 → 不跳过。
                if not group_policy["manualURL"] and _reference_storage_enabled():
                    continue
            elif _https_url(media.get("url")):
                continue
            blocked.append(f"{label} {i + 1}")
            required.append({"kind": kind, "index": i, "mask": label == "遮罩"})
    if not blocked:
        return
    raise AppError(400, "当前渠道需要在线素材链接：" + "、".join(blocked) + "无法直接读取。请替换为可访问的 HTTPS 链接，或切换支持本地素材的渠道",
                   reason="reference_media_requires_url", details={"requiredReferences": required})


def _validate_byteplus_video_transport(input_):
    if not _is_byteplus_video_input(input_):
        return
    config = input_.get("config") or {}
    videos = input_.get("referenceVideos") or []
    if (config.get("channelId") or "") == "" and (config.get("referenceMediaTransport") or {}).get("video") == "inline" and videos:
        raise AppError(400, "BytePlus 参考视频不支持直接传素材，请将视频传输方式改为自动、对象存储或在线链接",
                       reason="invalid_reference_transport")
    policy = _policy_for_kind(input_, "video", _hydration_policy(input_))
    blocked, required = [], []
    for index, media in enumerate(videos):
        storage_key = media.get("storageKey") or ""
        if storage_key.startswith("resource:") and not policy["manualURL"]:
            if _reference_storage_enabled():
                continue
        if not storage_key.startswith("resource:") and (_https_url(media.get("url")) or _asset_url(media.get("url"))):
            continue
        blocked.append(f"参考视频 {index + 1}")
        required.append({"kind": "video", "index": index})
    if not blocked:
        return
    raise AppError(400, "BytePlus 无法直接读取本地参考视频：" + "、".join(blocked) + "。请改用可公开访问的 HTTPS 视频链接或 BytePlus 素材 ID（asset://），或切换支持本地视频的渠道。图片和音频可以继续使用本地文件",
                   reason="reference_media_requires_url", details={"requiredReferences": required})


def validate_task_media_transport(conn, user_id, input_):
    """任务级素材传输校验：无素材快路径 + 系统渠道 config 解析 + 逐项 validate_media_transport。"""
    references = (input_.get("referenceImages") or []) + (input_.get("referenceVideos") or []) + (input_.get("referenceAudios") or [])
    if not references and input_.get("mask") is None:
        return
    # 系统渠道 config 已在 gate12 渠道选择时重建（channelId/model 填服务端值）；此处直接校验传输。
    validate_media_transport(input_)