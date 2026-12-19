"""模型配置域：provider 配置读写 + providerpreset 判定 + opendesign 本地红移/保留。

磁盘信封 {schemaVersion:2, encryptedConfig}；文档 schemaVersion 1 + revision CAS；
内置 opendesign 预设合并/托管视频图片路由数据覆写/密钥保留/备份旋转/健康状态。
外部客户端红移/保留矩阵见 modelconfig_external（B5b-1）；capability 草稿归一随 B5b-2。
"""
import copy
import json
import os
import re
import tempfile

from ..kernel.json_wire import canonical_json
from . import localcrypto, modelconfig_external, providerpreset

REDACTED = "__OPENDESIGN_REDACTED__"
CHANNEL_ID = "opendesign"
CREDENTIAL_REF = "opendesign"
CONFIG_FILE = "local-model-config.json"
SCHEMA_VERSION = 1
_PRESET_DIR = os.path.join(os.path.dirname(__file__), "..", "runtime", "presets")


class ConfigError(Exception):
    pass


class RevisionConflict(Exception):
    pass


def _load_json(name):
    with open(os.path.join(_PRESET_DIR, name), encoding="utf-8") as handle:
        return json.load(handle)


def _builtin_channels():
    # 官方算力通道（opendesign）已下线：不再内置任何托管渠道预设。
    # 用户自己的渠道（插件服务商、自定义地址）不受影响。
    return []


def _builtin_preset_versions():
    return {preset["id"]: preset["presetVersion"] for preset in _builtin_channels()}


def _video_contract(model):
    model = (model or "").strip().lower()
    for contract in _load_json("video_contracts.json"):
        for name in contract["models"]:
            if model == name or (contract.get("allowSuffix") and model.startswith(name + "-")):
                return contract
    return None


def _image_contract(model):
    model = (model or "").strip()
    for contract in _load_json("image_contracts.json"):
        if model.lower() == contract["model"].lower():
            return contract
    return None


def _hosted_media_profile(base_url, model):
    if not providerpreset.is_opendesign_endpoint(base_url):
        return None
    contract = _image_contract(model)
    if contract:
        return "image", contract["protocol"]
    contract = _video_contract(model)
    if not contract:
        return None
    return "video", contract["protocol"]


def _channel_model_ids(value):
    if not isinstance(value, list):
        return []
    ids = []
    for item in value:
        if isinstance(item, str) and item.strip():
            ids.append(item.strip())
    return ids


def _declared_video_profile(profile):
    config = profile.get("capabilityConfig")
    video = config.get("video") if isinstance(config, dict) else None
    refs = video.get("references") if isinstance(video, dict) else None
    duration = video.get("duration") if isinstance(video, dict) else None
    operations = video.get("operations") if isinstance(video, dict) else None
    if profile.get("capability") != "video" or not isinstance(refs, dict) \
            or not isinstance(duration, dict) or not isinstance(operations, list) or not operations:
        return False
    for key in ("maxImages", "maxVideos", "maxAudios"):
        number = refs.get(key)
        if isinstance(number, bool) or not isinstance(number, (int, float)) or number < 0:
            return False
    if duration.get("selection") not in ("range", "enum"):
        return False
    for key in ("generateAudio", "watermark"):
        control = video.get(key)
        if not isinstance(control, dict) or not isinstance(control.get("supported"), bool) \
                or not isinstance(control.get("default"), bool):
            return False
    return True


def _overlay_hosted_profiles(channel):
    base_url = channel.get("baseUrl")
    base_url = base_url if isinstance(base_url, str) else ""
    profiles = channel.get("modelProfiles")
    profiles = profiles if isinstance(profiles, list) else []
    seen = set()
    nxt = []
    for raw in profiles:
        if not isinstance(raw, dict):
            continue
        model = raw.get("model")
        model = model.strip() if isinstance(model, str) else ""
        if not model:
            continue
        seen.add(model)
        version = raw.get("videoCapabilitiesVersion")
        if isinstance(version, str) and version.strip() and _declared_video_profile(raw):
            nxt.append(raw)
            continue
        hosted = _hosted_media_profile(base_url, model)
        if hosted:
            overlaid = dict(raw)
            overlaid["capability"], overlaid["protocol"] = hosted
            nxt.append(overlaid)
            continue
        nxt.append(raw)
    for model in _channel_model_ids(channel.get("models")):
        if model in seen:
            continue
        hosted = _hosted_media_profile(base_url, model)
        if hosted:
            nxt.append({"model": model, "capability": hosted[0], "protocol": hosted[1]})
    channel["modelProfiles"] = nxt
    return channel


