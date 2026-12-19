"""运行中 agent 引擎注册表（B13 cancel/steer/detached turn 控制基础）。

run_chat 注册引擎与驱动任务（turn_id→engine/task），结束注销；cancel 路由按 requestId/
sessionId 定位轮次：正在生成的轮次取消驱动任务，停泊等确认的轮次走引擎 interrupt。
"""
import threading

_lock = threading.Lock()
_engines = {}
_session_turn = {}
_request_turn = {}
_tasks = {}
_live = {}
_live_session = {}


def register(turn_id, engine, session_id=None, request_id=""):
    with _lock:
        _engines[turn_id] = engine
        if session_id:
            _session_turn[session_id] = turn_id
        if request_id:
            _request_turn[request_id] = turn_id


def register_task(turn_id, task):
    with _lock:
        _tasks[turn_id] = task


def task_for(turn_id):
    with _lock:
        return _tasks.get(turn_id)


def find_turn(request_id="", session_id=""):
    with _lock:
        if request_id and request_id in _request_turn:
            return _request_turn[request_id]
        return _session_turn.get(session_id) if session_id else None


def register_live(turn_id, view, session_id=None):
    """登记进行中的轮次视图（投影器），供 /assistant/history 的 active 读取。"""
    with _lock:
        _live[turn_id] = view
        if session_id:
            _live_session[session_id] = turn_id


def unregister(turn_id):
    with _lock:
        _engines.pop(turn_id, None)
        _tasks.pop(turn_id, None)
        for sid, tid in list(_session_turn.items()):
            if tid == turn_id:
                _session_turn.pop(sid, None)
        for rid, tid in list(_request_turn.items()):
            if tid == turn_id:
                _request_turn.pop(rid, None)


def unregister_live(turn_id):
    with _lock:
        _live.pop(turn_id, None)
        for sid, tid in list(_live_session.items()):
            if tid == turn_id:
                _live_session.pop(sid, None)


def live_by_session(session_id):
    with _lock:
        turn_id = _live_session.get(session_id)
        return _live.get(turn_id) if turn_id else None


def get(turn_id):
    with _lock:
        return _engines.get(turn_id)


def get_by_session(session_id):
    with _lock:
        turn_id = _session_turn.get(session_id)
        return _engines.get(turn_id) if turn_id else None


_stop_intents = {}


def remember_stop(canvas_id, session_id, request_id):
    """记下停止意图：未见过的 requestId 存进进程内集合，供提交前复查。"""
    ids = _stop_intents.setdefault(canvas_id, set())
    ids.add((session_id, request_id))
    while len(ids) > 64:
        ids.pop()


def forget_stop(canvas_id, session_id, request_id):
    ids = _stop_intents.get(canvas_id)
    if ids is not None:
        ids.discard((session_id, request_id))
        if not ids:
            _stop_intents.pop(canvas_id, None)


def stop_intended(canvas_id, session_id, request_id):
    return (session_id, request_id) in _stop_intents.get(canvas_id, set())
