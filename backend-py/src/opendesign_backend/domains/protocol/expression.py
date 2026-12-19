"""protocol manifest 表达式引擎。

JSON 模板 + $-前缀操作符，构造 provider 载荷而不运行插件代码。
$eq/$ne/$in/$json 用 canonical_json 比较：先把数字表示与键顺序归一，相等判断才有意义。
"""
import math

from ...kernel.json_wire import canonical_json
from .helpers import data_mime, data_payload


class ManifestError(Exception):
    pass


def _fmt_float(x):
    if x == math.trunc(x) and abs(x) < 1e15:
        return str(int(x))
    s = repr(x)
    if "e" in s or "E" in s:
        s = format(x, "f").rstrip("0").rstrip(".")
    return s


def manifest_string(value):
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        return _fmt_float(value)
    if isinstance(value, int):
        return str(value)
    return canonical_json(value)


def manifest_float_value(value):
    if isinstance(value, bool):
        return 0.0, False
    if isinstance(value, (int, float)):
        return float(value), True
    if isinstance(value, str):
        try:
            return float(value.strip()), True
        except ValueError:
            return 0.0, False
    return 0.0, False


def manifest_float(value):
    parsed, _ = manifest_float_value(value)
    return parsed


def manifest_int(value):
    return int(manifest_float(value))


def normalize_manifest_number(value):
    if math.trunc(value) == value:
        return int(value)
    return value


def manifest_array(value):
    if value is None:
        return []
    if isinstance(value, list):
        return value
    return [value]


def manifest_object(value):
    return value if isinstance(value, dict) else None


def manifest_empty(value):
    if value is None:
        return True
    if isinstance(value, str):
        return value.strip() == ""
    if isinstance(value, (list, dict)):
        return len(value) == 0
    return False


def manifest_truthy(value):
    if value is None:
        return False
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        n = value.strip().lower()
        return n not in ("", "false", "0", "no", "null")
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, (list, dict)):
        return len(value) > 0
    return True


def manifest_path_value(root, path):
    if path.strip() == "":
        return root
    value = root
    for part in path.strip(".").split("."):
        if isinstance(value, dict):
            value = value.get(part)
        elif isinstance(value, list):
            try:
                index = int(part)
            except ValueError:
                return None
            if index < 0 or index >= len(value):
                return None
            value = value[index]
        else:
            return None
    return value


def _clone_env(env):
    return dict(env)


def interpolate_manifest_string(value, env):
    result = value
    while True:
        start = result.find("{{")
        if start < 0:
            return result
        end_offset = result.find("}}", start + 2)
        if end_offset < 0:
            return result
        path = result[start + 2:end_offset].strip()
        result = result[:start] + manifest_string(manifest_path_value(env, path)) + result[end_offset + 2:]


def evaluate_manifest_value(template, env):
    if template is None or isinstance(template, (bool, int, float)):
        return template
    if isinstance(template, str):
        trimmed = template.strip()
        if trimmed.startswith("${") and trimmed.endswith("}"):
            return manifest_path_value(env, trimmed[2:-1].strip())
        return template
    if isinstance(template, list):
        result = []
        for item in template:
            evaluated = evaluate_manifest_value(item, env)
            if evaluated is not None:
                result.append(evaluated)
        return result
    if isinstance(template, dict):
        if len(template) == 1:
            for operator, operand in template.items():
                if operator.startswith("$"):
                    return evaluate_manifest_operator(operator, operand, env)
        result = {}
        for key, item in template.items():
            evaluated = evaluate_manifest_value(item, env)
            if evaluated is not None:
                result[key] = evaluated
        return result
    raise ManifestError(f"unsupported manifest template value {type(template).__name__}")


def _require_array(operand, operator):
    if not isinstance(operand, list):
        raise ManifestError(f"{operator} requires an array")
    return operand


def _require_object(operand, operator):
    if not isinstance(operand, dict):
        raise ManifestError(f"{operator} requires an object")
    return operand