def _preset_channel_map(preset, local):
    local = local or {}
    models = []
    profiles = []
    preset_models = set()
    for profile in preset.get("models", []):
        models.append(profile["model"])
        preset_models.add(profile["model"])
        profiles.append({"model": profile["model"], "capability": profile["capability"],
                         "protocol": profile["protocol"],
                         "capabilityConfig": json.loads(profile["capabilityConfig"])
                         if isinstance(profile["capabilityConfig"], str) else profile["capabilityConfig"]})
    local_models = local.get("models")
    if isinstance(local_models, list):
        for value in local_models:
            if isinstance(value, str) and value and value not in preset_models and value not in models:
                models.append(value)
    local_profiles = local.get("modelProfiles")
    if isinstance(local_profiles, list):
        for value in local_profiles:
            if not isinstance(value, dict):
                continue
            model = value.get("model")
            model = model if isinstance(model, str) else ""
            if model and model not in preset_models:
                profiles.append(value)
    preset_base = providerpreset.configured_opendesign_base_url() if preset["id"] == CHANNEL_ID else preset["baseUrl"]
    result = {"id": preset["id"], "name": preset["displayName"], "baseUrl": preset_base,
              "apiFormat": preset["catalogProtocol"], "scope": "user", "pinned": preset["pinned"],
              "presetVersion": preset["presetVersion"], "models": models, "modelProfiles": profiles,
              "apiKey": "", "secretKey": "", "headers": [], "enabled": True}
    for key in ("apiKey", "secretKey", "headers", "enabled"):
        if key in local:
            result[key] = local[key]
    return result


def merge_builtin_presets(config):
    result = copy.deepcopy(config) if config else {}
    channels = {}
    order = []
    raw_channels = result.get("channels")
    if isinstance(raw_channels, list):
        for raw in raw_channels:
            if not isinstance(raw, dict):
                continue
            cid = raw.get("id")
            if not isinstance(cid, str) or not cid:
                continue
            channels[cid] = raw
            order.append(cid)
    for preset in _builtin_channels():
        merged = _preset_channel_map(preset, channels.get(preset["id"]))
        channels[preset["id"]] = merged
        if preset["id"] not in order:
            order.insert(0, preset["id"])
    result["channels"] = [_overlay_hosted_profiles(channels[cid]) for cid in order if channels.get(cid)]
    return result


def redact_opendesign_config(config, managed):
    if config is None:
        return config
    redacted = copy.deepcopy(config)
    channels = redacted.get("channels")
    if not isinstance(channels, list):
        channels = []
    for index, raw in enumerate(channels):
        if not isinstance(raw, dict) or raw.get("id") != CHANNEL_ID:
            continue
        api_key = raw.get("apiKey")
        secret_key = raw.get("secretKey")
        has_key = (isinstance(api_key, str) and api_key.strip()) or \
            (isinstance(secret_key, str) and secret_key.strip()) or managed
        raw["apiKey"] = ""
        raw["secretKey"] = ""
        if managed:
            raw["credentialRef"] = CREDENTIAL_REF
            raw["hasApiKey"] = True
        elif has_key:
            raw["hasApiKey"] = True
        raw.pop("encryptedApiKey", None)
        raw.pop("deviceCode", None)
        raw.pop("device_code", None)
        channels[index] = raw
    redacted["channels"] = channels
    return redacted


def _find_channel(channels, cid):
    if isinstance(channels, list):
        for raw in channels:
            if isinstance(raw, dict) and raw.get("id") == cid:
                return raw
    return None


