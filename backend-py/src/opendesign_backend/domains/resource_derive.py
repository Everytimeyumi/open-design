"""资源派生：视频截帧（依赖真实 ffmpeg/ffprobe 探测与抽帧）。

真实 ffmpeg/ffprobe（同机同二进制同参数 → 字节确定）；仅 id/时间戳/objectKey 日期掩码。
批量落库的成功路径=建 ready 资源行+写 blob+upload_key 幂等（配额本地无限、回滚仅失败路径）。
"""
import json
import os
import struct
import subprocess
import tempfile
from datetime import datetime
from pathlib import Path

from ..kernel.errors import AppError
from . import resources as resources_domain
from . import uploads
from ..runtime.dbutil import _db_now, _new_id
from .uploads import _normalize_kind

MAX_EXTRACTED_FRAMES = 30


def _tool(env, name):
    configured = (os.environ.get(env) or "").strip()
    if configured:
        return configured
    import shutil
    return shutil.which(name)


def _probe_duration(raw):
    try:
        sec = float(raw)
    except (TypeError, ValueError):
        return 0
    if sec <= 0:
        return 0
    return int(round(sec * 1000))


def _probe(path):
    bin_ = _tool("CANVAS_FFPROBE_PATH", "ffprobe")
    if not bin_:
        raise AppError(400, "视频处理工具不可用，请重新安装应用：视频处理工具不可用，请重新安装应用", reason="invalid_argument")
    proc = subprocess.run([bin_, "-v", "error", "-protocol_whitelist", "file,pipe",
                           "-show_entries", "stream=codec_type,codec_name,width,height,avg_frame_rate,duration:format=duration,format_name",
                           "-of", "json", path], capture_output=True, timeout=12)
    if proc.returncode != 0:
        raise AppError(400, "无法检查媒体，请确认素材完整且格式受支持", reason="invalid_argument")
    parsed = json.loads(proc.stdout or b"{}")
    facts = {"has_video": False, "has_audio": False, "width": 0, "height": 0, "fps": 0.0,
             "duration_ms": _probe_duration((parsed.get("format") or {}).get("duration")),
             "video_duration_ms": 0, "audio_codec": "", "video_codec": ""}
    for stream in parsed.get("streams") or []:
        if stream.get("codec_type") == "audio":
            facts["has_audio"] = True
            if not facts["audio_codec"]:
                facts["audio_codec"] = (stream.get("codec_name") or "").strip().lower()
        elif stream.get("codec_type") == "video":
            facts["has_video"] = True
            facts["width"] = stream.get("width") or 0
            facts["height"] = stream.get("height") or 0
            if not facts["video_codec"]:
                facts["video_codec"] = (stream.get("codec_name") or "").strip().lower()
            rate = (stream.get("avg_frame_rate") or "").split("/")
            try:
                num, den = float(rate[0]), float(rate[1]) if len(rate) > 1 else 1.0
                if den > 0:
                    facts["fps"] = num / den
            except (ValueError, ZeroDivisionError):
                pass
            d = _probe_duration(stream.get("duration"))
            if d > 0:
                facts["video_duration_ms"] = d
    return facts


def _format_seconds(sec):
    if sec <= 0:
        return "0"
    return f"{sec:.3f}"


def _estimate_interval(fps):
    import math
    if fps > 0 and not math.isnan(fps) and not math.isinf(fps):
        return max(16, min(250, int(math.ceil(1000.0 / fps))))
    return 50


def _normalize_targets(preset, times_ms, video_duration_ms, fps):
    preset = (preset or "").strip()
    if preset == "first":
        return [{"time_ms": 0, "seek_ms": 0, "is_tail": False, "rescue": False}]
    if preset == "last":
        display = max(0, video_duration_ms - 1) if video_duration_ms > 0 else 0
        return [{"time_ms": display, "seek_ms": display, "is_tail": True, "rescue": True}]
    if not times_ms:
        raise AppError(400, "请选择要截取的时间点", reason="invalid_argument")
    if len(times_ms) > MAX_EXTRACTED_FRAMES:
        raise AppError(400, f"单次最多截取 {MAX_EXTRACTED_FRAMES} 帧", reason="invalid_argument")
    interval = _estimate_interval(fps)
    tail_window = max(150, interval + 20)
    targets = []
    for raw in times_ms:
        clamped = max(0, raw)
        if video_duration_ms > 0 and clamped >= video_duration_ms:
            clamped = video_duration_ms - 1
        seek = clamped
        rescue = False
        if video_duration_ms > 0 and clamped >= max(1, video_duration_ms - tail_window):
            rescue = True
            max_safe = max(0, video_duration_ms - interval - 5)
            if seek > max_safe:
                seek = max_safe
        targets.append({"time_ms": clamped, "seek_ms": seek, "is_tail": False, "rescue": rescue})
    targets.sort(key=lambda t: t["time_ms"])
    deduped = []
    for t in targets:
        if deduped and deduped[-1]["time_ms"] == t["time_ms"]:
            continue
        deduped.append(t)
    return deduped


