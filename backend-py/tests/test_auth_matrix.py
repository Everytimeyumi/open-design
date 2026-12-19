# -*- coding: utf-8 -*-
"""G2 路由鉴权声明门禁（数据安全）。

目的：api/auth.py 的 AuthMatrixMiddleware 是程序式统一拦截，鉴权主体分四类
（desktop=桌面令牌默认路径 / business=命中 business_catalog.json 且 loopback+注册态 /
ops=/api/ops 管理入口 / public=健康探针）。新增端点若忘了落入鉴权分支就是裸奔。
本门禁不 import api/app.py（组合根有运行时副作用），改用 ast 静态解析 api/app.py 与
api/routes/*.py 的三种路由注册
形态——@app.get/post/put/delete/patch/websocket 装饰器（websocket 记 WS）、
@app.api_route(path, methods=[…])、以及 `for _prefix in (字面量元组)` 循环内的
app.add_api_route(f"…{_prefix}…")（eagle 别名）——要求每条路由
都在 tests/auth_route_baseline.json 人工声明鉴权主体，防止新端点绕过/漏配 AuthMatrix。

检查项：
  a) test_all_routes_declared            代码路由集合与基线清单逐条比对：
     代码有基线无 → "新路由未声明鉴权主体"；基线有代码无 → "基线残留已删除路由"；
     subject 不在四类枚举内 → 违规；装饰器路径非字面量（f-string/变量）→ dynamic-path 违规。
  b) test_business_routes_match_catalog  subject=business 的基线条目必须按
     method+路径段模式命中 business_catalog.json（仅 :param 段通配，与 auth.py
     _match_business 运行时规则一致），否则违规。
  c) test_public_subject_minimal         subject=public 的基线 path 必须属于
     {/health, /api/health/live}（/api/openapi.yaml 仅当 AST 中存在该路由时允许），
     防"公开"成为偷懒挡箭牌。

模式开关：环境变量 OPENDESIGN_GATE_MODE=strict → 违规 assert 失败；
未设置/其他值 → 开发警告模式，warnings.warn 汇总违规清单后放行。
临时豁免：装饰器行本身或其上一行含
  # OPENDESIGN-GATE: allow G2 reason="非空理由"
该路由视为临时已声明，记入豁免清单；豁免条目无论何种模式都打印（文件:行号:理由）。
"""
import ast
import json
import os
import re
import warnings
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
BACKEND_DIR = TESTS_DIR.parent
API_DIR = BACKEND_DIR / "src" / "opendesign_backend" / "api"
APP_PY = API_DIR / "app.py"
ROUTES_DIR = API_DIR / "routes"
CATALOG_JSON = API_DIR / "business_catalog.json"
BASELINE_JSON = TESTS_DIR / "auth_route_baseline.json"

# 路由注册装饰器白名单：app.<attr> → HTTP 方法大写（websocket 记 WS）。
ROUTE_DECORATORS = {"get": "GET", "post": "POST", "put": "PUT",
                    "delete": "DELETE", "patch": "PATCH", "websocket": "WS"}
SUBJECTS = frozenset({"desktop", "business", "ops", "public"})
PUBLIC_ALLOWED = frozenset({"/health", "/api/health/live"})
OPENAPI_PATH = "/api/openapi.yaml"
# 豁免指令：reason 必须非空（"([^"]+)"）。
GATE_ALLOW_RE = re.compile(r'OPENDESIGN-GATE:\s*allow\s+G2\s+reason="([^"]+)"')


def _strict_mode() -> bool:
    """strict 模式在调用时读取环境变量，便于 monkeypatch/子进程分别验证两种模式。"""
    return os.environ.get("OPENDESIGN_GATE_MODE") == "strict"


def _report(test_name: str, violations: list, exempted: list) -> None:
    """豁免清单任何模式都打印（文件:行号:理由）；违规按模式决定拦截或警告放行。"""
    for method, path, lineno, reason, fname in exempted:
        warnings.warn(f'[G2 豁免生效] {fname}:{lineno}: {method} {path or "<动态路径>"} '
                      f'reason="{reason}"', stacklevel=2)
    if not violations:
        return
    listing = "\n".join(f"  - {v}" for v in violations)
    if _strict_mode():
        raise AssertionError(f"G2 门禁（{test_name}）发现 {len(violations)} 处违规：\n{listing}")
    warnings.warn(f"[G2 开发警告模式，未拦截] {test_name} 发现 {len(violations)} 处违规：\n{listing}",
                  stacklevel=2)