def preserve_managed_channel(incoming, existing, managed):
    if incoming is None:
        return
    incoming_channels = incoming.get("channels")
    incoming_channels = incoming_channels if isinstance(incoming_channels, list) else []
    existing_channels = existing.get("channels") if isinstance(existing, dict) else None
    opendesign = _find_channel(existing_channels, CHANNEL_ID)
    found = False
    for index, raw in enumerate(incoming_channels):
        if not isinstance(raw, dict) or raw.get("id") != CHANNEL_ID:
            continue
        found = True
        raw.pop("deviceCode", None)
        raw.pop("device_code", None)
        raw.pop("encryptedApiKey", None)
        if opendesign is not None:
            raw["models"] = opendesign.get("models")
            raw["modelProfiles"] = opendesign.get("modelProfiles")
            base_url = opendesign.get("baseUrl")
            if isinstance(base_url, str) and base_url.strip():
                raw["baseUrl"] = opendesign["baseUrl"]
        if managed:
            raw["apiKey"] = ""
            raw["secretKey"] = ""
            raw["credentialRef"] = CREDENTIAL_REF
        elif opendesign is not None:
            incoming_key = raw.get("apiKey")
            if incoming_key == "" or incoming_key == REDACTED:
                if "apiKey" in opendesign:
                    raw["apiKey"] = opendesign["apiKey"]
            incoming_secret = raw.get("secretKey")
            if incoming_secret == "" or incoming_secret == REDACTED:
                if "secretKey" in opendesign:
                    raw["secretKey"] = opendesign["secretKey"]
        incoming_channels[index] = raw
    if not found and opendesign is not None:
        cloned = copy.deepcopy(opendesign)
        cloned.pop("deviceCode", None)
        cloned.pop("device_code", None)
        cloned.pop("encryptedApiKey", None)
        if managed:
            cloned["apiKey"] = ""
            cloned["secretKey"] = ""
            cloned["credentialRef"] = CREDENTIAL_REF
        incoming_channels = [cloned] + incoming_channels
    incoming["channels"] = incoming_channels


def _is_secret_key(key):
    key = key.strip().lower().replace("_", "")
    return key in ("apikey", "secretkey", "token", "secret") \
        or key.endswith("token") or key.endswith("secret")


def _is_redacted_marker(value):
    return isinstance(value, str) and value == REDACTED


def _usable_stored_secret(value):
    if value is None or _is_redacted_marker(value):
        return False
    return not isinstance(value, str) or value != ""


def _fmt_sprint(value):
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float) and value == int(value):
        return str(int(value))
    return str(value)


def redact_secrets(value):
    if isinstance(value, dict):
        for key, child in list(value.items()):
            if key == "headers":
                headers = child if isinstance(child, list) else []
                for raw in headers:
                    if isinstance(raw, dict) and raw.get("value") is not None and raw.get("value") != "":
                        raw["value"] = REDACTED
                continue
            if _is_secret_key(key) and child is not None and _fmt_sprint(child) != "":
                value[key] = REDACTED
                continue
            redact_secrets(child)
    elif isinstance(value, list):
        for child in value:
            redact_secrets(child)


def _object_string_id(value):
    if not isinstance(value, dict):
        return "", False, True
    if "id" not in value:
        return "", False, True
    raw = value["id"]
    if not isinstance(raw, str) or raw == "":
        return "", True, False
    return raw, True, True


def _inspect_array_identity(items):
    seen = {}
    keyed = duplicate = invalid = False
    for item in items or []:
        cid, has, valid = _object_string_id(item)
        if not has:
            continue
        if not valid:
            invalid = True
            continue
        keyed = True
        seen[cid] = seen.get(cid, 0) + 1
        if seen[cid] > 1:
            duplicate = True
    return keyed, duplicate, invalid


def _contains_redacted_secret(value):
    if isinstance(value, dict):
        for key, child in value.items():
            if key.lower() == "headers":
                if isinstance(child, list):
                    for raw in child:
                        if isinstance(raw, dict) and _is_redacted_marker(raw.get("value")):
                            return True
                elif isinstance(child, dict):
                    for raw in child.values():
                        if _is_redacted_marker(raw):
                            return True
                continue
            if _is_secret_key(key) and _is_redacted_marker(child):
                return True
            if _contains_redacted_secret(child):
                return True
        return False
    if isinstance(value, list):
        return any(_contains_redacted_secret(child) for child in value)
    return False


def _preserve_secret_list(nxt, previous):
    if not _contains_redacted_secret(nxt):
        return
    keyed, duplicate, invalid = _inspect_array_identity(nxt)
    if invalid or duplicate:
        raise ConfigError("本地模型配置包含无效或重复的渠道 ID")
    stored_keyed, stored_duplicate, _ = _inspect_array_identity(previous)
    if keyed and stored_duplicate:
        raise ConfigError("本地模型配置包含无效或重复的渠道 ID")
    positional = not keyed and not stored_keyed
    previous_by_id = {}
    if keyed:
        for item in previous or []:
            cid, has, valid = _object_string_id(item)
            if has and valid:
                previous_by_id[cid] = item
    for index, value in enumerate(nxt):
        old = None
        cid, has, valid = _object_string_id(value)
        if has and valid:
            old = previous_by_id.get(cid)
        elif positional and index < len(previous or []):
            old = previous[index]
        preserve_secrets(value, old)


