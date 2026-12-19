"""B11 model.catalog 读 op 比对（目录构建/capability 过滤/pricing 剥离/参数校验）。"""
import json

import pytest

from opendesign_backend.domains import model_catalog_ops as mc
from opendesign_backend.domains.operations.errors import OperationError


def _snapshot():
    return {"channels": [{"id": "opendesign", "name": "OpenDesign", "enabled": True,
                          "modelProfiles": [{"model": "seedream", "capability": "image"},
                                            {"model": "seedance", "capability": "video"},
                                            {"model": "qwen", "capability": "text"}]}]}


def test_catalog_build():
    catalog = mc.agent_model_catalog(_snapshot())
    assert len(catalog["models"]) == 3
    assert {m["capability"] for m in catalog["models"]} == {"image", "video", "text"}
    assert catalog["models"][0]["modelKey"] == "opendesign::seedream"
    assert catalog["channels"][0]["models"][0]["pricing"] is None


def test_filter_by_capability():
    result = mc.op_model_catalog(None, json.dumps({"capability": "image"}).encode(), _snapshot)
    assert len(result["models"]) == 1 and result["models"][0]["capability"] == "image"
    assert len(result["channels"][0]["models"]) == 1


def test_filter_capabilities_array():
    result = mc.op_model_catalog(None, json.dumps({"capabilities": ["image", "video"]}).encode(), _snapshot)
    assert {m["capability"] for m in result["models"]} == {"image", "video"}


def test_all_capabilities():
    result = mc.op_model_catalog(None, b"{}", _snapshot)
    assert len(result["models"]) == 3


def test_capability_and_capabilities_conflict():
    with pytest.raises(OperationError) as ei:
        mc.op_model_catalog(None, json.dumps({"capability": "image", "capabilities": ["video"]}).encode(), _snapshot)
    assert ei.value.reason == "invalid_capability"


def test_invalid_capability():
    with pytest.raises(OperationError) as ei:
        mc.op_model_catalog(None, json.dumps({"capability": "bogus"}).encode(), _snapshot)
    assert ei.value.reason == "invalid_capability"


def test_disabled_channel_excluded():
    snap = _snapshot()
    snap["channels"][0]["enabled"] = False
    catalog = mc.agent_model_catalog(snap)
    assert catalog["models"] == [] and catalog["channels"] == []