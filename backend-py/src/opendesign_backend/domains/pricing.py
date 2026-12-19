"""生成报价：花钱闸门的报价核心。

报价只按目录行定价，行未确定的返回 unknown 而非猜数。单项金额为 CNY；
reserve 先扣后结算不入总额。image 按 tier×quality×张数+参考图；video 按分辨率×秒
（或 token 折算/按量结算）；audio 按字数/次。汇总时分已知/未知项。
"""
import math


def _num(value):
    rounded = round(value * 10000) / 10000
    if rounded == int(rounded):
        return str(int(rounded))
    return repr(rounded)


def _yuan(value):
    return "¥" + _num(round(value * 10000) / 10000)


def _total(value):
    if value < 1:
        return _yuan(value)
    return "¥" + _num(round(value * 100) / 100)


def _round(value):
    return round(value * 10000) / 10000


def unknown(reason):
    return {"amount": None, "basis": reason, "text": reason}


def _variable_unknown(label, reason):
    return {"amount": None, "label": label, "variable": True, "basis": reason, "text": reason}


def _known(amount, approx, basis):
    amount = _round(amount)
    prefix = "约 " if approx else "预计 "
    label = prefix + _total(amount)
    return {"amount": amount, "approx": approx, "label": label, "basis": basis,
            "text": f"{label}（{basis}）"}


def _reserved(reserve, basis):
    return {"amount": None, "reserve": reserve, "label": "先扣 " + _total(reserve),
            "basis": basis, "text": basis}


def _with_count(basis, count):
    return basis if count <= 1 else f"每个 {basis}，共 {count} 个"


def _video_resolution(value):
    value = (value or "").strip().lower()
    if not value:
        return ""
    if value.strip("0123456789") == "":
        return value + "p"
    return value


def _image_pixels(size):
    parts = size.split("X")
    if len(parts) != 2:
        return 0, 0, False
    try:
        width, height = int(parts[0].strip()), int(parts[1].strip())
    except ValueError:
        return 0, 0, False
    if width <= 0 or height <= 0:
        return 0, 0, False
    return width, height, True


def _quality_label(quality):
    return {"low": "低质量", "medium": "中质量", "high": "高质量", "xhigh": "超高质量",
            "max": "最高质量", "standard": "", "": ""}.get(quality, quality)


def _image_quality(image, quality):
    quality = (quality or "").strip().lower()
    output = image.get("output") or {}
    if quality in ("", "auto", "any"):
        if image.get("auto_quality"):
            return image["auto_quality"]
        quality = image.get("default_quality") or ""
    if quality not in output and len(output) == 1:
        return next(iter(output))
    return quality


def _image_tier(image, size, seedream):
    size = (size or "").strip().replace("×", "x").upper()
    if size in ("", "AUTO"):
        size = (image.get("default_size") or "").upper()
    width, height, pixels = _image_pixels(size)
    if seedream:
        low_max = image.get("low_tier_max_pixels") or 0
        if low_max <= 0:
            low_max = 2610000
        if size in ("1K", "1.5K"):
            return "1K"
        if size in ("2K", "3K", "4K"):
            return "2K"
        if pixels and width * height <= low_max:
            return "1K"
        if pixels:
            return "2K"
        return ""
    if size in ("1K", "2K", "4K"):
        return size
    if pixels and min(width, height) <= 1024:
        return "1K"
    if pixels and min(width, height) <= 2048:
        return "2K"
    if pixels:
        return "4K"
    return ""


def _second_rate(table, resolution):
    for row in table.get("video_official") or []:
        if row.get("resolution") == resolution:
            return row
    return None


def _token_rate(table, resolution):
    for row in table.get("video_token_rates") or []:
        if row.get("resolution") == resolution:
            return row
    return None


def _quote_image(table, target, count):
    image = table.get("image_price_table")
    if image:
        output = image.get("output") or {}
        seedream = output.get("standard") is not None
        tier = _image_tier(image, target.get("size", ""), seedream)
        free_refs = image.get("free_reference_images")
        if free_refs is None:
            free_refs = 1 if seedream else 0
        refs = max(target.get("referenceImages", 0) - free_refs, 0)
        ref_price = image.get("reference") or 0.0
        if target.get("layers"):
            price = (output.get("layers") or {}).get(tier)
            if price is not None:
                basis = f"图层拆分按实际拆出的图层数计费，每层 {_yuan(price)}"
                if refs > 0 and ref_price > 0:
                    basis += f" + 参考图 {refs} 张 × {_yuan(ref_price)}"
                return _variable_unknown("每层 " + _yuan(price), basis)
            return unknown("图层拆分暂无价格")
        quality = _image_quality(image, target.get("quality", ""))
        price = (output.get(quality) or {}).get(tier)
        if price is None:
            return unknown((tier + " " + _quality_label(quality)).strip() + " 暂无价格")
        basis = f"{(tier + ' ' + _quality_label(quality)).strip()} {_yuan(price)}/张 × {count} 张"
        if refs > 0 and ref_price > 0:
            basis += f" + 参考图 {refs} 张 × {_yuan(ref_price)}"
        return _known(price * count + ref_price * refs, False, basis)
    per_request = table.get("per_request_cny")
    if per_request is not None and per_request > 0:
        return _known(per_request * count, False, f"{_yuan(per_request)}/张 × {count} 张")
    return unknown("暂无价格")


