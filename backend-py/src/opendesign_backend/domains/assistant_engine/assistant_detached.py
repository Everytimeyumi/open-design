"""detached turn 后台运行。

start_detached_turn：run_chat 作为后台 asyncio 任务运行，NDJSON 行缓冲 + 落盘
（assistant_detached_lines）；客户端断开不中断 turn。read_turn_stream(after)：本进程 live
重放缓冲行+续读；跨进程重启后从行日志表重放，孤儿轮由 history
pausedTurnReason 结算。
"""
import asyncio

from .assistant_chat import run_chat
from . import assistant_agent_state

_lock = asyncio.Lock()
_turns = {}


class DetachedTurn:
    def __init__(self, conn, data_dir, user_id, canvas_id, turn_id, message, session_id, chat_kwargs):
        self.lines = []
        self.done = False
        self.turn_id = turn_id
        self._conn = conn
        assistant_agent_state.ensure_tables(conn)
        self.task = asyncio.create_task(
            self._run(conn, data_dir, user_id, canvas_id, turn_id, message, session_id, chat_kwargs))

    async def _run(self, conn, data_dir, user_id, canvas_id, turn_id, message, session_id, chat_kwargs):
        try:
            async for line in run_chat(conn, data_dir, user_id, canvas_id, turn_id, message, session_id,
                                       **chat_kwargs):
                conn.execute("INSERT OR REPLACE INTO assistant_detached_lines (turn_id, seq, line, created_at) "
                             "VALUES (?,?,?,datetime('now'))", (turn_id, len(self.lines), line))
                conn.commit()
                self.lines.append(line)
        finally:
            self.done = True

    async def stream(self, after=0):
        idx = after
        while True:
            while idx < len(self.lines):
                yield self.lines[idx]
                idx += 1
            if self.done:
                break
            await asyncio.sleep(0.02)


async def start_detached_turn(conn, data_dir, user_id, canvas_id, turn_id, message, session_id=None,
                              **chat_kwargs):
    turn = DetachedTurn(conn, data_dir, user_id, canvas_id, turn_id, message, session_id, chat_kwargs)
    async with _lock:
        _turns[turn_id] = turn
    return turn


async def get_detached_turn(turn_id):
    async with _lock:
        return _turns.get(turn_id)


async def read_turn_stream(turn_id, after=0, conn=None):
    turn = await get_detached_turn(turn_id)
    if turn is not None:
        async for line in turn.stream(after):
            yield line
        return
    if conn is None:
        return
    # 跨进程重启：改从行日志表重放已落盘的缓冲行，此时无 live 任务可续读。
    assistant_agent_state.ensure_tables(conn)
    rows = conn.execute("SELECT line FROM assistant_detached_lines WHERE turn_id = ? AND seq >= ? "
                        "ORDER BY seq ASC", (turn_id, after)).fetchall()
    for row in rows:
        yield row[0]