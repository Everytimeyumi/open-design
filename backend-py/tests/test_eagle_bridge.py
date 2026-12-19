"""Eagle 桥接域测试（loopback 校验 / jailed-read 负例 / 媒体 data-URL 门 / 假传输）。"""
import os
import pathlib

import pytest

from opendesign_backend.kernel.errors import AppError
from opendesign_backend.domains import eagle_bridge


# --- validate_base_url ---

def test_validate_base_url_default():
    assert eagle_bridge.validate_base_url("") == "http://127.0.0.1:41595"
    assert eagle_bridge.validate_base_url("http://127.0.0.1:41595") == "http://127.0.0.1:41595"
    assert eagle_bridge.validate_base_url("http://localhost:41595/") == "http://localhost:41595"


@pytest.mark.parametrize("url", [
    "https://127.0.0.1:41595", "http://127.0.0.1:8080", "http://192.168.1.5:41595",
    "http://127.0.0.1:41595/api", "http://127.0.0.1:41595/?x=1", "http://user@127.0.0.1:41595",
    "http://evil.example.com:41595",
])
def test_validate_base_url_rejected(url):
    with pytest.raises(AppError):
        eagle_bridge.validate_base_url(url)


# --- valid_item_id ---

def test_valid_item_id():
    assert eagle_bridge.valid_item_id("abc123") is True
    for bad in ("", " ", ".", "..", "a/b", "a\\b", "a:b", "a?b", "a*b", "a<b", "a|b", " a", "a\x00b", "a\x7fb"):
        assert eagle_bridge.valid_item_id(bad) is False, bad


# --- is_media_data_url ---

def test_is_media_data_url():
    assert eagle_bridge.is_media_data_url("data:image/png;base64,AAAA") is True
    assert eagle_bridge.is_media_data_url("data:video/mp4;base64,AAAA") is True
    assert eagle_bridge.is_media_data_url("data:audio/wav;base64,AAAA") is True
    assert eagle_bridge.is_media_data_url("data:text/plain,hello") is False
    assert eagle_bridge.is_media_data_url("https://example.com/a.png") is False
    assert eagle_bridge.is_media_data_url("data:,") is False


# --- jailed library reads ---

@pytest.fixture()
def library(tmp_path):
    root = tmp_path / "library"
    item_dir = root / "images" / "item1.info"
    item_dir.mkdir(parents=True)
    (item_dir / "photo.png").write_bytes(b"original")
    (item_dir / "photo_thumbnail.png").write_bytes(b"thumb")
    (item_dir / "metadata.json").write_text("{}")
    return root


def test_original_path_resolves_original(library):
    thumb = str(library / "images" / "item1.info" / "photo_thumbnail.png")
    resolved = eagle_bridge.original_path(thumb, "item1", str(library))
    assert resolved.endswith("photo.png")


def test_thumbnail_inside_library(library):
    thumb = str(library / "images" / "item1.info" / "photo_thumbnail.png")
    assert eagle_bridge.thumbnail_inside_library(thumb, "item1", str(library)).endswith("photo_thumbnail.png")


def test_original_path_invalid_id(library):
    with pytest.raises(AppError):
        eagle_bridge.original_path(str(library / "images" / "item1.info" / "photo.png"), "../evil", str(library))


def test_original_path_traversal(library):
    with pytest.raises(AppError):
        eagle_bridge.original_path(str(library / ".." / "escape.png"), "item1", str(library))


def test_thumbnail_symlink_escape(library, tmp_path):
    outside = tmp_path / "outside.png"
    outside.write_bytes(b"secret")
    item_dir = library / "images" / "item1.info"
    (item_dir / "evil_thumbnail.png").symlink_to(outside)
    with pytest.raises(AppError):
        eagle_bridge.thumbnail_inside_library(str(item_dir / "evil_thumbnail.png"), "item1", str(library))


def test_original_path_symlink_escape(library, tmp_path):
    outside = tmp_path / "outside.png"
    outside.write_bytes(b"secret")
    item_dir = library / "images" / "item1.info"
    (item_dir / "evil.png").symlink_to(outside)
    # thumbnail path 指向 symlink，resolveInside 应拒绝越界
    with pytest.raises(AppError):
        eagle_bridge.original_path(str(item_dir / "evil.png"), "item1", str(library))


def test_library_root_invalid(tmp_path):
    with pytest.raises(AppError):
        eagle_bridge.original_path(str(tmp_path / "x.png"), "item1", "relative/path")


# --- read_media_bytes ---

def test_read_media_bytes_original(library):
    thumb = str(library / "images" / "item1.info" / "photo_thumbnail.png")
    assert eagle_bridge.read_media_bytes("http://127.0.0.1:41595", "item1", thumb, str(library)) == b"original"


def test_read_media_bytes_infers_from_thumbnail(library):
    thumb = str(library / "images" / "item1.info" / "photo_thumbnail.png")
    (library / "images" / "item1.info" / "photo.png").unlink()
    (library / "images" / "item1.info" / "other.png").write_bytes(b"inferred")
    assert eagle_bridge.read_media_bytes("", "item1", thumb, str(library)) == b"inferred"


