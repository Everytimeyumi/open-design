"""protocol 助手与 Seedance 约束。

GenerationRequest 用 dict 表示，键名即对外 JSON 字段名。
"""
import json


def obj(value):
    return value if isinstance(value, dict) else None


def merge_maps(primary, fallback):
    result = dict(fallback or {})
    result.update(primary or {})
    return result


def first_string(payload, *keys):
    payload = payload or {}
    for key in keys:
        value = payload.get(key)
        if isinstance(value, str) and value.strip() != "":
            return value.strip()
    return ""


def default_value(value, fallback):
    return fallback if (value or "").strip() == "" else value


def default_int(value, fallback):
    return fallback if value <= 0 else value


def copy_if(body, key, value):
    if (value or "").strip() != "":
        body[key] = value


def merge_extra(body, extra, *keys):
    extra = extra or {}
    for key in keys:
        if key in extra:
            body[key] = extra[key]


def compact_map(body):
    result = {}
    for key, value in body.items():
        if isinstance(value, bool):
            result[key] = value
        elif isinstance(value, str):
            if value.strip() != "":
                result[key] = value
        elif isinstance(value, int):
            if value > 0:
                result[key] = value
        elif value is None:
            continue
        else:
            result[key] = value
    return result


def media_value(media):
    return default_value(media.get("url", ""), media.get("dataUrl", ""))


def media_role(media, fallback):
    return default_value((media.get("role") or "").strip(), fallback)


def split_video_images(images):
    first_frames, last_frames, references, unspecified = [], [], [], []
    for image in images or []:
        role = (image.get("role") or "").strip()
        if role == "first_frame":
            first_frames.append(image)
        elif role == "last_frame":
            last_frames.append(image)
        elif role == "reference_image":
            references.append(image)
        else:
            unspecified.append(image)
    return first_frames + last_frames, references, unspecified


def ordered_frame_images(images):
    frames, _, unspecified = split_video_images(images)
    if not frames:
        return unspecified
    return frames + unspecified


def has_video_image_role(images, role):
    return any((image.get("role") or "").strip() == role for image in images or [])


def media_values(values):
    result = []
    for value in values or []:
        item = media_value(value)
        if item != "":
            result.append(item)
    return result


def media_from_array(value, capability):
    values = value if isinstance(value, list) else []
    result = []
    kind = capability
    for item in values:
        if isinstance(item, str) and item.strip() != "":
            result.append({"url": item.strip(), "kind": kind})
            continue
        if isinstance(item, dict):
            if capability == "image":
                v = first_string(item, "b64_json", "data")
                if v != "":
                    if not v.startswith("data:"):
                        v = "data:image/png;base64," + v
                    result.append({"dataUrl": v, "kind": kind})
                    continue
            v = first_string(item, "url", "image_url", "video_url", "audio_url")
            if v != "":
                result.append({"url": v, "kind": kind})
    return result


def data_mime(value):
    if value.startswith("data:"):
        index = value.find(";")
        if index > 5:
            return value[5:index]
    return "application/octet-stream"


def data_payload(value):
    if value.startswith("data:"):
        index = value.find(",")
        if index >= 0:
            return value[index + 1:]
    return value


def gemini_veo_videos(response):
    if response is None:
        return None
    containers = [response]
    for key in ("generateVideoResponse", "generate_video_response"):
        nested = obj(response.get(key))
        if nested is not None:
            containers.append(nested)
    result = []
    for container in containers:
        for key in ("generatedVideos", "generated_videos", "generatedSamples", "generated_samples", "videos"):
            items = container.get(key)
            for item in items if isinstance(items, list) else []:
                entry = obj(item) or {}
                video = obj(entry.get("video")) or entry
                value = first_string(video, "uri", "url", "videoUri", "video_url")
                if value != "":
                    result.append({"url": value, "kind": "video"})
    return result


