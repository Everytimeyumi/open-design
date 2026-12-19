"""B5 生成报价比对。"""
from opendesign_backend.domains import pricing


def _image_table():
    return {"image_price_table": {"output": {"standard": {"1K": 0.5, "2K": 1.0}},
                                  "default_size": "1K", "default_quality": "standard"}}


def test_image_quote():
    est = pricing.quote(_image_table(), {"kind": "image", "size": "1K", "count": 2})
    assert est["amount"] == 1.0 and est["approx"] is False
    assert "2 张" in est["basis"]


def test_image_tier_2k():
    est = pricing.quote(_image_table(), {"kind": "image", "size": "2048x2048", "count": 1})
    assert est["amount"] == 1.0  # 2K tier


def test_image_reference_billing():
    table = _image_table()
    table["image_price_table"]["reference"] = 0.2
    table["image_price_table"]["free_reference_images"] = 0
    est = pricing.quote(table, {"kind": "image", "size": "1K", "count": 1, "referenceImages": 2})
    assert est["amount"] == 0.9  # 0.5 + 0.2*2


def test_video_quote():
    est = pricing.quote({"per_second_cny": {"720p": 0.1}}, {"kind": "video", "resolution": "720", "seconds": 5})
    assert est["amount"] == 0.5


def test_video_no_seconds_variable():
    est = pricing.quote({"per_second_cny": {"720p": 0.1}}, {"kind": "video", "resolution": "720", "seconds": 0})
    assert est["amount"] is None and est.get("variable") is True


def test_audio_quote():
    est = pricing.quote({"mode": "tokens", "input_cny": 10}, {"kind": "audio", "characters": 1000, "count": 1})
    assert est["amount"] == 0.01 and est["approx"] is True


def test_unknown_no_table():
    est = pricing.quote(None, {"kind": "image"})
    assert est["amount"] is None and est["text"] == "暂无价格"


def test_reserve_invoice():
    est = pricing.quote({"invoice_billing": {"reservation_cny": 2.0}}, {"kind": "image", "count": 3})
    assert est["amount"] is None and est["reserve"] == 6.0


def test_summarize_mixed():
    items = [pricing.quote(_image_table(), {"kind": "image", "size": "1K", "count": 1}),
             pricing.quote(None, {"kind": "image"})]
    summary = pricing.summarize(items)
    assert summary["priced"] == 1 and summary["unknown"] == 1 and summary["amount"] == 0.5
    assert "另有 1 项暂无价格" in summary["text"]


def test_summarize_all_unknown():
    summary = pricing.summarize([pricing.unknown("暂无价格")])
    assert summary["priced"] == 0 and "按所选渠道实际计费" in summary["text"]