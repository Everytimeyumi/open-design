"""设计项目的显式确认记录，与模型上下文和阶段草稿隔离。"""
from ...runtime.dbutil import _db_now
from ..assistant.settings import long_term_memory_enabled
from ..canvas.projects import _canvas_row
from ..projects import NotFound


def project_key(conn, user_id, canvas_id):
    """从当前用户的画布记录确定项目。没有归属项目时只在该画布内共享。"""
    try:
        row = _canvas_row(conn, user_id, canvas_id)
    except NotFound:
        return None
    project = row.get("project_id")
    return "project:" + project if project else "canvas:" + canvas_id


def current(conn, user_id, canvas_id):
    """只在开关开启时提供最新确认版本。"""
    if not long_term_memory_enabled(conn):
        return None
    key = project_key(conn, user_id, canvas_id)
    if not key:
        return None
    row = conn.execute(
        "SELECT revision, choice, run_id, direction_version, source_canvas FROM assistant_design_rules "
        "WHERE user_id=? AND project_key=? ORDER BY revision DESC LIMIT 1", (user_id, key)).fetchone()
    return dict(zip(("revision", "choice", "sourceRun", "directionVersion", "sourceCanvas"), row)) if row else None


def remember_direction(conn, scope, run):
    """仅由用户方向决定处理器在同一事务中调用；失败时方向决定也不写入。"""
    user_id, canvas_id = scope[:2]
    key = project_key(conn, user_id, canvas_id)
    if not key or not long_term_memory_enabled(conn):
        raise ValueError("项目记忆不可用，请取消保存到项目后重试")
    old = current(conn, user_id, canvas_id)
    version = old["revision"] + 1 if old else 1
    decision = run["decision"]
    conn.execute("INSERT INTO assistant_design_rules VALUES (?,?,?,?,?,?,?,?)",
                 (user_id, key, version, canvas_id, run["id"], decision["version"],
                  decision["choice"], _db_now()))


def context_scope(conn, user_id, canvas_id, agent):
    """绑定本轮项目和已注入规范版本。标签置于状态信封外层，压缩不能改写。"""
    rule = current(conn, user_id, canvas_id) if agent.use_project_memory else None
    return {"project": project_key(conn, user_id, canvas_id), "rule": rule["revision"] if rule else None,
            "profile": list(agent.design_version)}


def usable_context(conn, session_id, agent_id, blob):
    """切换项目、更正已注入的方向或撤回记忆许可后，不复用旧短期上下文。保留对话历史。"""
    from . import agent_registry
    if not blob or not (agent_id or "").startswith("od_"):
        return blob
    row = conn.execute("SELECT user_id,canvas_id FROM assistant_sessions WHERE session_id=?", (session_id,)).fetchone()
    if not row:
        return None
    try:
        agent = agent_registry.require_agent(conn, row[0], agent_id)
    except agent_registry.AgentError:
        return None
    if not agent.design_version:
        return blob
    expected = context_scope(conn, row[0], row[1], agent)
    return blob if blob.get("designContext") == expected else None


def dump_context(engine, agent, snapshot):
    blob = engine.dump_state()
    if agent.design_version:
        blob = {**blob, "designContext": snapshot["designContext"]}
    return blob
