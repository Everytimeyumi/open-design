"""数据库通用基建：事务上下文、ID 生成、DB 时钟。

原定义在 domains/uploads.py（上传域），被 30+ 业务模块反向依赖，属分层错位；
2026-12-03 架构清理 S1-b 归一于此。runtime 层只依赖标准库（见 ARCHITECTURE §3）。
"""
import secrets
from contextlib import contextmanager
from datetime import datetime


def _new_id():
    return secrets.token_hex(16)


def _db_now():
    dt = datetime.now().astimezone()
    off = dt.strftime("%z")
    return f"{dt:%Y-%m-%d %H:%M:%S.%f}{off[:3]}:{off[3:]}"


@contextmanager
def _tx(conn):
    if conn.in_transaction:
        savepoint = "opendesign_sp_" + secrets.token_hex(8)
        conn.execute(f"SAVEPOINT {savepoint}")
        try:
            yield
        except BaseException:
            conn.execute(f"ROLLBACK TO {savepoint}")
            conn.execute(f"RELEASE {savepoint}")
            raise
        else:
            conn.execute(f"RELEASE {savepoint}")
        return
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