def _collect_routes():
    """AST 扫描 api/app.py + api/routes/*.py 的路由注册（只解析源码文本，绝不 import 组合根）。

    支持三种注册形态：
      1) @app.get/post/put/delete/patch/websocket 装饰器（路径字面量）；
      2) @app.api_route(path, methods=[…]) 装饰器 → 每 method 一条（如 /api/ai/custom 9 法）；
      3) `for _prefix in ("…",…):` 循环体内 app.add_api_route(f"…{_prefix}…", methods=[…])
         → 前缀×模板笛卡尔展开（eagle 三别名 ×6 调用 = 18 条，app.py:917-923）。

    返回 (declared, exempted, dynamic)：
      declared  —— [(method, path)] 未豁免且路径可静态展开的路由；
      exempted  —— [(method, path_or_None, lineno, reason, fname)] 带 G2 豁免指令的条目；
      dynamic   —— 路径无法静态判定（f-string 含未知变量等）的违规描述列表。
    豁免指令基于原始行文本判定（ast 丢弃注释），检查注册行本身与其上一行。
    """
    declared, exempted, dynamic = [], [], []
    sources = [APP_PY]
    if ROUTES_DIR.is_dir():
        sources += sorted(ROUTES_DIR.rglob("*.py"))
    for fpath in sources:
        _parse_file(fpath, declared, exempted, dynamic)
    return declared, exempted, dynamic


def _parse_file(fpath, declared, exempted, dynamic):
    source = fpath.read_text(encoding="utf-8")
    lines = source.splitlines()
    tree = ast.parse(source)
    fname = fpath.name

    def _literal_path(node, loop_var=None, prefix=None):
        """Constant 或仅以 {loop_var} 为占位的 f-string → 字面 path；否则 None。

        注意：f"…/{{itemId}}/…" 的双花括号在 JoinedStr 里是普通字符常量，天然保留。
        """
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value
        if isinstance(node, ast.JoinedStr):
            parts = []
            for value in node.values:
                if isinstance(value, ast.Constant) and isinstance(value.value, str):
                    parts.append(value.value)
                elif (loop_var is not None and isinstance(value, ast.FormattedValue)
                        and isinstance(value.value, ast.Name) and value.value.id == loop_var):
                    parts.append(prefix)
                else:
                    return None
            return "".join(parts)
        return None

    def _methods_of(call):
        """keywords 里的 methods=[字面量列表] → 大写方法名列表；缺失/非字面量 → None。"""
        for kw in call.keywords or ():
            if kw.arg == "methods" and isinstance(kw.value, ast.List):
                out = []
                for el in kw.value.elts:
                    if isinstance(el, ast.Constant) and isinstance(el.value, str):
                        out.append(el.value.upper())
                    else:
                        return None
                return out
        return None

    def _exemption_reason(lineno):
        for probe in (lineno, lineno - 1):
            if 1 <= probe <= len(lines):
                match = GATE_ALLOW_RE.search(lines[probe - 1])
                if match:
                    return match.group(1)
        return None

    def _register(methods, path, lineno, kind):
        reason = _exemption_reason(lineno)
        if path is None:
            if reason is None:
                dynamic.append(f"dynamic-path: {kind} @ {fname}:{lineno} "
                               f"路径非字面量（f-string/变量），无法静态判定鉴权主体")
            return
        for method in methods:
            if reason is not None:
                exempted.append((method, path, lineno, reason, fname))
            else:
                declared.append((method, path))

    for node in ast.walk(tree):
        if isinstance(node, ast.For):
            # 形态 3：字面量元组循环内的 app.add_api_route。
            if not (isinstance(node.target, ast.Name)
                    and isinstance(node.iter, ast.Tuple) and node.iter.elts
                    and all(isinstance(el, ast.Constant) and isinstance(el.value, str)
                            for el in node.iter.elts)):
                continue
            prefixes = [el.value for el in node.iter.elts]
            for stmt in node.body:
                if not (isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call)):
                    continue
                call = stmt.value
                if not (isinstance(call.func, ast.Attribute)
                        and isinstance(call.func.value, ast.Name)
                        and call.func.value.id == "app"
                        and call.func.attr == "add_api_route" and call.args):
                    continue
                methods = _methods_of(call)
                if methods is None:
                    continue
                for prefix in prefixes:
                    path = _literal_path(call.args[0], node.target.id, prefix)
                    _register(methods, path, call.lineno, f"add_api_route[{prefix}]")
            continue
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for dec in node.decorator_list:
            if not (isinstance(dec, ast.Call)
                    and isinstance(dec.func, ast.Attribute)
                    and isinstance(dec.func.value, ast.Name)
                    and dec.func.value.id == "app"
                    and (dec.func.attr in ROUTE_DECORATORS or dec.func.attr == "api_route")):
                continue
            if dec.func.attr == "api_route":
                # 形态 2：@app.api_route 多方法注册。
                methods = _methods_of(dec)
                if methods is None:
                    dynamic.append(f"dynamic-path: api_route handler={node.name}() @ {fname}:{dec.lineno} "
                                   f"methods 非字面量列表，无法静态判定")
                    continue
                path = _literal_path(dec.args[0]) if dec.args else None
                _register(methods, path, dec.lineno, f"api_route handler={node.name}()")
                continue
            method = ROUTE_DECORATORS[dec.func.attr]
            literal = bool(dec.args) and isinstance(dec.args[0], ast.Constant) \
                and isinstance(dec.args[0].value, str)
            path = dec.args[0].value if literal else None
            _register([method], path, dec.lineno, f"{method} handler={node.name}()")
    return declared, exempted, dynamic


