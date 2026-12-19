"""助手行为设置。

skillScriptAutoRun 存 system_settings（key=assistant_skill_script_auto_run，value_json 为布尔）。
"""
import json

from ...runtime.dbutil import _db_now

_KEY = "assistant_skill_script_auto_run"


def skill_script_auto_run_enabled(conn):
    row = conn.execute("SELECT value_json FROM system_settings WHERE key = ? LIMIT 1", (_KEY,)).fetchone()
    if row is None:
        return False
    try:
        return bool(json.loads(row[0]))
    except (ValueError, TypeError):
        return False


def set_skill_script_auto_run(conn, enabled):
    encoded = json.dumps(bool(enabled))
    now = _db_now()
    existing = conn.execute("SELECT key FROM system_settings WHERE key = ? LIMIT 1", (_KEY,)).fetchone()
    if existing is None:
        conn.execute("INSERT INTO system_settings (key,value_json,updated_by,created_at,updated_at) "
                     "VALUES (?,?,?,?,?)", (_KEY, encoded, "", now, now))
    else:
        conn.execute("UPDATE system_settings SET value_json = ?, updated_at = ? WHERE key = ?",
                     (encoded, now, _KEY))
    conn.commit()

# ---------------------------------------------------------------------------
# 记忆 / 权限相关开关（阶段 2/4/5）：同样落 system_settings，键名与上面同族。
# ---------------------------------------------------------------------------
_CONFIRM_WRITES_KEY = "assistant_confirm_writes"
_LONG_TERM_MEMORY_KEY = "assistant_long_term_memory"


def _bool_setting(conn, key, default):
    row = conn.execute("SELECT value_json FROM system_settings WHERE key = ? LIMIT 1", (key,)).fetchone()
    if row is None:
        return default
    try:
        return bool(json.loads(row[0]))
    except (ValueError, TypeError):
        return default


def _set_bool_setting(conn, key, enabled):
    encoded = json.dumps(bool(enabled))
    now = _db_now()
    existing = conn.execute("SELECT key FROM system_settings WHERE key = ? LIMIT 1", (key,)).fetchone()
    if existing is None:
        conn.execute("INSERT INTO system_settings (key,value_json,updated_by,created_at,updated_at) "
                     "VALUES (?,?,?,?,?)", (key, encoded, "", now, now))
    else:
        conn.execute("UPDATE system_settings SET value_json = ?, updated_at = ? WHERE key = ?",
                     (encoded, now, key))
    conn.commit()


def confirm_writes_enabled(conn):
    """写类工具是否需要用户逐次确认（默认关闭）。"""
    return _bool_setting(conn, _CONFIRM_WRITES_KEY, False)


def set_confirm_writes(conn, enabled):
    _set_bool_setting(conn, _CONFIRM_WRITES_KEY, enabled)


def long_term_memory_enabled(conn):
    """长期记忆（本地文件式）是否启用，默认开启。"""
    return _bool_setting(conn, _LONG_TERM_MEMORY_KEY, True)


def set_long_term_memory(conn, enabled):
    _set_bool_setting(conn, _LONG_TERM_MEMORY_KEY, enabled)