def _has_valid_png(path):
    try:
        with open(path, "rb") as f:
            head = f.read(24)
        return len(head) >= 24 and head[:8] == b"\x89PNG\r\n\x1a\n"
    except OSError:
        return False


def _run_ffmpeg(bin_, args):
    proc = subprocess.run([bin_, *args], capture_output=True, timeout=90)
    return proc.returncode == 0


def _extract_tail(bin_, src, out, facts):
    if _run_ffmpeg(bin_, ["-sseof", "-3", "-protocol_whitelist", "file,pipe", "-i", src, "-map", "0:v:0", "-update", "1", out]) and _has_valid_png(out):
        return True
    if facts["video_duration_ms"] > 0:
        seek = _format_seconds(max(0.0, facts["video_duration_ms"] / 1000.0 - 2.0))
        if _run_ffmpeg(bin_, ["-ss", seek, "-protocol_whitelist", "file,pipe", "-i", src, "-map", "0:v:0", "-update", "1", out]) and _has_valid_png(out):
            return True
    return _run_ffmpeg(bin_, ["-protocol_whitelist", "file,pipe", "-i", src, "-map", "0:v:0", "-update", "1", out]) and _has_valid_png(out)


def _extract_frame(bin_, src, out, target, facts):
    if os.path.exists(out):
        os.remove(out)
    if target["is_tail"]:
        return _extract_tail(bin_, src, out, facts)
    if target["seek_ms"] <= 0:
        ok = _run_ffmpeg(bin_, ["-protocol_whitelist", "file,pipe", "-i", src, "-map", "0:v:0", "-frames:v", "1", out])
    else:
        ok = _run_ffmpeg(bin_, ["-ss", _format_seconds(target["seek_ms"] / 1000.0), "-protocol_whitelist", "file,pipe",
                                "-i", src, "-map", "0:v:0", "-frames:v", "1", out])
    if ok and _has_valid_png(out):
        return True
    if target["rescue"]:
        return _extract_tail(bin_, src, out, facts)
    return False


def _inspect_png(path):
    size = os.path.getsize(path)
    with open(path, "rb") as f:
        head = f.read(24)
    if len(head) < 24 or head[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("bad png")
    width, height = struct.unpack(">II", head[16:24])
    return width, height, size


def _open_local_video_source(conn, data_dir, user_id, resource_id):
    cur = conn.execute("SELECT * FROM resources WHERE id = ? AND user_id = ? LIMIT 1", (resource_id, user_id))
    cols = [d[0] for d in cur.description]
    row = cur.fetchone()
    if row is None:
        raise AppError(400, "资源不存在", reason="invalid_argument")
    res = dict(zip(cols, row))
    if res["status"] != "ready":
        raise AppError(400, "资源尚未上传完成", reason="invalid_argument")
    if _normalize_kind(res["kind"], res["mime_type"]) != "video":
        raise AppError(400, "仅支持从视频素材提取画面或分离音频", reason="invalid_argument")
    if (res["provider"] or "").strip() != "local":
        raise AppError(400, "资源不在本地存储中", reason="invalid_argument")
    path = resources_domain._blob_path(data_dir, res["object_key"])
    if not path.exists():
        raise AppError(404, "本地媒体文件不存在或已丢失", reason="not_found")
    return res, str(path)


def _base_key(user_id, src, op, fingerprint, client_key):
    import hashlib
    trimmed = (client_key or "").strip()
    if not trimmed or src is None:
        return ""
    raw = "\x00".join(["video-derive-v1", user_id.strip(), src["id"], src["object_key"] or "",
                       str(src["size"] or 0), src.get("e_tag") or "", op, fingerprint, trimmed])
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _frame_fingerprint(preset, times_ms):
    if preset:
        return "preset:" + preset
    normalized = sorted({max(0, t) for t in times_ms})
    return "times:" + ",".join(str(t) for t in normalized)


def _store_batch(conn, data_dir, user_id, specs):
    results = []
    for spec in specs:
        upload_key = spec.get("identity") or None
        existing = None
        if upload_key:
            cur = conn.execute("SELECT * FROM resources WHERE user_id = ? AND upload_key = ? LIMIT 1",
                               (user_id, upload_key))
            cols = [d[0] for d in cur.description]
            r = cur.fetchone()
            existing = dict(zip(cols, r)) if r else None
        if existing is not None and existing["status"] == "ready":
            results.append(existing)
            continue
        now_dt = datetime.now().astimezone()
        now = _db_now()
        kind = _normalize_kind(spec["kind"], spec["mime"])
        object_key = uploads._object_key(user_id, kind, spec["fileName"], spec["mime"], now_dt)
        blob = resources_domain._blob_path(data_dir, object_key)
        blob.parent.mkdir(parents=True, exist_ok=True)
        blob.write_bytes(Path(spec["path"]).read_bytes())
        rid = _new_id()
        conn.execute(
            "INSERT INTO resources (id,user_id,kind,status,provider,object_key,mime_type,size,width,height,duration_ms,upload_key,created_at,updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (rid, user_id, kind, "ready", "local", object_key, spec["mime"], spec["size"],
             spec.get("width") or 0, spec.get("height") or 0, spec.get("durationMs") or 0, upload_key, now, now))
        cur = conn.execute("SELECT * FROM resources WHERE id = ? LIMIT 1", (rid,))
        cols = [d[0] for d in cur.description]
        results.append(dict(zip(cols, cur.fetchone())))
    conn.commit()
    return results


