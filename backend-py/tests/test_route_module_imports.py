# -*- coding: utf-8 -*-
"""api/ 与 api/routes/ 相对导入可解析门禁（缺陷 R16 回归）。

背景：2026-12-04 架构清理 S4 把 app.py 按域拆成 api/routes/*.py 时，部分文件把包内引用写成
`from ..domains...`。api/routes/ 下的模块属于 `opendesign_backend.api.routes` 包，两点相对导入
指向的是 `opendesign_backend.api`（即 api 包），于是 `..domains` 解析成并不存在的
`opendesign_backend.api.domains`——import 发生在函数体内，静态 import 全部通过，只有真正调用
该接口时才抛 `ModuleNotFoundError: No module named 'opendesign_backend.api.domains'`（HTTP 500）。

本门禁用 ast 静态解析 + importlib 解析语义双重校验：
  a) test_relative_imports_resolve   每个相对导入按 Python 语义解析成绝对模块名后必须真实存在；
  b) test_route_modules_importable    api/routes/*.py 逐个可正常 import（覆盖模块级导入）；
  c) test_route_modules_avoid_parent_domain_alias
                                     api/routes/ 下不得再出现 `..domains` / `..runtime` / `..kernel`
                                     这类「少一个点」的写法，防止回归；
  d) test_ops_orders_endpoint_returns_envelope / test_assistant_generation_orders_returns_envelope
                                     真实 HTTP 调用两个曾因该缺陷 500 的端点，断言返回业务信封而非 500。

不 import api/app.py 本身（组合根有运行时副作用），仅做静态解析。
"""
import ast
import importlib
import importlib.util
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from opendesign_backend.api.app import create_app
from opendesign_backend.config import Config
from opendesign_backend.runtime.credentials import ensure_owner_token

TESTS_DIR = Path(__file__).resolve().parent
BACKEND_DIR = TESTS_DIR.parent
PACKAGE_DIR = BACKEND_DIR / "src" / "opendesign_backend"
API_DIR = PACKAGE_DIR / "api"
ROUTES_DIR = API_DIR / "routes"
# 这三个包在 opendesign_backend 之下，不在 api 包之下：api/routes/ 里的它们必须用三点导入。
SIBLING_PACKAGES = ("domains", "runtime", "kernel")


def _module_name(path: Path) -> str:
    """文件路径 → 绝对模块名（src 布局，含包 __init__）。"""
    relative = path.relative_to(PACKAGE_DIR).with_suffix("")
    parts = list(relative.parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join([PACKAGE_DIR.name] + parts)


def _resolve(module_name: str, level: int, imported: str | None) -> str:
    """把相对导入按 Python 语义解析成绝对模块名。

    level=1 → 当前包；level=2 → 上一级包；level=3 → 上上级包（api/routes/ 里的 .. 即 api 包）。
    """
    parts = module_name.split(".")
    if parts[-1] != "__init__":  # 模块文件本身不是包，去掉最后一段
        parts = parts[:-1]
    base = parts[: len(parts) - (level - 1)]
    if imported:
        base = base + imported.split(".")
    return ".".join(base)


def _relative_imports(path: Path):
    """产出 (行号, 解析后的绝对模块名) 列表。"""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    module_name = _module_name(path)
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.level:
            found.append((node.lineno, _resolve(module_name, node.level, node.module)))
    return found


def _exists(module_name: str) -> bool:
    try:
        return importlib.util.find_spec(module_name) is not None
    except (ImportError, ValueError):
        return False


def _api_sources():
    return sorted(API_DIR.glob("*.py")) + sorted(ROUTES_DIR.glob("*.py"))


def test_api_sources_exist():
    """前置：扫描面不能为空，否则门禁会静默放行。"""
    assert ROUTES_DIR.is_dir()
    assert len(list(ROUTES_DIR.glob("*.py"))) >= 9


def test_relative_imports_resolve():
    """所有相对导入都必须解析到真实存在的模块（红：R16 的 `..domains` 解析到不存在的包）。"""
    broken = []
    for path in _api_sources():
        for lineno, target in _relative_imports(path):
            if not _exists(target):
                broken.append(f"{path.relative_to(BACKEND_DIR)}:{lineno} → {target}")
    assert not broken, "相对导入解析不到目标模块：\n" + "\n".join(broken)


def test_route_modules_importable():
    """api/routes/ 下每个模块都要能真正 import（覆盖模块级导入的断链）。"""
    modules = [f"opendesign_backend.api.routes.{path.stem}" for path in sorted(ROUTES_DIR.glob("*.py"))]
    assert modules
    for module in modules:
        importlib.import_module(module)


def test_route_modules_avoid_parent_domain_alias():
    """api/routes/ 下禁用少一个点的写法（`..domains` 应为 `...domains`）。

    api/routes/ 的包是 `opendesign_backend.api.routes`：两点指向 `opendesign_backend.api`，
    而 domains/runtime/kernel 在 `opendesign_backend` 之下，必须用三点。
    """
    offenders = []
    for path in sorted(ROUTES_DIR.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.ImportFrom) or node.level != 2:
                continue
            if node.module and node.module.split(".")[0] in SIBLING_PACKAGES:
                offenders.append(f"{path.relative_to(BACKEND_DIR)}:{node.lineno} → from {'.' * node.level}{node.module}")
    assert not offenders, "api/routes/ 下的同级包导入层级错误（应为三点）：\n" + "\n".join(offenders)


@pytest.fixture()
def client(tmp_path):
    """真实组合根 + 本机同源客户端：owner 凭据路径与浏览器开发形态一致。"""
    data_dir = str(tmp_path)
    app = create_app(Config().with_defaults(), data_dir)
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 12345)) as c:
        yield c, data_dir


def test_ops_orders_endpoint_returns_envelope(client):
    """`GET /api/ops/orders` 曾因 `..domains` 缺陷 500，应返回业务信封。"""
    c, data_dir = client
    token = ensure_owner_token(data_dir)
    response = c.get("/api/ops/orders", headers={"X-Opendesign-Owner": token})
    assert response.status_code == 200, response.text
    assert response.json()["code"] == 0


def test_assistant_generation_orders_returns_envelope(client):
    """`GET /api/assistant/generation-orders` 曾因 `..domains` 缺陷 500，应返回业务信封。"""
    c, data_dir = client
    token = ensure_owner_token(data_dir)
    issued = c.post("/api/assistant/ui-session", headers={"X-Opendesign-Owner": token}, json={})
    assert issued.status_code == 200, issued.text
    session = issued.json()["data"]["token"]
    response = c.get("/api/assistant/generation-orders", headers={"X-Opendesign-UI-Session": session})
    assert response.status_code == 200, response.text
    assert response.json()["code"] == 0


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
