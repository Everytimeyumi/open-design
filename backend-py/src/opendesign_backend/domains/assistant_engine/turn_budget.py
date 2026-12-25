"""单轮/总预算。

每轮独立计数、轮结束即作废，下一轮从零开始；计数先落盘再发请求，崩溃或重启都不给这一轮
重新灌满额度。0 表示该层不限制（总预算默认关闭，只有显式配置才启用）。
计数文件损坏/身份不符 → durable_budget_corrupt，写不进去 → durable_budget_storage_unavailable：
两者都停止调用，绝不当成「没有计数」放行，也不删文件清零。
"""
import hashlib
import json
import math
import os
import tempfile
from pathlib import Path

DEFAULT_MAX_PER_TURN = 40
# 文本/视觉模型调用不计费也不计量；单轮请求上限默认关闭，工具步仍保留 40 的安全阀。
DEFAULT_MAX_REQUESTS_PER_TURN = 0
REQUESTS_ENV = "OPENDESIGN_AGENT_MAX_REQUESTS_PER_TURN"
TOOL_STEPS_ENV = "OPENDESIGN_AGENT_MAX_TOOL_STEPS_PER_TURN"
TOTAL_ENV = "OPENDESIGN_AGENT_TOTAL_REQUEST_BUDGET"
BUDGET_DIRNAME = "assistant-turn-budget"
TOTAL_FILENAME = "assistant-request-budget.json"
_STORAGE_MESSAGE = ("无法安全保存模型请求预算，已停止调用。请检查数据目录的可写权限和剩余空间；"
                    "若计数文件损坏，请恢复有效备份后重启，勿删除文件清零。")
_TOTAL_STORAGE_MESSAGE = ("无法安全保存模型请求总预算，已停止调用。请检查数据目录的可写权限和剩余空间；"
                          "若计数文件损坏，请恢复有效备份后重启，勿删除文件清零。")


class BudgetError(Exception):
    def __init__(self, reason, message):
        super().__init__(message)
        self.reason = reason
        self.message = message


def _limit(raw, default):
    """解析环境变量限额：空/缺省取默认值，非正数或非法值一律按 0（不限制）处理。"""
    text = (raw or "").strip()
    if not text:
        return default
    try:
        number = float(text)
    except ValueError:
        return 0
    if not math.isfinite(number) or number <= 0:
        return 0
    return int(number)


def turn_limits():
    return (_limit(os.environ.get(REQUESTS_ENV), DEFAULT_MAX_REQUESTS_PER_TURN),
            _limit(os.environ.get(TOOL_STEPS_ENV), DEFAULT_MAX_PER_TURN))