def _resource_view(row):
    return resources_domain._resource_json(tuple(row.get(c) for c in _columns()))


def _build_audio_output_spec(codec, out_dir, allow_copy):
    if allow_copy:
        if codec == "mp3":
            name = "extracted-audio.mp3"
            return name, "audio/mpeg", ["-map", "0:a:0", "-vn", "-c:a", "copy", os.path.join(out_dir, name)]
        if codec in ("pcm_s16le", "pcm_s24le", "pcm_f32le", "pcm_u8"):
            name = "extracted-audio.wav"
            return name, "audio/wav", ["-map", "0:a:0", "-vn", "-c:a", "pcm_s16le", os.path.join(out_dir, name)]
        name = "extracted-audio.mp3"
        return name, "audio/mpeg", ["-map", "0:a:0", "-vn", "-c:a", "libmp3lame", "-q:a", "2", os.path.join(out_dir, name)]
    name = "extracted-audio.wav"
    return name, "audio/wav", ["-map", "0:a:0", "-vn", "-c:a", "pcm_s16le", os.path.join(out_dir, name)]


def _build_muted_video_args(codec, out_path, allow_copy):
    if allow_copy and codec in ("h264", "hevc", "mpeg4", "av1"):
        return ["-map", "0:V:0", "-an", "-c:v", "copy", "-movflags", "+faststart", out_path]
    return ["-map", "0:V:0", "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
            "-pix_fmt", "yuv420p", "-movflags", "+faststart", out_path]


def _separate_video_audio(bin_, src_path, work_dir, facts):
    muted_path = os.path.join(work_dir, "muted-video.mp4")
    audio_name = audio_mime = audio_path = ""
    audio_facts = video_facts = None
    succeeded = False
    for allow_copy_audio, allow_copy_video in ((True, True), (False, True), (False, False)):
        if audio_path:
            try:
                os.remove(audio_path)
            except OSError:
                pass
        try:
            os.remove(muted_path)
        except OSError:
            pass
        audio_name, audio_mime, audio_args = _build_audio_output_spec(facts["audio_codec"], work_dir, allow_copy_audio)
        audio_path = os.path.join(work_dir, audio_name)
        video_args = _build_muted_video_args(facts["video_codec"], muted_path, allow_copy_video)
        args = ["-protocol_whitelist", "file,pipe", "-i", src_path, *audio_args, *video_args]
        if not _run_ffmpeg(bin_, args):
            continue
        try:
            audio_facts = _probe(audio_path)
            video_facts = _probe(muted_path)
        except AppError:
            continue
        if audio_facts["has_audio"] and video_facts["has_video"]:
            succeeded = True
            break
    if not succeeded:
        if audio_facts is None or not audio_facts["has_audio"]:
            raise AppError(400, "视频文件损坏或编码格式不受支持，请检查素材是否完整：音频提取失败，输出没有可用的音轨", reason="invalid_argument")
        raise AppError(400, "视频文件损坏或编码格式不受支持，请检查素材是否完整：无声视频生成失败，输出没有可用的视频轨道", reason="invalid_argument")
    audio_size = os.path.getsize(audio_path)
    video_size = os.path.getsize(muted_path)
    if audio_size <= 0:
        raise AppError(500, "本地视频处理失败，请稍后重试：音频提取失败，输出文件为空", reason="internal")
    if video_size <= 0:
        raise AppError(500, "本地视频处理失败，请稍后重试：无声视频生成失败，输出文件为空", reason="internal")
    audio_duration = audio_facts["duration_ms"] or facts["duration_ms"]
    video_duration = video_facts["duration_ms"] or facts["video_duration_ms"] or facts["duration_ms"]
    width, height = video_facts["width"], video_facts["height"]
    if width <= 0 or height <= 0:
        width, height = facts["width"], facts["height"]
    return {
        "audio": {"path": audio_path, "fileName": audio_name, "mime": audio_mime, "size": audio_size, "durationMs": audio_duration},
        "mutedVideo": {"path": muted_path, "fileName": "muted-video.mp4", "mime": "video/mp4", "size": video_size,
                       "width": width, "height": height, "durationMs": video_duration},
        "durationMs": max(facts["duration_ms"], audio_duration, video_duration),
    }


