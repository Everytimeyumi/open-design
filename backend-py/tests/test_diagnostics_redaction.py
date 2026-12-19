"""诊断脱敏字节语义测试。"""
from opendesign_backend.domains.diagnostics import redaction as r


def test_identifier_charset_and_length():
    assert r.sanitize_identifier("good.id-1:2_x") == "good.id-1:2_x"
    assert r.sanitize_identifier("  trimmed  ") == "trimmed"
    assert r.sanitize_identifier("bad id") == ""
    assert r.sanitize_identifier("bad!") == ""
    assert r.sanitize_identifier("") == ""
    assert r.sanitize_identifier("a" * 96) == "a" * 96
    assert r.sanitize_identifier("a" * 97) == ""
    assert r.sanitize_identifier("中文") == ""


def test_operation_id_charset_no_trim():
    assert r.sanitize_operation_id("op:1-2_3") == "op:1-2_3"
    assert r.sanitize_operation_id("op.dot") == ""
    assert r.sanitize_operation_id(" leading") == ""
    assert r.sanitize_operation_id("a" * 128) == "a" * 128
    assert r.sanitize_operation_id("a" * 129) == ""


def test_each_marker_redacted():
    cases = {
        "authorization": "Authorization: abc123 tail",
        "cookie": "cookie: session=abc123 tail",
        "set-cookie": "set-cookie: id=abc123 tail",
        "x-goog-api-key": "x-goog-api-key: abc123 tail",
        "x-canvas-upstream-headers": "x-canvas-upstream-headers: abc123 tail",
        "api_key": "api_key=abc123 tail",
        "api-key": "api-key: abc123 tail",
        "apikey": "apikey=abc123 tail",
        "access_key": "access_key=abc123 tail",
        "access-key": "access-key: abc123 tail",
        "secret_key": "secret_key=abc123 tail",
        "secret-key": "secret-key: abc123 tail",
        "password": "password=abc123 tail",
        "token=": "token=abc123 tail",
    }
    for marker, text in cases.items():
        out = r.redact_text(text, 4000)
        assert "abc123" not in out, f"{marker} leaked: {out}"
        assert "[REDACTED]" in out, f"{marker} not redacted: {out}"
        assert out.endswith(" tail"), f"{marker} ate trailing text: {out}"


def test_marker_case_insensitive_and_separator_skip():
    assert r.redact_text("AUTHORIZATION:::  secret值 x", 4000).startswith("AUTHORIZATION:::  [REDACTED]")
    assert r.redact_text("Api_Key = hello world", 4000) == "Api_Key = [REDACTED] world"


def test_value_delimiter_boundaries():
    assert r.redact_text("api_key=abc\" rest", 4000) == "api_key=[REDACTED]\" rest"
    assert r.redact_text("api_key=abc,rest", 4000) == "api_key=[REDACTED],rest"
    assert r.redact_text("api_key=abc;rest", 4000) == "api_key=[REDACTED];rest"
    assert r.redact_text("api_key=abc}rest", 4000) == "api_key=[REDACTED]}rest"
    assert r.redact_text("api_key=abc]rest", 4000) == "api_key=[REDACTED]]rest"
    assert r.redact_text("api_key=abc>rest", 4000) == "api_key=[REDACTED]>rest"
    assert r.redact_text("api_key=abc\nrest", 4000) == "api_key=[REDACTED]\nrest"
    assert r.redact_text('api_key="abc" rest', 4000) == 'api_key="abc" rest'


def test_empty_value_not_redacted():
    assert r.redact_text("api_key= rest", 4000) == "api_key= [REDACTED]"
    assert r.redact_text("token=", 4000) == "token="
    assert r.redact_text("api_key=", 4000) == "api_key="


def test_url_query_fragment_strip():
    assert r.redact_text("see https://x.com/p?a=1&b=2#frag end", 4000) == "see https://x.com/p end"
    assert r.redact_text("http://host/path?q=1 tail", 4000) == "http://host/path tail"
    assert r.redact_text("https://host/p#section tail", 4000) == "https://host/p tail"
    assert r.redact_text("no url here", 4000) == "no url here"