def preserve_secrets(incoming, existing):
    if isinstance(incoming, dict):
        previous = existing if isinstance(existing, dict) else None
        for key, value in list(incoming.items()):
            if key == "headers":
                incoming_headers = value if isinstance(value, list) else []
                old_headers = (previous or {}).get(key)
                old_headers = old_headers if isinstance(old_headers, list) else []
                for raw in incoming_headers:
                    if not isinstance(raw, dict) or raw.get("value") != REDACTED:
                        continue
                    matched = False
                    for old in old_headers:
                        if isinstance(old, dict) \
                                and _fmt_sprint(raw.get("name")).lower() == _fmt_sprint(old.get("name")).lower() \
                                and _usable_stored_secret(old.get("value")):
                            raw["value"] = old["value"]
                            matched = True
                            break
                    if not matched:
                        raise ConfigError("本地模型配置包含无法对应的脱敏密钥，请重新填写该密钥")
                continue
            if _is_secret_key(key) and _is_redacted_marker(value):
                if previous is None or key not in previous or not _usable_stored_secret(previous[key]):
                    raise ConfigError("本地模型配置包含无法对应的脱敏密钥，请重新填写该密钥")
                incoming[key] = previous[key]
                continue
            old = previous.get(key) if previous is not None else None
            preserve_secrets(value, old)
        return
    if isinstance(incoming, list):
        previous = existing if isinstance(existing, list) else []
        _preserve_secret_list(incoming, previous)