def separate_audio(conn, data_dir, user_id, resource_id, idempotency_key):
    src, src_path = _open_local_video_source(conn, data_dir, user_id, resource_id)
    facts = _probe(src_path)
    if not facts["has_video"] or facts["width"] <= 0 or facts["height"] <= 0:
        raise AppError(400, "原素材不包含有效视频画面，请检查素材是否完整", reason="invalid_argument")
    if not facts["has_audio"]:
        raise AppError(400, "原视频没有音轨，无法分离音频。画面中的人物或动作不代表文件包含声音；请换用带声音的视频。", reason="invalid_argument")
    bin_ = _tool("CANVAS_FFMPEG_PATH", "ffmpeg")
    if not bin_:
        raise AppError(503, "本地视频处理工具不可用", reason="unavailable")
    work = tempfile.mkdtemp(prefix="derive-")
    separated = _separate_video_audio(bin_, src_path, work, facts)
    base_key = _base_key(user_id, src, "separate-audio", "full", idempotency_key)
    audio_identity = base_key + ":audio" if base_key else ""
    video_identity = base_key + ":muted-video" if base_key else ""
    a, v = separated["audio"], separated["mutedVideo"]
    stored = _store_batch(conn, data_dir, user_id, [
        {"kind": "audio", "fileName": a["fileName"], "mime": a["mime"], "size": a["size"],
         "durationMs": a["durationMs"], "path": a["path"], "identity": audio_identity},
        {"kind": "video", "fileName": v["fileName"], "mime": v["mime"], "size": v["size"],
         "width": v["width"], "height": v["height"], "durationMs": v["durationMs"], "path": v["path"], "identity": video_identity},
    ])
    out = {"audio": _resource_view(stored[0]), "mutedVideo": _resource_view(stored[1])}
    if separated["durationMs"]:
        out["durationMs"] = separated["durationMs"]
    return out


def _get_resource(conn, user_id, resource_id):
    cur = conn.execute("SELECT * FROM resources WHERE id = ? AND user_id = ? LIMIT 1", (resource_id, user_id))
    cols = [d[0] for d in cur.description]
    row = cur.fetchone()
    return dict(zip(cols, row)) if row else None


def prepare_playback(conn, data_dir, user_id, resource_id):
    res = _get_resource(conn, user_id, resource_id)
    if res is None:
        raise AppError(500, "系统处理失败，请稍后重试", reason="internal")
    if res["kind"] == "video":
        pb = res.get("playback_status") or ""
        missing = False
        if pb == "ready":
            key = res.get("playback_object_key") or ""
            if not key:
                missing = True
            elif not (Path(data_dir) / "playback" / key).exists():
                missing = True
        if pb == "failed" or missing:
            conn.execute(
                "UPDATE resources SET playback_status='none', playback_object_key='', playback_error='' "
                "WHERE user_id=? AND id=? AND status='ready' AND playback_object_key=? AND playback_status IN ('ready','failed')",
                (user_id, resource_id, res.get("playback_object_key") or ""))
            res["playback_status"] = "none"
            res["playback_object_key"] = ""
            pb = "none"
        if (res["provider"] or "").strip() != "local":
            if pb != "none":
                conn.execute(
                    "UPDATE resources SET playback_status='none', playback_error='' "
                    "WHERE id=? AND status='ready' AND (playback_status='' OR playback_status IS NULL OR playback_status='none')",
                    (resource_id,))
        elif res["status"] == "ready" and pb in ("", "none"):
            src = resources_domain._blob_path(data_dir, res["object_key"])
            if src.exists() and _tool("CANVAS_FFMPEG_PATH", "ffmpeg"):
                cur = conn.execute(
                    "UPDATE resources SET playback_status='processing', playback_error='' "
                    "WHERE id=? AND status='ready' AND (playback_status='' OR playback_status IS NULL OR playback_status='none')",
                    (resource_id,))
                if cur.rowcount > 0:
                    res["playback_status"] = "processing"
    conn.commit()
    fresh = _get_resource(conn, user_id, resource_id)
    return {"resource": _resource_view(fresh)}