def _quote_video(table, target, count):
    resolution = _video_resolution(target.get("resolution", ""))
    if not resolution:
        return unknown("分辨率未定，暂无价格")
    seconds = target.get("seconds", 0)
    if not seconds > 0:
        return _variable_unknown("按量结算", "时长由模型决定，按实际时长结算")
    per_second = table.get("per_second_cny") or {}
    if resolution in per_second:
        rate = per_second[resolution]
        if target.get("referenceVideos", 0) > 0:
            input_rate = (table.get("video_input_per_second_cny") or {}).get(resolution)
            if input_rate is None or input_rate > 0:
                return _variable_unknown("按量结算", f"含参考视频，按生成和参考视频的实际秒数结算（{resolution} {_yuan(rate)}/秒）")
        invoice = table.get("reference_invoice")
        if invoice and target.get("referenceImages", 0) > 0:
            reserve = _round(invoice["reserve_usd"] * invoice["usd_cny"] * 1.5 * count)
            return _reserved(reserve, f"参考生成先扣 {_total(reserve)}，出账后按实际美元账单 × {_num(invoice['usd_cny'])} × 1.5 结算")
        paid, ref_price = 0, 0.0
        if table.get("reference_image_cny") and table["reference_image_cny"] > 0:
            paid = max(target.get("referenceImages", 0) - (table.get("free_reference_images") or 0), 0)
            ref_price = table["reference_image_cny"]
        basis = f"{resolution} {_yuan(rate)}/秒 × {_num(seconds)} 秒"
        if paid > 0:
            basis += f" + 参考图 {paid} 张 × {_yuan(ref_price)}"
        return _known((rate * seconds + ref_price * paid) * count, False, _with_count(basis, count))
    tokens = _token_rate(table, resolution)
    if target.get("referenceVideos", 0) > 0:
        if tokens:
            return _variable_unknown("按量结算", f"含参考视频，按实际视频 Token 结算（{resolution} {_yuan(tokens['input_cny'])}/百万 Token）")
        return _variable_unknown("按量结算", "含参考视频，按实际视频 Token 结算")
    rate = _second_rate(table, resolution)
    if rate:
        basis = _with_count(f"{resolution} {_yuan(rate['output_per_second_cny'])}/秒 × {_num(seconds)} 秒", count) + "，按 Token 折算"
        return _known(rate["output_per_second_cny"] * seconds * count, True, basis)
    if tokens:
        return _variable_unknown("按量结算", f"{resolution} 按实际视频 Token 结算（{_yuan(tokens['output_cny'])}/百万 Token）")
    return unknown(resolution + " 暂无价格")


def _quote_audio(table, target, count):
    input_per_million = table.get("input_cny")
    if table.get("mode") == "tokens" and input_per_million and input_per_million > 0:
        characters = target.get("characters", 0)
        if characters <= 0:
            return unknown("台词为空，暂无价格")
        basis = _with_count(f"{characters} 字 × {_yuan(input_per_million)}/百万字", count)
        return _known(input_per_million / 1e6 * characters * count, True, basis)
    per_request = table.get("per_request_cny")
    if per_request is not None and per_request > 0:
        return _known(per_request * count, False, f"{_yuan(per_request)}/次 × {count} 次")
    return unknown("暂无价格")


def quote(table, target):
    if table is None:
        return unknown("暂无价格")
    count = max(target.get("count", 0), 1)
    invoice = table.get("invoice_billing")
    if invoice:
        reserve = _round(invoice["reservation_cny"] * count)
        return _reserved(reserve, f"先扣 {_total(reserve)}，账单核对后按实际结算")
    kind = target.get("kind")
    if kind == "image":
        return _quote_image(table, target, count)
    if kind == "video":
        return _quote_video(table, target, count)
    if kind == "audio":
        return _quote_audio(table, target, count)
    return unknown("暂无价格")


def summarize(items):
    amount, priced, unknown_count, approx = 0.0, 0, 0, False
    for item in items:
        if item.get("amount") is None:
            unknown_count += 1
            continue
        priced += 1
        amount += item["amount"]
        approx = approx or item.get("approx", False)
    amount = _round(amount)
    label = "约 " if approx else ""
    if priced == 0:
        text = "预计费用：暂无价格，按所选渠道实际计费"
    elif unknown_count == 0:
        text = "预计费用：" + label + _total(amount)
    else:
        text = f"预计费用：已知部分{label}{_total(amount)}，另有 {unknown_count} 项暂无价格"
    return {"amount": amount, "priced": priced, "unknown": unknown_count, "approx": approx, "text": text}