def test_read_media_bytes_traversal(library, tmp_path):
    outside = tmp_path / "escape.png"
    outside.write_bytes(b"secret")
    thumb = str(library / ".." / "escape.png")
    with pytest.raises(AppError, match="不在当前素材库内"):
        eagle_bridge.read_media_bytes("", "item1", thumb, str(library))


def test_read_media_bytes_symlink_escape(library, tmp_path):
    outside = tmp_path / "outside.png"
    outside.write_bytes(b"secret")
    item_dir = library / "images" / "item1.info"
    thumb = str(item_dir / "photo_thumbnail.png")
    (item_dir / "photo.png").unlink()
    (item_dir / "photo.png").symlink_to(outside)
    with pytest.raises(AppError):
        eagle_bridge.read_media_bytes("", "item1", thumb, str(library))


def test_read_media_bytes_invalid_id(library):
    thumb = str(library / "images" / "item1.info" / "photo_thumbnail.png")
    with pytest.raises(AppError, match="素材 ID 无效"):
        eagle_bridge.read_media_bytes("", "../item1", thumb, str(library))


def test_read_media_bytes_missing(library):
    item_dir = library / "images" / "item1.info"
    thumb = str(item_dir / "photo_thumbnail.png")
    (item_dir / "photo.png").unlink()
    with pytest.raises(AppError, match="原始文件不存在"):
        eagle_bridge.read_media_bytes("", "item1", thumb, str(library))


def test_read_media_bytes_size_limit(library, monkeypatch):
    monkeypatch.setattr(eagle_bridge, "MAX_MEDIA_BYTES", 4)
    thumb = str(library / "images" / "item1.info" / "photo_thumbnail.png")
    with pytest.raises(AppError, match="超过 1 MB 限制"):
        eagle_bridge.read_media_bytes("", "item1", thumb, str(library))


# --- EagleClient with fake transport ---

def _fake_transport(library_path):
    def request_json(method, base, endpoint, payload):
        if endpoint == "/api/library/info":
            return {"status": "success", "data": {
                "applicationVersion": "4.0", "library": {"path": str(library_path), "name": "Lib"},
                "folders": [{"id": "f1", "name": "Folder", "children": [{"id": "f2", "name": "Child"}]}]}}
        if endpoint.startswith("/api/item/list"):
            assert "limit=60" in endpoint
            return {"status": "success", "data": [
                {"id": "item1", "name": "Photo", "ext": ".PNG", "folders": ["f1"], "tags": ["t"]}]}
        if endpoint.startswith("/api/item/thumbnail"):
            return {"status": "success", "data": str(library_path / "images" / "item1.info" / "photo_thumbnail.png")}
        if endpoint == "/api/item/addFromURL":
            return {"status": "success", "data": {"id": "new1"}}
        if endpoint == "/api/folder/create":
            return {"status": "success"}
        raise AssertionError("unexpected endpoint " + endpoint)
    return request_json


def test_client_library_flatten(library):
    client = eagle_bridge.EagleClient(request_json=_fake_transport(library))
    lib = client.library("http://127.0.0.1:41595")
    assert lib["libraryName"] == "Lib"
    assert [(f["id"], f["parentId"]) for f in lib["folders"]] == [("f1", ""), ("f2", "f1")]


def test_client_items_normalize(library):
    client = eagle_bridge.EagleClient(request_json=_fake_transport(library))
    items = client.items("http://127.0.0.1:41595", {"limit": 999})
    assert items[0]["extension"] == "png"
    assert items[0]["folderIds"] == ["f1"]


def test_client_add_item_media_gate(library):
    client = eagle_bridge.EagleClient(request_json=_fake_transport(library))
    with pytest.raises(AppError):
        client.add_item("http://127.0.0.1:41595", {"url": "https://example.com/a.png", "name": "x"})
    with pytest.raises(AppError):
        client.add_item("http://127.0.0.1:41595", {"url": "data:image/png;base64,AAAA", "name": ""})
    created = client.add_item("http://127.0.0.1:41595", {"url": "data:image/png;base64,AAAA", "name": "x"})
    assert created["id"] == "new1"


def test_client_create_folder(library):
    client = eagle_bridge.EagleClient(request_json=_fake_transport(library))
    with pytest.raises(AppError):
        client.create_folder("http://127.0.0.1:41595", "")
    assert client.create_folder("http://127.0.0.1:41595", "New") == {"created": True}


def test_client_open_file_jailed(library):
    client = eagle_bridge.EagleClient(request_json=_fake_transport(library))
    f = client.open_file("http://127.0.0.1:41595", "item1")
    assert f["name"] == "photo.png" and f["mimeType"] == "image/png"


def test_client_open_thumbnail(library):
    client = eagle_bridge.EagleClient(request_json=_fake_transport(library))
    f = client.open_thumbnail("http://127.0.0.1:41595", "item1")
    assert f["name"] == "photo_thumbnail.png"


def test_client_open_file_invalid_id(library):
    client = eagle_bridge.EagleClient(request_json=_fake_transport(library))
    with pytest.raises(AppError):
        client.open_file("http://127.0.0.1:41595", "../evil")