"""时间线渲染计划编译。

纯计算：timeline v2 快照 → 版本化语义渲染计划（selection/order/gaps/duration/mute/gain/fades/subtitles/output）。
源 ID 只接受不透明标识（resource:/node id），不接受原生路径。错误一律 400（参数非法）。
"""
from ..kernel.errors import AppError

PLAN_VERSION = 1
PROJECT_VERSION = 2
DEFAULT_WIDTH, DEFAULT_HEIGHT, DEFAULT_FPS, DEFAULT_SAMPLE_RATE = 1920, 1080, 30, 44100
MAX_WIDTH, MAX_HEIGHT, MIN_FPS, MAX_FPS = 7680, 4320, 1, 120
MIN_SAMPLE_RATE, MAX_SAMPLE_RATE = 8000, 96000
MAX_DURATION_MS = 12 * 60 * 60 * 1000
DURATION_TOLERANCE_MS = 100
KIND_VIDEO, KIND_IMAGE, KIND_AUDIO, KIND_SUBTITLE, KIND_GAP = "video", "image", "audio", "subtitle", "gap"

_ERR = {
    "no_media": "时间线没有可渲染的媒体片段",
    "overlap": "服务端渲染暂不支持重叠的视频或图片片段",
    "negative_time": "片段时间不能为负数",
    "missing_source": "找不到素材",
    "missing_media_ref": "片段缺少有效媒体引用",
    "insufficient_duration": "素材时长不足，请调整裁剪范围",
    "missing_audio_track": "独立音频素材没有可用音轨",
    "missing_video_track": "素材缺少所需音视频轨",
    "invalid_clip": "片段时间无效",
    "invalid_volume": "片段裁剪或音量无效",
    "unsupported_version": "不支持的时间线版本",
    "duplicate_id": "时间线存在重复的轨道或片段",
    "invalid_id": "轨道或片段缺少有效编号",
    "unknown_track": "片段引用了不存在的轨道",
    "unsupported_kind": "不支持的片段类型",
    "invalid_output": "输出尺寸、帧率或采样率无效",
    "invalid_duration": "时间线或片段时长无效",
}


def _bad(key, label=None):
    msg = _ERR[key] + ("：" + label if label else "")
    return AppError(400, msg, reason="invalid_argument")


def _srt_ts(ms):
    ms = max(0, ms)
    return f"{ms // 3600000:02d}:{(ms % 3600000) // 60000:02d}:{(ms % 60000) // 1000:02d},{ms % 1000:03d}"


def _build_srt(subtitles):
    if not subtitles:
        return ""
    out = []
    for i, clip in enumerate(subtitles):
        out.append(f"{i + 1}\n{_srt_ts(clip['startMs'])} --> {_srt_ts(clip['startMs'] + clip['durationMs'])}\n{clip['text']}\n\n")
    return "".join(out)


def _media_resource_id(clip):
    dm = clip.get("directMedia")
    if not isinstance(dm, dict):
        return "", False
    key = (dm.get("storageKey") or "").strip()
    if not key.startswith("resource:"):
        return "", False
    rid = key[len("resource:"):].strip()
    return rid, bool(rid)


def _clip_label(clip):
    if (clip.get("id") or "").strip():
        return clip["id"]
    if (clip.get("nodeId") or "").strip():
        return clip["nodeId"]
    return "clip"


def _add_duration(start, dur):
    if start < 0 or dur < 0:
        raise _bad("negative_time")
    if start > MAX_DURATION_MS or dur > MAX_DURATION_MS:
        raise _bad("invalid_duration")
    total = start + dur
    if total > MAX_DURATION_MS:
        raise _bad("invalid_duration")
    return total


def _normalize_options(opts):
    opts = dict(opts or {})
    for key, default in (("width", DEFAULT_WIDTH), ("height", DEFAULT_HEIGHT),
                         ("fps", DEFAULT_FPS), ("sampleRate", DEFAULT_SAMPLE_RATE)):
        if not opts.get(key):
            opts[key] = default
    if opts.get("burnSubtitles") is None:
        opts["burnSubtitles"] = True
    w, h, fps, sr = opts["width"], opts["height"], opts["fps"], opts["sampleRate"]
    if w < 2 or w > MAX_WIDTH or w % 2 != 0:
        raise _bad("invalid_output")
    if h < 2 or h > MAX_HEIGHT or h % 2 != 0:
        raise _bad("invalid_output")
    if fps < MIN_FPS or fps > MAX_FPS:
        raise _bad("invalid_output")
    if sr < MIN_SAMPLE_RATE or sr > MAX_SAMPLE_RATE:
        raise _bad("invalid_output")
    return opts