def _columns():
    return ["id", "user_id", "kind", "status", "provider", "endpoint", "bucket", "object_key", "mime_type",
            "size", "width", "height", "duration_ms", "e_tag", "playback_status", "playback_object_key",
            "playback_error", "error", "created_at", "updated_at"]


def extract_frames(conn, data_dir, user_id, resource_id, req, idempotency_key):
    preset = (req.get("preset") or "").strip()
    if preset and preset not in ("first", "last"):
        raise AppError(400, "不支持的截帧模式", reason="invalid_argument")
    times_ms = req.get("timesMs") or []
    if not preset and not times_ms:
        raise AppError(400, "请选择要截取的时间点", reason="invalid_argument")
    if len(times_ms) > MAX_EXTRACTED_FRAMES:
        raise AppError(400, f"单次最多截取 {MAX_EXTRACTED_FRAMES} 帧", reason="invalid_argument")
    src, src_path = _open_local_video_source(conn, data_dir, user_id, resource_id)
    facts = _probe(src_path)
    if not facts["has_video"] or facts["width"] <= 0 or facts["height"] <= 0:
        raise AppError(400, "素材缺少视频轨", reason="invalid_argument")
    bin_ = _tool("CANVAS_FFMPEG_PATH", "ffmpeg")
    if not bin_:
        raise AppError(400, "视频处理工具不可用，请重新安装应用", reason="invalid_argument")
    video_duration = facts["video_duration_ms"] or facts["duration_ms"]
    targets = _normalize_targets(preset, times_ms, video_duration, facts["fps"])
    work = tempfile.mkdtemp(prefix="derive-")
    frames, failures = [], []
    allow_partial = not preset and len(targets) > 1
    first_err = None
    for index, target in enumerate(targets):
        out = os.path.join(work, f"frame-{index:02d}.png")
        ok = _extract_frame(bin_, src_path, out, target, facts)
        if not ok:
            if not allow_partial:
                raise AppError(400, "无法在指定时间点提取画面", reason="invalid_argument")
            first_err = first_err or "画面提取失败"
            failures.append({"timeMs": target["time_ms"], "reason": "画面提取失败"})
            continue
        try:
            width, height, size = _inspect_png(out)
        except (OSError, ValueError, struct.error):
            if not allow_partial:
                raise AppError(400, "提取的视频帧无效", reason="invalid_argument")
            first_err = first_err or "画面提取失败"
            failures.append({"timeMs": target["time_ms"], "reason": "画面提取失败"})
            continue
        frames.append({"time_ms": target["time_ms"], "path": out, "mime": "image/png",
                       "size": size, "width": width, "height": height})
    if not frames:
        raise AppError(400, first_err or "无法提取视频画面", reason="invalid_argument")
    duration_ms = facts["duration_ms"] or video_duration
    base_key = _base_key(user_id, src, "frames", _frame_fingerprint(preset, times_ms), idempotency_key)
    specs = []
    for index, frame in enumerate(frames):
        identity = f"{base_key}:frame:{index}:{frame['time_ms']}" if base_key else ""
        specs.append({"kind": "image", "fileName": f"video-frame-{frame['time_ms']}ms.png", "mime": frame["mime"],
                      "size": frame["size"], "width": frame["width"], "height": frame["height"],
                      "path": frame["path"], "identity": identity})
    stored = _store_batch(conn, data_dir, user_id, specs)
    items = [{"timeMs": frames[i]["time_ms"], "resource": _resource_view(stored[i])} for i in range(len(stored))]
    out = {"frames": items}
    if failures:
        out["failures"] = failures
    if duration_ms:
        out["durationMs"] = duration_ms
    return out