def _json_non_negative_int(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    if isinstance(value, float):
        n = int(value)
        if value != n or n < 0:
            return None
        return n
    return None


def decode_provider_document(body):
    """返回 (document, legacy)。错误以 ConfigError 抛出（路由层映射 500）。"""
    text = (body or b"").strip() if isinstance(body, bytes) else (body or "").strip()
    if not text:
        raise ConfigError("本地模型配置损坏")
    try:
        raw = json.loads(text)
    except ValueError:
        raise ConfigError("本地模型配置必须是有效 JSON")
    if not isinstance(raw, dict):
        raise ConfigError("本地模型配置必须是 JSON 对象")
    if "schemaVersion" in raw:
        schema_version = _json_non_negative_int(raw.get("schemaVersion"))
        if schema_version is None or schema_version != SCHEMA_VERSION:
            raise ConfigError("本地模型配置损坏")
        if "revision" not in raw or raw["revision"] is None:
            raise ConfigError("本地模型配置损坏")
        revision = _json_non_negative_int(raw["revision"])
        if revision is None:
            raise ConfigError("本地模型配置损坏")
        config = raw.get("config")
        if not isinstance(config, dict):
            raise ConfigError("本地模型配置损坏")
        document = {"schemaVersion": SCHEMA_VERSION, "revision": revision,
                    "presetVersions": raw.get("presetVersions") or _builtin_preset_versions(),
                    "config": config}
        assistant = raw.get("assistantDefaultAuthorization")
        if isinstance(assistant, str) and assistant:
            document["assistantDefaultAuthorization"] = assistant
        return document, False
    return {"schemaVersion": SCHEMA_VERSION, "revision": 0,
            "presetVersions": _builtin_preset_versions(), "config": raw}, True


def _new_provider_state(config, revision):
    return {"schemaVersion": SCHEMA_VERSION, "revision": revision,
            "presetVersions": _builtin_preset_versions(), "config": config}


def _effective_provider_state(document):
    return {"schemaVersion": SCHEMA_VERSION, "revision": document["revision"],
            "presetVersions": _builtin_preset_versions(),
            "config": merge_builtin_presets(document["config"])}


class ProviderConfig:
    def __init__(self, data_dir):
        self.data_dir = os.path.realpath(data_dir)

    def _path(self):
        return os.path.join(self.data_dir, CONFIG_FILE)

    def _backup_path(self):
        return self._path() + ".bak"

    def _encode_stored_document(self, document):
        body = canonical_json(document)
        ciphertext = localcrypto.encrypt(self.data_dir, body)
        return canonical_json({"schemaVersion": 2, "encryptedConfig": ciphertext})

    def _decode_stored_document(self, body):
        try:
            envelope = json.loads(body)
        except ValueError:
            raise ConfigError("本地模型配置损坏")
        if not isinstance(envelope, dict):
            raise ConfigError("本地模型配置损坏")
        encrypted = envelope.get("encryptedConfig", "")
        if not isinstance(encrypted, str):
            raise ConfigError("本地模型配置损坏")
        schema_version = envelope.get("schemaVersion", 0)
        if isinstance(schema_version, bool) or not isinstance(schema_version, (int, float)):
            raise ConfigError("本地模型配置损坏")
        if encrypted == "":
            if schema_version == 2:
                raise ConfigError("本地模型配置密文缺失")
            return decode_provider_document(body)
        plain = localcrypto.decrypt(self.data_dir, encrypted)
        return decode_provider_document(plain)

    def _write_document(self, document):
        canonical = self._encode_stored_document(document)
        os.makedirs(self.data_dir, 0o700, exist_ok=True)
        os.chmod(self.data_dir, 0o700)
        fd, tmp_name = tempfile.mkstemp(prefix=".local-model-config-", dir=self.data_dir)
        try:
            os.fchmod(fd, 0o600)
            os.write(fd, canonical.encode("utf-8"))
            os.fsync(fd)
            os.close(fd)
            self._rotate_backup()
            os.rename(tmp_name, self._path())
            os.chmod(self._path(), 0o600)
            dir_fd = os.open(self.data_dir, os.O_RDONLY)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
        finally:
            if os.path.exists(tmp_name):
                os.remove(tmp_name)

    def _rotate_backup(self):
        try:
            with open(self._path(), "rb") as handle:
                source = handle.read()
        except FileNotFoundError:
            return
        try:
            document, _ = self._decode_stored_document(source)
        except (ConfigError, localcrypto.CryptoError):
            return
        canonical = self._encode_stored_document(document)
        fd, tmp_name = tempfile.mkstemp(prefix=".local-model-config-backup-", dir=self.data_dir)
        try:
            os.fchmod(fd, 0o600)
            os.write(fd, canonical.encode("utf-8"))
            os.fsync(fd)
            os.close(fd)
            os.rename(tmp_name, self._backup_path())
        finally:
            if os.path.exists(tmp_name):
                os.remove(tmp_name)

    def _load_document(self):
        try:
            with open(self._path(), "rb") as handle:
                body = handle.read()
        except FileNotFoundError:
            try:
                with open(self._backup_path(), "rb") as handle:
                    backup = handle.read()
            except FileNotFoundError:
                return _new_provider_state({}, 0), "default"
            document, _ = self._decode_stored_document(backup)
            return document, "recovered"
        try:
            document, migrated = self._decode_stored_document(body)
        except (ConfigError, localcrypto.CryptoError):
            try:
                with open(self._backup_path(), "rb") as handle:
                    backup = handle.read()
            except FileNotFoundError:
                raise ConfigError("本地模型配置损坏且无可用备份")
            document, _ = self._decode_stored_document(backup)
            return document, "recovered"
        if migrated:
            self._write_document(document)
            return document, "migrated"
        return document, "ready"

    def _load_primary_document(self):
        try:
            with open(self._path(), "rb") as handle:
                body = handle.read()
        except FileNotFoundError:
            document, _ = self._load_document()
            return document
        document, _ = self._decode_stored_document(body)
        return document

    def load_effective(self):
        document, health = self._load_document()
        return _effective_provider_state(document), health

    def _save(self, body, existing_document):
        if isinstance(body, str):
            body = body.encode("utf-8")
        if len(body) == 0 or len(body) > 2 << 20:
            raise ConfigError("本地模型配置大小无效")
        incoming_document, _ = decode_provider_document(body)
        incoming = incoming_document["config"]
        if incoming is None:
            raise ConfigError("本地模型配置必须是 JSON 对象")
        if existing_document.get("config") is not None:
            preserve_secrets(incoming, existing_document["config"])
        revision = existing_document["revision"]
        if incoming != existing_document.get("config"):
            revision += 1
        document = _new_provider_state(incoming, revision)
        if existing_document.get("assistantDefaultAuthorization"):
            document["assistantDefaultAuthorization"] = existing_document["assistantDefaultAuthorization"]
        self._write_document(document)
        return revision

    def save(self, body):
        existing = self._load_primary_document()
        return self._save(body, existing)

    def save_revision(self, body, expected_revision):
        existing = self._load_primary_document()
        if existing["revision"] != expected_revision:
            raise RevisionConflict("本地模型配置已被其他写入更新")
        return self._save(body, existing)


def preserve_managed_model_config(raw_config, provider_config, external=False):
    if not isinstance(raw_config, dict):
        return raw_config
    incoming = copy.deepcopy(raw_config)
    try:
        effective, _ = provider_config.load_effective()
        existing = effective["config"]
    except (ConfigError, localcrypto.CryptoError):
        existing = {}
    if external:
        modelconfig_external.preserve_external_config_secrets(incoming, existing)
    preserve_managed_channel(incoming, existing, False)
    return json.loads(canonical_json(incoming))