"""AssistantScope 完整范围策略离线比对：
画布写跨画布拒绝、asset.get/task.get 非引用拒绝、skill.get 未 pin 拒绝、canvas.get 跨画布拒绝、
引用集合内放行、full-access 宽模式放行（skill 除外）。"""
from opendesign_backend.domains.assistant_engine.assistant_tools import AssistantScope
from opendesign_backend.domains.operations.registry import Op


def _op(oid, read_only=False, scope="canvas", modes=("canvas", "full-access", "read-only")):
    return Op(id=oid, summary=oid, read_only=read_only, scope=scope,
              assistant_canvas="canvas" in modes, params=b"{}")


def _scope(**kw):
    base = dict(canvas_id="c1", mode="canvas", asset_ids=["a1"], canvas_ids=["c2"],
                task_ids=["t1"], skill_pins=[("s1", "v1", "h1")])
    base.update(kw)
    return AssistantScope(**base)


def _denied(scope, op, params=b"{}"):
    err = scope.allows(op, params)
    return err is not None and err.reason == "scope_denied"


def test_write_cross_canvas_denied():
    assert _denied(_scope(), _op("canvas.node.move"), b'{"canvasId":"other"}')
    assert not _denied(_scope(), _op("canvas.node.move"), b'{"canvasId":"c1"}')


def test_asset_get_reference():
    assert not _denied(_scope(), _op("asset.get", read_only=True), b'{"assetId":"a1"}')
    assert _denied(_scope(), _op("asset.get", read_only=True), b'{"assetId":"foreign"}')


def test_task_get_reference():
    assert not _denied(_scope(), _op("task.get", read_only=True), b'{"taskId":"t1"}')
    assert _denied(_scope(), _op("task.get", read_only=True), b'{"taskId":"foreign"}')


def test_skill_get_pin():
    assert not _denied(_scope(), _op("skill.get", read_only=True, scope="workspace_read"),
                       b'{"skillId":"s1","versionId":"v1","contentHash":"h1"}')
    assert _denied(_scope(), _op("skill.get", read_only=True, scope="workspace_read"),
                   b'{"skillId":"other"}')


def test_canvas_get_reference_canvas():
    assert not _denied(_scope(), _op("canvas.get", read_only=True), b'{"canvasId":"c2"}')
    assert _denied(_scope(), _op("canvas.get", read_only=True), b'{"canvasId":"foreign"}')


def test_full_access_broad_allow():
    s = _scope(mode="full-access")
    assert not _denied(s, _op("asset.get", read_only=True), b'{"assetId":"foreign"}')
    assert _denied(s, _op("skill.get", read_only=True, scope="workspace_read"), b'{"skillId":"other"}')


def test_no_canvas_denied():
    assert _denied(_scope(canvas_id=""), _op("canvas.get", read_only=True), b'{"canvasId":"c1"}')