def evaluate_manifest_operator(operator, operand, env):
    if operator == "$ref":
        if not isinstance(operand, str):
            raise ManifestError("$ref requires a string path")
        return manifest_path_value(env, operand)
    if operator == "$literal":
        return operand
    if operator in ("$coalesce", "$default"):
        for item in _require_array(operand, operator):
            value = evaluate_manifest_value(item, env)
            if not manifest_empty(value):
                return value
        return None
    if operator == "$concat":
        parts = []
        for item in _require_array(operand, operator):
            value = evaluate_manifest_value(item, env)
            if value is not None:
                parts.append(manifest_string(value))
        return "".join(parts)
    if operator == "$concatArrays":
        result = []
        for item in _require_array(operand, operator):
            value = evaluate_manifest_value(item, env)
            result += manifest_array(value)
        return result
    if operator in ("$map", "$flatMap", "$filter"):
        spec = _require_object(operand, operator)
        source = evaluate_manifest_value(spec.get("from"), env)
        alias = manifest_string(spec.get("as")).strip() or "item"
        items = manifest_array(source)
        result = []
        for index, item in enumerate(items):
            child = _clone_env(env)
            child[alias] = item
            child[alias + "Index"] = index
            if operator == "$filter":
                if manifest_truthy(evaluate_manifest_value(spec.get("where"), child)):
                    result.append(item)
                continue
            mapped = evaluate_manifest_value(spec.get("in"), child)
            if operator == "$flatMap":
                result += manifest_array(mapped)
            elif mapped is not None:
                result.append(mapped)
        return result
    if operator == "$indexObject":
        spec = _require_object(operand, operator)
        source = evaluate_manifest_value(spec.get("from"), env)
        alias = manifest_string(spec.get("as")).strip() or "item"
        prefix = manifest_string(evaluate_manifest_value(spec.get("prefix"), env))
        items = manifest_array(source)
        max_items = len(items)
        if spec.get("max") is not None:
            configured = manifest_int(evaluate_manifest_value(spec["max"], env))
            if 0 <= configured < max_items:
                max_items = configured
        result = {}
        for index, item in enumerate(items[:max_items]):
            child = _clone_env(env)
            child[alias] = item
            child[alias + "Index"] = index
            value = evaluate_manifest_value(spec.get("value"), child)
            if value is not None and not manifest_empty(value):
                result[prefix + str(index)] = value
        return result
    if operator in ("$first", "$last"):
        items = manifest_array(evaluate_manifest_value(operand, env))
        if not items:
            return None
        return items[-1] if operator == "$last" else items[0]
    if operator == "$at":
        values = _require_array(operand, operator)
        if len(values) != 2:
            raise ManifestError("$at requires [array, index]")
        items = manifest_array(evaluate_manifest_value(values[0], env))
        index = manifest_int(evaluate_manifest_value(values[1], env))
        if index < 0 or index >= len(items):
            return None
        return items[index]
    if operator == "$len":
        value = evaluate_manifest_value(operand, env)
        if isinstance(value, list):
            return len(value)
        if isinstance(value, dict):
            return len(value)
        if isinstance(value, str):
            return len(value)
        return 0
    if operator == "$split":
        spec = _require_array(operand, operator)
        if len(spec) != 2:
            raise ManifestError("$split requires [value, separator]")
        value = evaluate_manifest_value(spec[0], env)
        sep = manifest_string(evaluate_manifest_value(spec[1], env))
        if sep == "":
            raise ManifestError("$split separator must not be empty")
        return manifest_string(value).split(sep)
    if operator == "$if":
        spec = _require_object(operand, operator)
        if manifest_truthy(evaluate_manifest_value(spec.get("condition"), env)):
            return evaluate_manifest_value(spec.get("then"), env)
        return evaluate_manifest_value(spec.get("else"), env)
    if operator == "$switch":
        spec = _require_object(operand, operator)
        for raw_case in manifest_array(spec.get("cases")):
            item = raw_case if isinstance(raw_case, dict) else {}
            if manifest_truthy(evaluate_manifest_value(item.get("when"), env)):
                return evaluate_manifest_value(item.get("then"), env)
        return evaluate_manifest_value(spec.get("default"), env)
    if operator == "$omitEmpty":
        value = evaluate_manifest_value(operand, env)
        if manifest_empty(value):
            return None
        return value
    if operator in ("$lower", "$upper", "$trim", "$toString", "$toInt", "$toFloat", "$toBool", "$dataMime", "$dataPayload", "$json"):
        value = evaluate_manifest_value(operand, env)
        text = manifest_string(value)
        if operator == "$lower":
            return text.lower()
        if operator == "$upper":
            return text.upper()
        if operator == "$trim":
            return text.strip()
        if operator == "$toString":
            return text
        if operator == "$toInt":
            return manifest_int(value)
        if operator == "$toFloat":
            parsed, ok = manifest_float_value(value)
            return parsed if ok else None
        if operator == "$toBool":
            return manifest_truthy(value)
        if operator == "$dataMime":
            return data_mime(text)
        if operator == "$dataPayload":
            return data_payload(text)
        return canonical_json(value)
    if operator == "$merge":
        result = {}
        for item in _require_array(operand, operator):
            value = evaluate_manifest_value(item, env)
            for key, entry in (manifest_object(value) or {}).items():
                result[key] = entry
        return result
    if operator == "$sortByOrder":
        items = list(manifest_array(evaluate_manifest_value(operand, env)))
        items.sort(key=lambda it: manifest_int(manifest_path_value(it, "order")))
        return items
    if operator in ("$add", "$multiply", "$divide", "$min", "$max"):
        values = _require_array(operand, operator)
        if not values:
            raise ManifestError(f"{operator} requires an array")
        if operator == "$divide":
            if len(values) != 2:
                raise ManifestError("$divide requires [numerator, denominator]")
            numerator = evaluate_manifest_value(values[0], env)
            denominator = evaluate_manifest_value(values[1], env)
            denom = manifest_float(denominator)
            if denom == 0:
                raise ManifestError("$divide denominator must not be zero")
            return normalize_manifest_number(manifest_float(numerator) / denom)
        if operator == "$multiply":
            result = 1.0
        elif operator == "$min":
            result = math.inf
        elif operator == "$max":
            result = -math.inf
        else:
            result = 0.0
        for item in values:
            number = manifest_float(evaluate_manifest_value(item, env))
            if operator == "$multiply":
                result *= number
            elif operator == "$min":
                result = min(result, number)
            elif operator == "$max":
                result = max(result, number)
            else:
                result += number
        return normalize_manifest_number(result)
    if operator == "$ceilStep":
        values = _require_array(operand, operator)
        if len(values) != 2:
            raise ManifestError("$ceilStep requires [value, step]")
        value = evaluate_manifest_value(values[0], env)
        step_value = manifest_float(evaluate_manifest_value(values[1], env))
        if step_value <= 0:
            raise ManifestError("$ceilStep step must be positive")
        return normalize_manifest_number(math.ceil(manifest_float(value) / step_value) * step_value)
    if operator in ("$eq", "$ne", "$gt", "$gte", "$lt", "$lte", "$in", "$and", "$or"):
        return _evaluate_comparison(operator, operand, env)
    if operator == "$not":
        return not manifest_truthy(evaluate_manifest_value(operand, env))
    raise ManifestError(f'unsupported manifest operator "{operator}"')


def _evaluate_comparison(operator, operand, env):
    values = _require_array(operand, operator)
    evaluated = [evaluate_manifest_value(item, env) for item in values]
    if operator in ("$and", "$or"):
        result = operator == "$and"
        for value in evaluated:
            if operator == "$and":
                result = result and manifest_truthy(value)
            else:
                result = result or manifest_truthy(value)
        return result
    if len(evaluated) != 2:
        raise ManifestError(f"{operator} requires two operands")
    left, right = evaluated
    if operator in ("$eq", "$ne"):
        equal = canonical_json(left) == canonical_json(right)
        return not equal if operator == "$ne" else equal
    if operator == "$gt":
        return manifest_float(left) > manifest_float(right)
    if operator == "$gte":
        return manifest_float(left) >= manifest_float(right)
    if operator == "$lt":
        return manifest_float(left) < manifest_float(right)
    if operator == "$lte":
        return manifest_float(left) <= manifest_float(right)
    if operator == "$in":
        left_json = canonical_json(left)
        return any(left_json == canonical_json(item) for item in manifest_array(right))
    return False