def _load_baseline() -> list:
    """读取基线路由清单，缺字段/结构错误直接视为违规（不静默跳过）。"""
    data = json.loads(BASELINE_JSON.read_text(encoding="utf-8"))
    routes = data["routes"]
    assert isinstance(routes, list), "基线 routes 必须是列表"
    return routes


def _match_catalog(method: str, path: str, catalog: list) -> bool:
    """按 auth.py _match_business 同规则匹配 catalog：剥 /api 前缀后逐段比较，
    仅 :param 段通配（*filepath 段运行时按字面比较，故此处也不通配）。"""
    p = path.removeprefix("/api")
    for tool in catalog:
        if tool["method"] != method:
            continue
        a, b = tool["path"].split("/"), p.split("/")
        if len(a) != len(b):
            continue
        match = True
        for i in range(1, len(a)):
            if b[i] in ("", ".", "..") or "\\" in b[i] or "%" in b[i] \
                    or (not a[i].startswith(":") and a[i] != b[i]):
                match = False
                break
        if match:
            return True
    return False


def test_all_routes_declared():
    """每条代码路由必须在基线声明鉴权主体；基线不得残留已删除路由。"""
    declared, exempted, dynamic = _collect_routes()
    baseline_routes = _load_baseline()
    violations = list(dynamic)
    declared_set = set(declared)
    # 豁免条目视为"临时已声明"：计入代码侧集合，避免误报基线残留。
    code_set = declared_set | {(m, p) for m, p, _, _, _ in exempted if p is not None}
    base_set = {(e.get("method"), e.get("path")) for e in baseline_routes}
    for method, path in sorted(code_set - base_set):
        violations.append(f"新路由未声明鉴权主体：{method} {path}"
                          f"（须登记 tests/auth_route_baseline.json，或在 app.py 装饰器处加 "
                          f'OPENDESIGN-GATE: allow G2 reason="..." 临时豁免）')
    for method, path in sorted(base_set - code_set):
        violations.append(f"基线残留已删除路由：{method} {path}（须人工同步基线）")
    for entry in baseline_routes:
        if entry.get("subject") not in SUBJECTS:
            violations.append(f"基线 subject 非法：{entry.get('method')} {entry.get('path')} "
                              f"subject={entry.get('subject')!r}（合法值：desktop/business/ops/public）")
    _report("test_all_routes_declared", violations, exempted)


def test_business_routes_match_catalog():
    """subject=business 的基线条目必须能命中 business_catalog.json，防口头声明。"""
    baseline_routes = _load_baseline()
    catalog = json.loads(CATALOG_JSON.read_text(encoding="utf-8"))
    violations = [
        f"基线 business 主体无法匹配 business_catalog：{e['method']} {e['path']}"
        for e in baseline_routes
        if e.get("subject") == "business"
        and not _match_catalog(e.get("method", ""), e.get("path", ""), catalog)
    ]
    _report("test_business_routes_match_catalog", violations, [])


def test_public_subject_minimal():
    """public 主体仅限健康探针；/api/openapi.yaml 仅当代码中存在该路由时才允许。"""
    declared, exempted, _ = _collect_routes()
    allowed = set(PUBLIC_ALLOWED)
    code_paths = {p for _, p in declared} | {p for _, p, _, _, _ in exempted if p is not None}
    if OPENAPI_PATH in code_paths:
        allowed.add(OPENAPI_PATH)
    baseline_routes = _load_baseline()
    violations = [
        f"基线 public 主体越界：{e['method']} {e['path']}（允许集合：{sorted(allowed)}）"
        for e in baseline_routes
        if e.get("subject") == "public" and e.get("path") not in allowed
    ]
    _report("test_public_subject_minimal", violations, [])
