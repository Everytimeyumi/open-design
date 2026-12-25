"""内置技能启动种子。

全新数据目录必须自持内置技能正文、默认安装关系与
显示名修复，否则技能市场与助手都拿不到内置技能。
"""
import json
import sqlite3
from pathlib import Path

from opendesign_backend.api.app import create_app
from opendesign_backend.config import Config
from opendesign_backend.domains import skills

SEED_IDS = {item["skill_id"] for item in json.loads(
    (Path(skills.__file__).parent / "assets" / "builtin_skills.json").read_text())}


def _app(tmp_path):
    return create_app(Config(profile="server", data_dir=str(tmp_path),
                             listen_addr="127.0.0.1:0").with_defaults(), str(tmp_path))


def _query(conn, sql, params=()):
    cur = conn.execute(sql, params)
    return [dict(zip([d[0] for d in cur.description], row)) for row in cur.fetchall()]


def test_fresh_workspace_seeds_builtin_skills_and_packages(tmp_path):
    app = _app(tmp_path)
    conn = app.state.db
    rows = _query(conn, "SELECT id, source, source_type, status, name, version_label, file_count, "
                        "total_bytes, content_hash, created_at, updated_at, sort_weight, tag "
                        "FROM skills WHERE source = 3")
    assert {row["id"] for row in rows} == SEED_IDS
    for row in rows:
        assert row["status"] == 1
        assert row["source_type"] == "builtin"
        assert row["content_hash"]
        assert row["version_label"]
        assert row["file_count"] >= 1
        assert row["total_bytes"] > 0
        # 落库形态：本地时区偏移 + 小数秒去尾零（整秒不留小数）。
        assert row["created_at"].startswith("20")
        assert row["created_at"][-6] == "+" or row["created_at"][-6] == "-"
    versions = _query(conn, "SELECT skill_id, COUNT(*) AS n FROM skill_versions GROUP BY skill_id")
    assert {row["skill_id"] for row in versions} == SEED_IDS
    assert all(row["n"] == 1 for row in versions)
    packages = list((tmp_path / "skill-packages").glob("*/*.zip"))
    assert len(packages) == len(SEED_IDS)
    marker = _query(conn, "SELECT key, value_json FROM system_settings WHERE key = ?",
                    (skills.SKILL_DISPLAY_NAMES_REPAIRED_KEY,))
    assert marker == [{"key": skills.SKILL_DISPLAY_NAMES_REPAIRED_KEY, "value_json": "true"}]


def test_default_added_ids_match_seed_flags(tmp_path):
    app = _app(tmp_path)
    conn = app.state.db
    from_seed = {item["skill_id"] for item in json.loads(
        (Path(skills.__file__).parent / "assets" / "builtin_skills.json").read_text())
        if item.get("default_added")}
    assert set(skills.DEFAULT_ADDED_SKILL_IDS) == from_seed
    added = {row["skill_id"] for row in _query(conn, "SELECT skill_id FROM user_skill_states WHERE added = 1")}
    assert added == from_seed
    # 默认安装的技能必须已带版本，否则前端读不到正文。
    for skill_id in added:
        row = _query(conn, "SELECT current_version_id FROM skills WHERE id = ?", (skill_id,))[0]
        assert row["current_version_id"]


def test_seeding_is_idempotent_and_preserves_user_state(tmp_path):
    app = _app(tmp_path)
    conn = app.state.db
    conn.execute("UPDATE user_skill_states SET liked = 1 WHERE skill_id = ?",
                 (skills.DEFAULT_ADDED_SKILL_IDS[0],))
    conn.commit()
    before = _query(conn, "SELECT id, content_hash, updated_at, current_version_id, name FROM skills WHERE source = 3")
    version_count = conn.execute("SELECT COUNT(*) FROM skill_versions").fetchone()[0]

    skills.ensure_builtin_skills(conn)
    skills.ensure_skill_packages(conn, str(tmp_path))
    conn.commit()

    after = _query(conn, "SELECT id, content_hash, updated_at, current_version_id, name FROM skills WHERE source = 3")
    assert after == before
    assert conn.execute("SELECT COUNT(*) FROM skill_versions").fetchone()[0] == version_count
    liked = conn.execute("SELECT liked, added FROM user_skill_states WHERE skill_id = ?",
                         (skills.DEFAULT_ADDED_SKILL_IDS[0],)).fetchone()
    assert (liked[0], liked[1]) == (1, 1)


def test_builtin_ids_removed_from_preset_get_retired(tmp_path):
    app = _app(tmp_path)
    conn = app.state.db
    conn.execute(
        "INSERT INTO skills (id, owner_id, name, description, instruction, status, source, source_type,"
        " sort_weight, tag, is_private, created_at, updated_at) "
        "VALUES ('gone-builtin','opendesign-official','旧内置','desc','body',1,3,'builtin',10,'drama',0,"
        "'2026-01-01 00:00:00+08:00','2026-01-01 00:00:00+08:00')")
    user_id = conn.execute("SELECT id FROM workspaces ORDER BY created_at ASC LIMIT 1").fetchone()[0]
    conn.execute("INSERT INTO user_skill_states (id, user_id, skill_id, added, liked, auto_update,"
                 " created_at, updated_at) VALUES ('st1', ?, 'gone-builtin', 1, 0, 1,"
                 " '2026-01-01 00:00:00+08:00','2026-01-01 00:00:00+08:00')", (user_id,))
    conn.commit()

    skills.ensure_builtin_skills(conn)
    conn.commit()

    retired = _query(conn, "SELECT status, auto_update FROM skills WHERE id = 'gone-builtin'")[0]
    assert retired == {"status": 0, "auto_update": 0}
    state = _query(conn, "SELECT added, auto_update FROM user_skill_states WHERE id = 'st1'")[0]
    assert state == {"added": 0, "auto_update": 0}
    assert _query(conn, "SELECT status FROM skills WHERE id = ?", (skills.DEFAULT_ADDED_SKILL_IDS[0],))[0]["status"] == 1


