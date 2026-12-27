"""本地 SQLite 结构账本：登记迁移版本清单并在开库时应用。"""
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

CURRENT_SCHEMA_VERSION = 29

# AgentScope 内嵌自持表的结构资产（Python-only，不进 canonical 账本）。
AGENT_DDL_NAME = "schema_v30.sql"

# canonical 迁移版本清单：v7 为历史空号，永不占用。
CANONICAL_MIGRATIONS = [
    (1, "local-core-schema"),
    (2, "retire-hosted-schema"),
    (3, "task-failure-diagnostics"),
    (4, "task-client-operation"),
    (5, "task-client-operation-hash"),
    (6, "agent-operation-turn-attribution"),
    (8, "reconcile-product-agent-schema"),
    (9, "repair-product-agent-contracts"),
    (10, "assistant-business-turns"),
    (11, "creation-conversations"),
    (12, "canvas-library-drawings"),
    (13, "upload-reservation-witness"),
    (14, "assistant-skill-version-pins"),
    (15, "assistant-permission-and-canvas-snapshots"),
    (16, "assistant-durable-session-binding"),
    (17, "assistant-active-skill-context"),
    (18, "assistant-generation-continuations"),
    (19, "assistant-continuation-intent-fence"),
    (20, "assistant-production-authorization"),
    (21, "skill-market-release-metadata"),
    (22, "canvas-reusable-workflows"),
    (23, "canvas-workflow-source-snapshots"),
    (24, "canvas-workflow-immutable-revisions"),
    (25, "reconcile-preview-assistant-schema"),
    (26, "task-recovery-outcome"),
    (27, "task-opendesign-settlement"),
    (28, "managed-media-query-identity"),
    (29, "task-failure-category"),
]

RECONCILED_INDEXES = [
    ("tasks", "idx_tasks_user_client_op", ["user_id", "client_operation_id"], True,
     "CREATE UNIQUE INDEX idx_tasks_user_client_op ON tasks(user_id, client_operation_id)"),
    ("agent_op_records", "idx_agent_op_records_turn_id", ["turn_id"], False,
     "CREATE INDEX idx_agent_op_records_turn_id ON agent_op_records(turn_id)"),
]

CONVERSATION_INDEXES = [
    ("idx_creation_conversations_user_updated",
     "CREATE INDEX idx_creation_conversations_user_updated ON creation_conversations(user_id, updated_at)"),
    ("idx_creation_conversations_user_import",
     "CREATE UNIQUE INDEX idx_creation_conversations_user_import ON creation_conversations(user_id, import_operation_id) "
     "WHERE import_operation_id IS NOT NULL AND import_operation_id != ''"),
]


class SchemaError(RuntimeError):
    pass


def _has_table(conn, name):
    row = conn.execute(
        "SELECT COUNT(*) FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)
    ).fetchone()
    return row[0] > 0


def ledger_rows(conn):
    if not _has_table(conn, "local_schema_migrations"):
        return []
    return conn.execute(
        "SELECT version, name, applied_at FROM local_schema_migrations ORDER BY version"
    ).fetchall()


def current_version(conn):
    rows = ledger_rows(conn)
    return rows[-1][0] if rows else 0


def assert_ledger_immutable(conn, frozen):
    for old in frozen:
        actual = conn.execute(
            "SELECT version, name, applied_at FROM local_schema_migrations WHERE version = ?",
            (old[0],),
        ).fetchone()
        if actual is None:
            raise SchemaError(f"历史迁移身份丢失: v{old[0]} {old[1]}")
        if actual[1] != old[1] or actual[2] != old[2]:
            raise SchemaError(
                f"历史迁移身份被改写: v{old[0]} 原 {old[1]} {old[2]} 现 {actual[1]} {actual[2]}"
            )


def _index_matches(conn, table, name, columns, unique):
    for row in conn.execute(f"PRAGMA index_list({table})"):
        if row[1] != name:
            continue
        if bool(row[2]) != unique or row[4]:
            return False
        actual = [r[2] for r in conn.execute(f"PRAGMA index_info({name})")]
        return actual == columns
    return False


def _primary_key(conn, table, expected):
    actual = [""] * len(expected)
    for row in conn.execute(f"PRAGMA table_info({table})"):
        if row[5] == 0:
            continue
        if row[5] > len(expected):
            raise SchemaError(f"本地数据库表 {table} 主键定义不完整，拒绝自动修复")
        actual[row[5] - 1] = row[1]
    if actual != expected:
        raise SchemaError(f"本地数据库表 {table} 主键定义不完整，拒绝自动修复")


def _has_column(conn, table, column):
    return any(r[1] == column for r in conn.execute(f"PRAGMA table_info({table})"))