def normalize_status(raw):
    s = (raw or "").strip().lower()
    if s in ("queued", "pending", "created", "submitted", "in_queue", "task_status_queued", "preparing", "queueing", "scheduing"):
        return "pending"
    if s in ("running", "processing", "in_progress", "executing", "task_status_running"):
        return "processing"
    if s in ("succeeded", "success", "succeed", "completed", "complete", "done", "task_status_succeed", "finish", "finished"):
        return "succeeded"
    if s in ("cancelled", "canceled", "aborted"):
        return "cancelled"
    if s in ("failed", "fail", "failure", "error", "expired", "task_status_fail"):
        return "failed"
    return ""


def decode_object(body):
    try:
        payload = json.loads(body)
    except (ValueError, TypeError) as e:
        raise ProtocolError(f"protocol response is not JSON: {e}")
    if not isinstance(payload, dict):
        raise ProtocolError("protocol response is not JSON: not an object")
    return payload


class ProtocolError(Exception):
    pass


def path_value(payload, path):
    current = payload
    for part in path.split("."):
        if isinstance(current, dict):
            current = current.get(part)
        elif isinstance(current, list):
            try:
                current = current[int(part)]
            except (ValueError, IndexError):
                return None
        else:
            return None
    return current


def first_path_value(payload, *paths):
    for path in paths:
        if "*" in path:
            continue
        value = path_value(payload, path)
        if isinstance(value, str) and value.strip() != "":
            return value.strip()
    return ""


def attach_last_frame_metadata(references, payload):
    if not references:
        return
    last_frame_url = first_path_value(
        payload,
        "last_frame_url", "lastFrameUrl",
        "content.last_frame_url", "content.lastFrameUrl",
        "data.last_frame_url", "data.lastFrameUrl",
        "data.0.last_frame_url", "data.0.lastFrameUrl",
        "content.0.last_frame_url", "content.0.lastFrameUrl",
        "output.0.last_frame_url", "output.0.lastFrameUrl",
        "metadata.last_frame_url", "metadata.lastFrameUrl",
        "output.last_frame_url", "output.lastFrameUrl",
        "result.last_frame_url", "result.lastFrameUrl",
        "task.last_frame_url", "task.lastFrameUrl",
    )
    if last_frame_url == "":
        return
    for reference in references:
        if reference.get("metadata") is None:
            reference["metadata"] = {}
        if "last_frame_url" not in reference["metadata"]:
            reference["metadata"]["last_frame_url"] = last_frame_url


def _extra(r):
    return r.get("extra") or {}


def is_seedance_constraint_plugin_id(pid):
    return pid in ("volcengine-ark-seedance", "volcengine-ark-video", "volcengine-ark-agent-plan-video", "seedance-videos-compatible")


def has_explicit_task_type_constraints(r):
    return _extra(r).get("taskTypeConstraints") is True


def is_seedance25_constraint_model(r):
    if _extra(r).get("taskTypeConstraints") is True:
        return True
    m = (r.get("model") or "").lower()
    return m.endswith("seedance-2.5") or "seedance-2.5-" in m or m.endswith("seedance-2-5") or "seedance-2-5-" in m


def normalize_video_draft_task_options(r):
    r = dict(r)
    extra = dict(_extra(r))
    r["extra"] = extra
    output = dict(r.get("output") or {})
    draft_task_id = extra.get("draft_task_id")
    if isinstance(draft_task_id, str) and draft_task_id.strip() != "":
        r["operation"] = "draft_to_final"
        r["prompt"] = ""
        r["images"] = None
        r["videos"] = None
        r["audios"] = None
        r["inputs"] = None
        extra.pop("draft", None)
        output["aspectRatio"], output["duration"], output["resolution"] = r.get("aspectRatio", ""), r.get("duration", 0), r.get("resolution", "")
        r["output"] = output
        return r
    if extra.get("draft") is True:
        r["resolution"] = "480p"
    output["aspectRatio"], output["duration"], output["resolution"] = r.get("aspectRatio", ""), r.get("duration", 0), r.get("resolution", "")
    r["output"] = output
    return r


def normalize_seedance_task_options(r):
    if is_seedance25_constraint_model(r):
        locked = any(m.get("role") in ("first_frame", "last_frame") for m in r.get("images") or [])
        if r.get("videos"):
            op = r.get("operation")
            if op == "extend":
                locked = True
            elif op in ("inpaint", "replace_element", "style_transfer"):
                locked = True
                r["duration"] = -1
        if locked:
            r["aspectRatio"] = "adaptive"
    return normalize_video_draft_task_options(r)