def test_retire_external_skills_clears_local_directory_source(tmp_path):
    app = _app(tmp_path)
    conn = app.state.db
    conn.execute(
        "INSERT INTO skills (id, owner_id, name, description, instruction, status, source, source_type,"
        " auto_update, is_private, created_at, updated_at) VALUES ('local1','u','本地技能','desc','body',"
        " 1,1,'local',1,0,'2026-01-01 00:00:00+08:00','2026-01-01 00:00:00+08:00')")
    conn.execute("INSERT INTO user_skill_states (id, user_id, skill_id, added, liked, auto_update,"
                 " created_at, updated_at) VALUES ('st2','u','local1',1,1,1,"
                 " '2026-01-01 00:00:00+08:00','2026-01-01 00:00:00+08:00')")
    conn.execute("INSERT INTO system_settings (key, value_json, updated_by, created_at, updated_at) "
                 "VALUES ('local_skills_directory', '\"/tmp/skills\"', '', "
                 "'2026-01-01 00:00:00+08:00','2026-01-01 00:00:00+08:00')")
    conn.commit()

    skills.retire_external_skills(conn)

    assert _query(conn, "SELECT status, auto_update FROM skills WHERE id = 'local1'")[0] == {"status": 0, "auto_update": 0}
    state = _query(conn, "SELECT added, auto_update, liked FROM user_skill_states WHERE id = 'st2'")[0]
    assert state == {"added": 0, "auto_update": 0, "liked": 1}
    assert conn.execute("SELECT 1 FROM system_settings WHERE key = 'local_skills_directory'").fetchone() is None


def test_display_names_repair_runs_once_and_skips_renamed_skills(tmp_path):
    app = _app(tmp_path)
    conn = app.state.db
    conn.execute("DELETE FROM system_settings WHERE key = ?", (skills.SKILL_DISPLAY_NAMES_REPAIRED_KEY,))
    body = "---\nname: storyboard-script\ndescription: 写分镜\n---\n\n# 分镜脚本\n\n正文\n"
    for skill_id, name in (("tech-named", "storyboard-script"), ("user-renamed", "我改过的名字")):
        conn.execute(
            "INSERT INTO skills (id, owner_id, name, description, instruction, status, source, source_type,"
            " is_private, created_at, updated_at) VALUES (?, 'u', ?, 'desc', ?, 1, 1, 'markdown', 0,"
            " '2026-01-01 00:00:00+08:00','2026-01-01 00:00:00+08:00')", (skill_id, name, body))
    conn.commit()

    skills.ensure_skill_display_names(conn)
    conn.commit()
    names = {row["id"]: row["name"] for row in _query(conn, "SELECT id, name FROM skills WHERE id IN ('tech-named','user-renamed')")}
    assert names == {"tech-named": "分镜脚本", "user-renamed": "我改过的名字"}

    conn.execute("UPDATE skills SET name = 'storyboard-script' WHERE id = 'user-renamed'")
    conn.commit()
    skills.ensure_skill_display_names(conn)
    conn.commit()
    # 标记已存在：第二次启动不再改名。
    assert _query(conn, "SELECT name FROM skills WHERE id = 'user-renamed'")[0]["name"] == "storyboard-script"


def test_invalid_seed_definition_is_rejected(tmp_path, monkeypatch):
    broken = [{"skill_id": "x", "owner_uid": "", "status": 1, "create_time": 1, "update_time": 1}]
    monkeypatch.setattr(skills, "BUILTIN_SKILL_SEED", broken)
    try:
        _app(tmp_path)
    except RuntimeError as error:
        assert "作者 ID 无效" in str(error)
    else:
        raise AssertionError("无效内置技能预设必须启动即失败")


def test_startup_reuses_existing_database_without_duplicate_versions(tmp_path):
    app = _app(tmp_path)
    conn = app.state.db
    count = conn.execute("SELECT COUNT(*) FROM skill_versions").fetchone()[0]
    sqlite_path = tmp_path / "open_ai_canvas.db"
    conn.close()

    second = create_app(Config(profile="server", data_dir=str(tmp_path),
                               listen_addr="127.0.0.1:0").with_defaults(), str(tmp_path))
    assert sqlite_path.exists()
    assert second.state.db.execute("SELECT COUNT(*) FROM skill_versions").fetchone()[0] == count
    assert second.state.db.execute("SELECT COUNT(*) FROM skills WHERE source = 3").fetchone()[0] == len(SEED_IDS)
    assert isinstance(second.state.db, sqlite3.Connection)


def test_design_methods_have_registered_packages(tmp_path):
    from opendesign_backend.domains.assistant_engine.design_profiles import catalog
    from opendesign_backend.domains.skill.packages import pinned_instruction
    conn = _app(tmp_path).state.db
    uid = conn.execute("SELECT id FROM workspaces LIMIT 1").fetchone()[0]
    expected = {key for card in catalog().values() for key in card.get("skills", []) + card.get("optional", [])}
    assert len(expected) == 24
    for key in expected:
        row = conn.execute("SELECT current_version_id,content_hash FROM skills WHERE id=?", (key,)).fetchone()
        assert row and all(row)
        skills.set_skill_added(conn, uid, key, True)
        text = pinned_instruction(conn, tmp_path, uid, key, *row)["instruction"]
        for section in ("输入示例", "反例", "输出模板", "检查"):
            assert section in text