def _validate_project(project):
    if project.get("version") != PROJECT_VERSION:
        raise _bad("unsupported_version")
    dur = project.get("durationMs") or 0
    if dur < 0:
        raise _bad("negative_time")
    if dur > MAX_DURATION_MS:
        raise _bad("invalid_duration")
    for key, items in (("tracks", project.get("tracks") or []), ("clips", project.get("clips") or [])):
        seen = set()
        for item in items:
            iid = (item.get("id") or "").strip()
            if not iid:
                raise _bad("invalid_id")
            if iid in seen:
                raise _bad("duplicate_id", iid)
            seen.add(iid)


def _index_sources(sources):
    if sources is None:
        return None, False
    index = {}
    for source in sources:
        sid = (source.get("id") or "").strip()
        if not sid:
            raise _bad("invalid_id")
        if sid in index:
            raise _bad("duplicate_id", sid)
        index[sid] = source
    return index, True


def _clip_candidates(clip):
    ids = []
    node = (clip.get("nodeId") or "").strip()
    if node:
        ids.append(node)
    rid, ok = _media_resource_id(clip)
    if ok:
        ids.extend([rid, "resource:" + rid])
    dm = clip.get("directMedia")
    if isinstance(dm, dict) and (dm.get("id") or "").strip():
        ids.append(dm["id"].strip())
    return ids


def _resolve_source(clip, index, provided):
    candidates = _clip_candidates(clip)
    if provided:
        for cid in candidates:
            if cid in index:
                return cid, index[cid]
        raise _bad("missing_source", _clip_label(clip))
    rid, ok = _media_resource_id(clip)
    if ok:
        return rid, {"id": rid}
    raise _bad("missing_media_ref", clip.get("id") or "")


def _validate_source_timing(clip, source, provided):
    if (clip.get("durationMs") or 0) <= 0:
        raise _bad("invalid_clip", clip.get("id") or "")
    if not provided or (source.get("durationMs") or 0) <= 0 or clip.get("kind") == KIND_IMAGE:
        return
    if (clip.get("sourceStartMs") or 0) + clip["durationMs"] > (source.get("durationMs") or 0) + DURATION_TOLERANCE_MS:
        raise _bad("insufficient_duration", _clip_label(clip))


def _segment(seg):
    out = {"kind": seg["kind"], "startMs": seg["startMs"], "durationMs": seg["durationMs"],
           "volume": seg["volume"], "hasAudio": seg.get("hasAudio", False)}
    if seg.get("clipId"):
        out["clipId"] = seg["clipId"]
    if seg.get("sourceId"):
        out["sourceId"] = seg["sourceId"]
    if seg.get("sourceStartMs"):
        out["sourceStartMs"] = seg["sourceStartMs"]
    if seg.get("fadeInMs"):
        out["fadeInMs"] = seg["fadeInMs"]
    if seg.get("fadeOutMs"):
        out["fadeOutMs"] = seg["fadeOutMs"]
    if seg.get("muted"):
        out["muted"] = True
    return out


