"""B5 生成模型解析比对（节点显式优先全局默认；kind 冲突；显式不可解析绝不转付费默认）。"""
from opendesign_backend.domains.generation import model as gm


def _snapshot():
    return {"imageModel": "opendesign::seedream", "videoModel": "opendesign::seedance",
            "channels": [{"id": "opendesign", "enabled": True, "models": ["seedream", "seedance"],
                          "modelAliases": {},
                          "modelProfiles": [{"model": "seedream", "capability": "image"},
                                            {"model": "seedance", "capability": "video"}]}]}


def test_default_image_model():
    choice = gm.resolve_assistant_generation_model(_snapshot(), "image", "")
    assert choice["modelKey"] == "opendesign::seedream" and choice["display"] == "seedream"
    assert choice["fromNode"] is False


def test_explicit_node_model():
    choice = gm.resolve_assistant_generation_model(_snapshot(), "image", "opendesign::seedream")
    assert choice["modelKey"] == "opendesign::seedream" and choice["fromNode"] is True


def test_kind_mismatch():
    choice = gm.resolve_assistant_generation_model(_snapshot(), "video", "opendesign::seedream")
    assert choice["kindMismatch"] is True


def test_explicit_unresolved_no_paid_default():
    choice = gm.resolve_assistant_generation_model(_snapshot(), "image", "opendesign::nonexistent")
    assert choice["modelKey"] == "" and choice["display"] == ""


def test_default_video_model():
    choice = gm.resolve_assistant_generation_model(_snapshot(), "video", "")
    assert choice["modelKey"] == "opendesign::seedance"


def test_normalize_capability():
    assert gm.normalize_capability(" IMAGE ") == "image"
    assert gm.normalize_capability("bogus") == ""
    assert gm.capability_from_task_type("canvas_image") == "image"
    assert gm.capability_from_task_type("video_seedance") == "video"


def test_bare_model_id_resolves_channel():
    choice = gm.resolve_assistant_generation_model(_snapshot(), "image", "seedream")
    assert choice["modelKey"] == "opendesign::seedream" and choice["fromNode"] is True