def apply_manifest_task_options(manifest_id, r):
    if is_seedance_constraint_plugin_id(manifest_id) or (r.get("capability") == "video" and has_explicit_task_type_constraints(r)):
        return normalize_seedance_task_options(r)
    if r.get("capability") == "video":
        return normalize_video_draft_task_options(r)
    return r


def seedance_omni_task_type(r):
    if not is_seedance25_constraint_model(r):
        return ""
    op = r.get("operation")
    if op == "reference_to_video":
        return "reference"
    if op == "extend" and r.get("videos"):
        return "extend"
    if op in ("inpaint", "replace_element", "style_transfer") and r.get("videos"):
        return "edit"
    return ""


def apply_seedance_body_fields(body, r):
    extra = _extra(r)
    draft_task_id = extra.get("draft_task_id")
    if isinstance(draft_task_id, str) and draft_task_id.strip() != "":
        did = draft_task_id.strip()
        draft_content = [{"type": "draft_task", "draft_task": {"id": did}}]
        body["content"] = draft_content
        inp = obj(body.get("input"))
        if inp is not None:
            inp["content"] = draft_content
            inp["draft_task_id"] = did
            inp.pop("prompt", None)
            inp.pop("media", None)
        parameters = obj(body.get("parameters"))
        if parameters is not None:
            for key in ("ratio", "aspect_ratio", "duration", "generate_audio", "draft", "omni_reference_task_type"):
                parameters.pop(key, None)
        for key in ("prompt", "images", "image_urls", "videos", "video_urls", "audios", "audio_urls", "ratio", "aspect_ratio", "size", "duration", "seconds", "generate_audio", "draft", "omni_reference_task_type"):
            body.pop(key, None)
        return
    kind = seedance_omni_task_type(r)
    if kind != "":
        body["omni_reference_task_type"] = kind
        parameters = obj(body.get("parameters"))
        if parameters is not None:
            parameters["omni_reference_task_type"] = kind
    if is_seedance25_constraint_model(r) and (has_explicit_task_type_constraints(r) or r.get("duration") == -1 or r.get("aspectRatio") == "adaptive"):
        if r.get("aspectRatio") == "adaptive":
            for key in ("ratio", "aspect_ratio", "size"):
                if key in body:
                    body[key] = "adaptive"
            parameters = obj(body.get("parameters"))
            if parameters is not None and "ratio" in parameters:
                parameters["ratio"] = "adaptive"
        if r.get("duration") == -1:
            if "duration" in body:
                body["duration"] = -1
            if "seconds" in body:
                body["seconds"] = "-1"
            parameters = obj(body.get("parameters"))
            if parameters is not None and "duration" in parameters:
                parameters["duration"] = -1
    if extra.get("draft") is True:
        body["draft"] = True
        if "resolution" in body:
            body["resolution"] = "480p"
        parameters = obj(body.get("parameters"))
        if parameters is not None:
            parameters["draft"] = True
            parameters["resolution"] = "480P"
    if extra.get("return_last_frame") is True:
        body["return_last_frame"] = True
        parameters = obj(body.get("parameters"))
        if parameters is not None:
            parameters["return_last_frame"] = True


def apply_image_sequential_body_fields(body, r):
    max_images = _extra(r).get("sequential_image_generation_max")
    if isinstance(max_images, int) and not isinstance(max_images, bool) and max_images > 1:
        if "sequential_image_generation" not in body:
            body["sequential_image_generation"] = "auto"
        if "sequential_image_generation_options" not in body:
            body["sequential_image_generation_options"] = {"max_images": max_images}


def wrap_builtin_create(info, capability, create):
    if create is None:
        return None

    def wrapped(r):
        if capability == "video":
            r = apply_manifest_task_options(info["id"], r)
        spec = create(r)
        if capability == "video" and isinstance(spec.get("body"), dict):
            apply_seedance_body_fields(spec["body"], r)
        return spec

    return wrapped