def compile_plan(project, sources, options):
    project = project or {}
    opts = dict(options or {})
    output = project.get("output")
    if isinstance(output, dict):
        for key in ("width", "height", "fps", "sampleRate"):
            if not opts.get(key):
                opts[key] = output.get(key) or 0
        if opts.get("burnSubtitles") is None:
            opts["burnSubtitles"] = output.get("burnSubtitles")
    opts = _normalize_options(opts)
    _validate_project(project)
    index, provided = _index_sources(sources)
    visible, muted = {}, {}
    for track in project.get("tracks") or []:
        visible[track["id"]] = track.get("visible") is None or bool(track.get("visible"))
        muted[track["id"]] = bool(track.get("muted"))
    plan = {"version": PLAN_VERSION,
            "output": {"width": opts["width"], "height": opts["height"], "fps": opts["fps"],
                       "sampleRate": opts["sampleRate"], "burnSubtitles": bool(opts["burnSubtitles"])},
            "durationMs": 0, "segments": [], "audio": [], "subtitles": []}
    end = project.get("durationMs") or 0
    visual = []
    for clip in project.get("clips") or []:
        clip = dict(clip)
        clip.setdefault("volume", 1)
        if project.get("tracks"):
            if clip.get("trackId") not in visible:
                raise _bad("unknown_track", clip.get("trackId") or "")
            if not visible[clip["trackId"]]:
                continue
        if (clip.get("startMs") or 0) < 0 or (clip.get("sourceStartMs") or 0) < 0 \
                or (clip.get("fadeInMs") or 0) < 0 or (clip.get("fadeOutMs") or 0) < 0:
            raise _bad("negative_time")
        if (clip.get("volume") or 0) < 0:
            raise _bad("invalid_volume", _clip_label(clip))
        clip_end = _add_duration(clip.get("startMs") or 0, clip.get("durationMs") or 0)
        if (clip.get("durationMs") or 0) > 0 and clip_end > end:
            end = clip_end
        kind = clip.get("kind")
        if kind == KIND_AUDIO:
            if (clip.get("durationMs") or 0) <= 0:
                raise _bad("invalid_clip", clip.get("id") or "")
            source_id, source = _resolve_source(clip, index, provided)
            _validate_source_timing(clip, source, provided)
            if source.get("hasAudio") is not None and not source["hasAudio"]:
                raise _bad("missing_audio_track")
            plan["audio"].append({"clipId": clip["id"], "sourceId": source_id,
                                  "startMs": clip.get("startMs") or 0, "durationMs": clip["durationMs"],
                                  "sourceStartMs": clip.get("sourceStartMs") or 0, "volume": clip["volume"],
                                  "fadeInMs": clip.get("fadeInMs") or 0, "fadeOutMs": clip.get("fadeOutMs") or 0,
                                  "muted": muted.get(clip.get("trackId"), False)})
        elif kind in (KIND_VIDEO, KIND_IMAGE):
            if (clip.get("durationMs") or 0) <= 0:
                raise _bad("invalid_clip", clip.get("id") or "")
            visual.append(clip)
        elif kind == KIND_SUBTITLE:
            text = (clip.get("text") or "").strip()
            if not text or (clip.get("durationMs") or 0) <= 0:
                raise _bad("invalid_clip", clip.get("id") or "")
            plan["subtitles"].append({"clipId": clip["id"], "startMs": clip.get("startMs") or 0,
                                      "durationMs": clip["durationMs"], "text": text})
        else:
            raise _bad("unsupported_kind", kind or "")
    visual.sort(key=lambda c: (c.get("startMs") or 0, c.get("id") or ""))
    plan["audio"].sort(key=lambda c: (c["startMs"], c["clipId"]))
    plan["subtitles"].sort(key=lambda c: (c["startMs"], c["clipId"]))
    cursor = 0
    for clip in visual:
        start = clip.get("startMs") or 0
        if start < cursor:
            raise _bad("overlap")
        gap = start - cursor
        if gap > 0:
            plan["segments"].append({"kind": KIND_GAP, "startMs": cursor, "durationMs": gap, "volume": 1})
        source_id, source = _resolve_source(clip, index, provided)
        _validate_source_timing(clip, source, provided)
        track_muted = muted.get(clip.get("trackId"), False)
        has_audio = clip["kind"] == KIND_VIDEO and not track_muted
        if source.get("hasAudio") is not None:
            has_audio = has_audio and bool(source["hasAudio"])
        if clip["kind"] == KIND_VIDEO and source.get("hasVideo") is not None and not source["hasVideo"]:
            raise _bad("missing_video_track", _clip_label(clip))
        if clip["kind"] == KIND_IMAGE:
            has_audio = False
        plan["segments"].append({"kind": clip["kind"], "clipId": clip["id"], "sourceId": source_id,
                                 "startMs": start, "durationMs": clip["durationMs"],
                                 "sourceStartMs": clip.get("sourceStartMs") or 0, "volume": clip["volume"],
                                 "fadeInMs": clip.get("fadeInMs") or 0, "fadeOutMs": clip.get("fadeOutMs") or 0,
                                 "muted": track_muted, "hasAudio": has_audio})
        cursor = _add_duration(start, clip["durationMs"])
    if end > cursor:
        plan["segments"].append({"kind": KIND_GAP, "startMs": cursor, "durationMs": end - cursor, "volume": 1})
    plan["durationMs"] = 0
    for seg in plan["segments"]:
        plan["durationMs"] = _add_duration(plan["durationMs"], seg["durationMs"])
    if opts["burnSubtitles"]:
        plan["subtitleSrt"] = _build_srt(plan["subtitles"])
    else:
        plan["subtitles"] = []
        plan["subtitleSrt"] = ""
    has_media = any(seg["kind"] != KIND_GAP for seg in plan["segments"]) or bool(plan["audio"])
    if not has_media:
        raise _bad("no_media")
    return _plan_view(plan)


def _plan_view(plan):
    out = {"version": plan["version"], "output": plan["output"], "durationMs": plan["durationMs"],
           "segments": [_segment(s) for s in plan["segments"]] or None,
           "audio": [_audio_view(a) for a in plan["audio"]] or None,
           "subtitles": plan["subtitles"] or None}
    if plan.get("subtitleSrt"):
        out["subtitleSrt"] = plan["subtitleSrt"]
    return out


def _audio_view(a):
    out = {"clipId": a["clipId"], "sourceId": a["sourceId"], "startMs": a["startMs"],
           "durationMs": a["durationMs"], "sourceStartMs": a["sourceStartMs"], "volume": a["volume"]}
    if a.get("fadeInMs"):
        out["fadeInMs"] = a["fadeInMs"]
    if a.get("fadeOutMs"):
        out["fadeOutMs"] = a["fadeOutMs"]
    if a.get("muted"):
        out["muted"] = True
    return out