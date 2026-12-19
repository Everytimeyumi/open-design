"""外部客户端模型配置红移/保留矩阵。

外部工作区回读配置时密钥一律清空（含用户自有渠道，非仅托管 OpenDesign），并按清空前
的内容补 hasApiKey/hasSecretKey 标记；写回时保留已存密钥、剥离回读标记。
"""

_OPENDESIGN_CHANNEL_ID = "opendesign"


def external_secret_field(k: str) -> bool:
    n = k.lower().replace("_", "").replace("-", "")
    return (
        ("apikey" in n and not n.startswith("has"))
        or "secret" in n
        or "password" in n
        or n in ("token", "authorization", "cookie", "accesskey", "privatekey",
                 "headers", "customheaders", "devicecode")
    )


def redact_external_config(config):
    if config is None:
        return None

    def redact(value):
        if isinstance(value, dict):
            out = {}
            for k, x in value.items():
                out[k] = "" if external_secret_field(k) else redact(x)
            return out
        if isinstance(value, list):
            return [redact(x) for x in value]
        return value

    return redact(config)


def _external_secret_value(value) -> bool:
    return isinstance(value, str) and value.strip() != ""


def mark_external_credential_state(redacted, stored):
    channels = redacted.get("channels")
    if not isinstance(channels, list):
        return redacted
    stored_by_id = {}
    stored_channels = stored.get("channels")
    if isinstance(stored_channels, list):
        for raw in stored_channels:
            if isinstance(raw, dict):
                cid = raw.get("id")
                if isinstance(cid, str) and cid != "":
                    stored_by_id[cid] = raw
    for raw in channels:
        if not isinstance(raw, dict):
            continue
        cid = raw.get("id")
        cid = cid if isinstance(cid, str) else ""
        # 托管渠道的标记由托管侧红移逻辑按托管状态给出，这里不能替它下结论。
        if cid == _OPENDESIGN_CHANNEL_ID:
            continue
        source = stored_by_id.get(cid)
        if source is None:
            continue
        if _external_secret_value(source.get("apiKey")):
            raw["hasApiKey"] = True
        if _external_secret_value(source.get("secretKey")):
            raw["hasSecretKey"] = True
    redacted["channels"] = channels
    return redacted


def strip_external_credential_state(config):
    config.pop("hasApiKey", None)
    config.pop("hasSecretKey", None)
    for value in config.values():
        if isinstance(value, dict):
            strip_external_credential_state(value)
        elif isinstance(value, list):
            for item in value:
                if isinstance(item, dict):
                    strip_external_credential_state(item)


def preserve_external_config_secrets(incoming, existing):
    strip_external_credential_state(incoming)
    for key, old in existing.items():
        if external_secret_field(key):
            present = key in incoming
            value = incoming.get(key)
            if not present or value == "" or value is None:
                incoming[key] = old
            continue
        if isinstance(old, dict):
            nxt = incoming.get(key)
            if isinstance(nxt, dict):
                preserve_external_config_secrets(nxt, old)
        elif isinstance(old, list):
            nxt = incoming.get(key)
            nxt = nxt if isinstance(nxt, list) else []
            for item in nxt:
                if not isinstance(item, dict):
                    continue
                cid = item.get("id")
                cid = cid if isinstance(cid, str) else ""
                if cid == "":
                    continue
                for old_item in old:
                    if isinstance(old_item, dict) and old_item.get("id") == cid:
                        preserve_external_config_secrets(item, old_item)
                        break