def _safe_count(value):
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _write_atomic(file: Path, payload, storage_reason="durable_budget_storage_unavailable",
                  message=_STORAGE_MESSAGE):
    directory = file.parent
    fd, tmp_name = tempfile.mkstemp(prefix=file.name + ".", suffix=".tmp", dir=str(directory))
    try:
        os.fchmod(fd, 0o600)
        os.write(fd, json.dumps(payload, ensure_ascii=False).encode("utf-8"))
        os.fsync(fd)
        os.close(fd)
        fd = None
        os.replace(tmp_name, file)
        dir_fd = os.open(str(directory), os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    except OSError as err:
        raise BudgetError(storage_reason, message) from err
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            os.unlink(tmp_name)
        except OSError:
            pass


class TurnBudget:
    """按 turnId 记账的单轮预算；文件名是 turnId 的 sha256，身份不符即视为损坏。"""

    def __init__(self, directory, session_id, turn_id, max_requests=0, max_tool_steps=0):
        if not directory or not turn_id:
            raise BudgetError("durable_budget_identity_missing", "单轮预算缺少会话或回合身份")
        self.max_requests = max_requests
        self.max_tool_steps = max_tool_steps
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.file = self.directory / (hashlib.sha256(turn_id.encode("utf-8")).hexdigest() + ".json")
        used = {"version": 1, "sessionId": session_id, "turnId": turn_id, "requests": 0, "toolSteps": 0}
        try:
            saved = json.loads(self.file.read_text(encoding="utf-8"))
        except FileNotFoundError:
            pass
        except (ValueError, OSError) as err:
            raise BudgetError("durable_budget_corrupt", "单轮预算计数文件损坏") from err
        else:
            if not isinstance(saved, dict) or saved.get("version") != 1 \
                    or saved.get("sessionId") != session_id or saved.get("turnId") != turn_id \
                    or not all(_safe_count(saved.get(key)) for key in ("requests", "toolSteps")):
                raise BudgetError("durable_budget_corrupt", "单轮预算计数文件损坏")
            used = saved
        self.used = used

    @property
    def requests(self):
        return self.used["requests"]

    @property
    def tool_steps(self):
        return self.used["toolSteps"]

    def _spend(self, key, limit, reason, message):
        failure = self.used.get("failure")
        if failure:
            raise BudgetError(failure.get("reason") or "budget_exhausted", failure.get("message") or "")
        if limit <= 0:
            return
        if self.used[key] >= limit:
            verdict = {"allowed": False, "reason": reason, "message": message}
            nxt = dict(self.used, failure=verdict)
            _write_atomic(self.file, nxt)
            self.used = nxt
            raise BudgetError(reason, message)
        nxt = dict(self.used)
        nxt[key] += 1
        _write_atomic(self.file, nxt)
        self.used = nxt

    def spend_request(self):
        self._spend("requests", self.max_requests, "turn_request_budget_exhausted",
                    f"这一轮的模型请求达到上限（{self.max_requests}），已停止继续调用；下一轮会重新计数")

    def spend_tool_step(self):
        self._spend("toolSteps", self.max_tool_steps, "turn_tool_step_budget_exhausted",
                    f"这一轮的工具步骤达到上限（{self.max_tool_steps}），已停止继续调用；下一轮会重新计数")


class DesignTeamBudget(TurnBudget):
    """切换阶段或重启不重置共享计数。"""

    def verify_run(self, run):
        """首轮调用前落盘。后续即使计数文件缺失也不能把已用额度当作零。"""
        usage = run.get("usage", ())
        if self.used["turnId"] != "design:" + run["id"]:
            raise ValueError("预算与团队任务不匹配")
        if not self.file.exists():
            if usage or run.get("attempt"):
                raise ValueError("团队预算文件缺失，无法核对已用额度")
            _write_atomic(self.file, self.used)
        attempt = run.get("attempt")
        for key in ("requests", "toolSteps"):
            if any(not _safe_count(item.get(key)) for item in usage):
                raise ValueError("阶段用量记录损坏，请先核对")
            settled = sum(item[key] for item in usage)
            if self.used[key] < settled:
                raise ValueError("团队预算低于已记录用量，请先核对")
            if attempt is None:
                if self.used[key] != settled:
                    raise ValueError("团队预算存在未归属的消耗，请先核对")
            elif not _safe_count(attempt.get(key)) or attempt[key] != settled:
                raise ValueError("中断回合的起始用量与已结算阶段不符，请先核对")

    def spend_request(self):
        self._spend("requests", self.max_requests, "design_team_budget_exhausted",
                    "团队模型请求达到运行上限，已保留阶段草稿。")

    def spend_tool_step(self):
        self._spend("toolSteps", self.max_tool_steps, "design_team_budget_exhausted",
                    "团队工具步骤达到运行上限，已保留阶段草稿。")


class LifetimeBudget:
    """显式配置的总量上限；limit 为 0 时整层关闭，不读也不写计数文件。"""

    def __init__(self, file, limit=0):
        self.file = Path(file)
        self.limit = limit
        self.used = 0
        self.failure = None
        if limit <= 0:
            return
        unavailable = ("request_budget_storage_unavailable", _TOTAL_STORAGE_MESSAGE)
        try:
            saved = json.loads(self.file.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except (ValueError, OSError):
            self.failure = unavailable
            return
        if not isinstance(saved, dict) or not _safe_count(saved.get("used")):
            self.failure = unavailable
            return
        self.used = saved["used"]

    def reserve(self):
        if self.limit <= 0:
            return
        if self.failure is not None:
            raise BudgetError(*self.failure)
        if self.used >= self.limit:
            raise BudgetError("request_budget_exhausted",
                              f"模型请求总预算已耗尽（{self.limit}）；这是显式配置的总量上限")
        nxt = {"limit": self.limit, "used": self.used + 1}
        _write_atomic(self.file, nxt, "request_budget_storage_unavailable", _TOTAL_STORAGE_MESSAGE)
        self.used = nxt["used"]


def open_budgets(data_dir, session_id, turn_id):
    """一次回合的两条预算线：单轮（请求不计量、工具步 40）与总量（默认关闭）。"""
    max_requests, max_tool_steps = turn_limits()
    root = Path(data_dir)
    turn = TurnBudget(root / BUDGET_DIRNAME, session_id, turn_id, max_requests, max_tool_steps)
    total = LifetimeBudget(root / TOTAL_FILENAME, _limit(os.environ.get(TOTAL_ENV), 0))
    return turn, total

def open_design_budget(data_dir, session_id, run_id, team, limits=()):
    """模板限额只向下调整，零值全局配置表示不额外限流；同一运行跨阶段继续计数。"""
    maxima = (32, 40) if team else (12, 20)
    requested = limits or maxima
    if len(requested) != 2 or not all(type(n) is int and n > 0 for n in requested):
        raise ValueError("设计任务预算必须是正整数")
    ceilings = [min(limit, custom, global_limit or limit)
                for limit, custom, global_limit in zip(maxima, requested, turn_limits())]
    budget_class = DesignTeamBudget if team else TurnBudget
    return budget_class(Path(data_dir) / BUDGET_DIRNAME, session_id, "design:" + run_id, *ceilings)
