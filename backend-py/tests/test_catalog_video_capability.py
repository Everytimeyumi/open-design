"""视频能力归一化的输入输出断言。"""
import copy

from opendesign_backend.domains.catalog_video_capability import normalize_catalog_video_capability as norm

VALID = {
    "references": {"promptMaxChars": 8000, "minImages": 0, "maxImages": 9, "maxVideos": 3, "maxAudios": 1},
    "duration": {"selection": "range", "min": 1, "max": 15, "step": 1, "default": 6},
    "ratios": ["16:9"], "defaultRatio": "16:9", "resolutions": ["720p"], "defaultResolution": "720p",
    "generateAudio": {"supported": True, "default": True}, "watermark": {"supported": False, "default": False},
    "operations": ["text_to_video", "image_to_video"], "defaultOperation": "text_to_video",
}


def _mutate(**changes):
    value = copy.deepcopy(VALID)
    value.update(changes)
    return value


def test_valid_contract_accepted():
    out, ok = norm(VALID)
    assert ok and out["defaultOperation"] == "text_to_video"
    assert out["references"]["maxImages"] == 9


def test_absent_or_null_rejected():
    assert norm(None) == (None, False)
    assert norm({}) == (None, False)


def test_missing_required_sections_rejected():
    for key in ("references", "duration", "generateAudio", "watermark", "operations", "defaultOperation"):
        value = copy.deepcopy(VALID)
        del value[key]
        assert norm(value) == (None, False), key


def test_default_must_be_member():
    assert norm(_mutate(defaultOperation="nope")) == (None, False)
    assert norm(_mutate(defaultRatio="4:3")) == (None, False)
    assert norm(_mutate(defaultResolution="1080p")) == (None, False)


def test_bool_is_not_a_number():
    assert norm(_mutate(references={"promptMaxChars": True, "minImages": 0, "maxImages": 9, "maxVideos": 3, "maxAudios": 1})) == (None, False)


def test_references_bounds_and_cross_checks():
    assert norm(_mutate(references={"minImages": 5, "maxImages": 2, "maxVideos": 0, "maxAudios": 0})) == (None, False)
    assert norm(_mutate(references={"minImages": 0, "maxImages": 101, "maxVideos": 0, "maxAudios": 0})) == (None, False)


def test_duration_range_invalid():
    assert norm(_mutate(duration={"selection": "range", "min": 1, "max": 15, "step": 2, "default": 6})) == (None, False)
    assert norm(_mutate(duration={"selection": "range", "min": 1, "max": 15, "step": 1, "default": 20})) == (None, False)


def test_duration_enum():
    out, ok = norm(_mutate(duration={"selection": "enum", "values": [5, 10, -1], "default": 5}))
    assert ok and out["duration"]["values"] == [5, 10, -1]
    assert norm(_mutate(duration={"selection": "enum", "values": [5], "default": 10})) == (None, False)


def test_draft_supported_appends_operation():
    out, ok = norm(_mutate(draft={"supported": True, "default": False}))
    assert ok and "draft_to_final" in out["operations"]


def test_operation_references_min_max():
    out, ok = norm(_mutate(operationReferences={"image_to_video": {"minImages": 1, "maxImages": 4}}))
    assert ok and out["operationReferences"]["image_to_video"]["maxImages"] == 4
    assert norm(_mutate(operationReferences={"image_to_video": {"minImages": 5, "maxImages": 2}})) == (None, False)
    assert norm(_mutate(operationReferences={"unknown_op": {"maxImages": 2}})) == (None, False)