def require_reconciled_schema(conn):
    _primary_key(conn, "tasks", ["id"])
    for table in ("image_submissions", "agent_op_records"):
        if not _has_table(conn, table):
            raise SchemaError("本地图片恢复或 Agent 操作表缺失，请从备份恢复或使用修复迁移")
    for column in ("failure_diagnostics", "client_operation_id", "client_operation_hash"):
        if not _has_column(conn, "tasks", column):
            raise SchemaError(f"本地任务结构缺失列 {column}")
    if not _has_column(conn, "agent_op_records", "turn_id"):
        raise SchemaError("本地 Agent 幂等或回合归属结构缺失")
    _primary_key(conn, "image_submissions", ["attempt_id"])
    _primary_key(conn, "agent_op_records", ["user_id", "op_id"])


def reconcile_indexes(conn):
    for table, name, columns, unique, ddl in RECONCILED_INDEXES:
        if _index_matches(conn, table, name, columns, unique):
            continue
        conn.execute(f"DROP INDEX IF EXISTS {name}")
        conn.execute(ddl)
    if current_version(conn) >= 11:
        for name, ddl in CONVERSATION_INDEXES:
            if not any(r[1] == name for r in conn.execute("PRAGMA index_list(creation_conversations)")):
                conn.execute(ddl)


def verify_open(conn):
    """存量库开库合同：拒降级 + 账本身份不可改写 + 索引/主键 reconcile。返回冻结账本。"""
    current = current_version(conn)
    if current > CURRENT_SCHEMA_VERSION:
        raise SchemaError(
            f"数据库版本 {current} 高于当前程序支持的 {CURRENT_SCHEMA_VERSION}，拒绝降级迁移"
        )
    frozen = ledger_rows(conn)
    occupied = {r[0] for r in frozen}
    missing = [v for v, _ in CANONICAL_MIGRATIONS if v not in occupied and v > current]
    if missing:
        raise SchemaError(f"本地数据库结构版本缺口 {missing}，请启用自动迁移")
    reconcile_indexes(conn)
    require_reconciled_schema(conn)
    assert_ledger_immutable(conn, frozen)
    return frozen


def create_fresh(conn, ddl_path: Path):
    """新库：套用 v29 终态 DDL 资产并登记完整账本（迁移名规范一致，时间用 UTC）。"""
    conn.executescript(ddl_path.read_text(encoding="utf-8"))
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f") + "000Z"
    for version, name in CANONICAL_MIGRATIONS:
        conn.execute(
            "INSERT INTO local_schema_migrations (version, name, applied_at) VALUES (?, ?, ?)",
            (version, name, now),
        )
    conn.commit()
    reconcile_indexes(conn)
    require_reconciled_schema(conn)


def open_workspace_db(db_path: Path, ddl_path: Path):
    # 桌面桥在 AnyIO 线程池里执行，每个请求各占一个线程；sqlite3 以序列化模式
    # 编译时跨线程复用同一连接是安全的，只放开同线程检查。
    conn = sqlite3.connect(db_path, check_same_thread=False)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    if not _has_table(conn, "local_schema_migrations"):
        create_fresh(conn, ddl_path)
    else:
        verify_open(conn)
        conn.commit()
    apply_agent_schema(conn, ddl_path)
    return conn


def apply_agent_schema(conn, ddl_path: Path):
    """AgentScope 自持表（assistant_sessions / assistant_agent_states）。

    不占 canonical 版本号：历史账本里没有这两张表，占用 v30 会让账本快照校验
    （test_db_contract）与存量库开库缺口判定（verify_open）双双变红。
    DDL 全为 IF NOT EXISTS，开库幂等应用。
    """
    conn.executescript((Path(ddl_path).parent / AGENT_DDL_NAME).read_text(encoding="utf-8"))
    agent_columns = {row[1] for row in conn.execute("PRAGMA table_info(assistant_agents)")}
    for column in ("member_modes_json", "member_duties_json"):
        if column not in agent_columns:
            conn.execute(f"ALTER TABLE assistant_agents ADD COLUMN {column} text NOT NULL DEFAULT '{{}}'")
    columns = {row[1] for row in conn.execute("PRAGMA table_info(assistant_continuations)")}
    additions = {
        "lease_owner": "text",
        "lease_until": "datetime",
        "attempt_count": "integer NOT NULL DEFAULT 0",
        "last_error": "text",
        "reply_id": "text",
        "parked_tool_calls_json": "text",
        "resume_results_json": "text",
    }
    for name, declaration in additions.items():
        if name not in columns:
            conn.execute(f"ALTER TABLE assistant_continuations ADD COLUMN {name} {declaration}")
    conn.commit()