def test_url_delimiter_boundary():
    assert r.redact_text('link "https://x.com/p?a=1" rest', 4000) == 'link "https://x.com/p" rest'
    assert r.redact_text("<https://x.com/p?a=1> rest", 4000) == "<https://x.com/p> rest"


def test_rune_truncation_appends_ellipsis():
    assert r.redact_text("a" * 50, 10) == "a" * 10 + "..."
    assert r.redact_text("short", 10) == "short"
    assert r.truncate_runes("中文中文中文", 2) == "中文..."
    assert r.truncate_runes("ab", 5) == "ab"


def test_sanitize_path_cuts_query_fragment():
    assert r.sanitize_path("/path/x?token=secret#f") == "/path/x"
    assert r.sanitize_path("  /a/b  ") == "/a/b"
    assert r.sanitize_path("") == ""
    assert r.sanitize_path("/a?b") == "/a"


def test_bounded_int_clamps():
    assert r.bounded_int(-5, 0, 100) == 0
    assert r.bounded_int(500, 0, 100) == 100
    assert r.bounded_int(50, 0, 100) == 50
    assert r.bounded_int(900, 0, 599) == 599
    assert r.bounded_int(90000000, 0, 86400000) == 86400000


def test_client_event_field_limits_and_clamps():
    event = {"id": "evt1", "message": "m" * 5000, "level": "info", "durationMs": -1, "httpStatus": 999,
             "timestamp": "2026-01-01T00:00:00Z", "route": "/x?secret=1"}
    out = r.sanitize_client_event(event)
    assert len(out["message"]) == 4000 + 3
    assert "durationMs" not in out
    assert out["httpStatus"] == 599
    assert out["route"] == "/x"
    assert out["id"] == "evt1"


def test_task_record_ownership_fields_and_node_ids():
    task = {"id": "t1", "status": "failed", "progress": 150, "attempts": 200,
            "input_json": '{"metadata":{"outputNodeIds":["n1","n2"]}}',
            "created_at": "2026-01-01T00:00:00Z", "updated_at": "2026-01-02T00:00:00Z"}
    out = r.sanitize_task(task)
    assert out["id"] == "t1"
    assert out["progress"] == 100
    assert out["attempts"] == 100
    assert out["outputNodeIds"] == ["n1", "n2"]
    assert "nodeId" not in out
    assert out["createdAt"] == "2026-01-01T00:00:00Z"


def test_task_single_node_id_promoted():
    task = {"id": "t1", "input_json": '{"metadata":{"nodeId":"n1"}}',
            "created_at": "2026-01-01T00:00:00Z", "updated_at": "2026-01-01T00:00:00Z"}
    out = r.sanitize_task(task)
    assert out["nodeId"] == "n1"
    assert out["outputNodeIds"] == ["n1"]


def test_api_call_omits_empty_and_clamps():
    log = {"id": "c1", "status_code": 700, "poll_count": 20000, "method": "GET",
           "started_at": "2026-01-01T00:00:00Z", "created_at": "2026-01-01T00:00:00Z"}
    out = r.sanitize_api_call(log)
    assert out["statusCode"] == 599
    assert out["pollCount"] == 10000
    assert out["method"] == "GET"
    assert "error" not in out
    assert "source" not in out


def test_media_and_canvas_binding_sanitization():
    media = r.sanitize_media({"phase": "play", "readyState": 9, "errorCode": 99, "width": 70000})
    assert media["readyState"] == 4
    assert media["errorCode"] == 4
    assert media["width"] == 65535
    assert r.sanitize_media(None) is None
    binding = r.sanitize_canvas_binding({"source": "server", "nodeId": "n1", "outputIndex": 1500, "revision": -3})
    assert binding["outputIndex"] == 999
    assert binding["revision"] == 0
    assert r.sanitize_canvas_binding({"source": "evil"}) is None
    assert r.sanitize_canvas_binding(None) is None