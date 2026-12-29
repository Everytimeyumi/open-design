"""阶段按会话、用户和画布隔离；并行结果按模板顺序汇总。"""
import sqlite3
from pathlib import Path

import pytest

from opendesign_backend.domains.assistant_engine import design_runs as runs, design_profiles


def sample(key):
    if key == "review":
        return '{"summary":"结构走查完成","unverified":["实物"],"issues":[]}'
    return "交付" + key


def open_db(path):
    db = sqlite3.connect(path)
    db.executescript((Path(runs.__file__).parents[2] / "runtime/schema_v30.sql").read_text())
    db.execute("CREATE TABLE IF NOT EXISTS canvas_projects(id TEXT, user_id TEXT, project_id TEXT)")
    return db


@pytest.mark.parametrize("team", [k for k, v in design_profiles.catalog().items() if v["kind"] == "team"])
def test_restart(tmp_path, team):
    path = tmp_path / "runs.db"
    db = open_db(path)
    scope = ("user", "canvas", "session", team)
    run = runs.start(db, scope, "turn1")
    for item in runs.summary(run)["stages"]:
        source = run["stages"][item["key"]]
        assert item["ownerId"] == source["owner"]
        assert item["depends"] == source["depends"]
        assert "prompt" not in item
    first = run["ready"][0]
    with pytest.raises(ValueError):
        runs.record(db, scope, run, first, "unknown", "错误席位")
    role = run["stages"][first]["owner"]
    with pytest.raises(ValueError):
        runs.record(db, scope, run, first, role, " ")
    saved = runs.record(db, scope, run, first, role, "一" * 4001)
    db.close()
    db = open_db(path)
    assert runs.latest(db, scope) == saved
    assert not runs.latest(db, ("other", *scope[1:]))
    assert not runs.latest(db, ("user", "other", *scope[2:]))
    with pytest.raises(ValueError):
        runs.record(db, scope, run, first, role, "重复")
    assert runs.content(db, scope, saved, first) == "一" * 4001
    design_profiles.save_override(db, "user", role, 0, {"enabled": False})
    with pytest.raises(ValueError):
        runs.check(db, scope, saved)
    db.close()


def test_brand_redo(tmp_path):
    db = open_db(tmp_path / "brand.db")
    scope = ("u", "c", "s", "od_team_brand")
    run = runs.start(db, scope, "turn1")
    while run["ready"]:
        step = run["ready"][-1]
        run = runs.record(db, scope, run, step, run["stages"][step]["owner"], sample(step))
    assert run["state"] == "waiting_user"
    run = runs.decide(db, scope, run, "林间晨光")
    while run["ready"]:
        step = run["ready"][-1]
        run = runs.record(db, scope, run, step, run["stages"][step]["owner"], sample(step))
    assert run["state"] == "done"
    again = runs.redo(db, scope, run, "copy")
    assert again["ready"] == ["copy"]
    assert "identity" in again["current"]
    assert "review" not in again["current"]
    assert runs.content(db, scope, again, "identity") == "交付identity"
    db.close()


@pytest.mark.parametrize("team", [k for k, v in design_profiles.catalog().items() if v["kind"] == "team"])
@pytest.mark.parametrize("scenario", ["delivery", "reject", "redo"])
def test_all_team_paths(tmp_path, team, scenario):
    db = open_db(tmp_path / "run.db")
    scope = ("user", "canvas", "session", team)
    run = runs.start(db, scope, "turn")
    for _ in range(16):
        if run["state"] == "waiting_user":
            if scenario == "reject":
                with pytest.raises(ValueError):
                    runs.decide(db, scope, run, "")
                assert runs.latest(db, scope)["state"] == "waiting_user"
                assert "decision" not in run
                break
            run = runs.decide(db, scope, run, "方向一")
        if run["state"] == "done":
            assert run["current"]["review"] == 1
            if scenario == "redo":
                key = "copy" if "copy" in run["stages"] else run["stages"]["review"]["depends"][-1]
                run = runs.redo(db, scope, run, key)
                assert "review" not in run["current"] and "delivery" not in run["current"]
                assert run["current"]["direction"] == 1 and run["decision"]["choice"] == "方向一"
            break
        key = run["ready"][0]
        run = runs.record(db, scope, run, key, run["stages"][key]["owner"], sample(key))
    else:
        pytest.fail("阶段未能收敛")
    db.close()


def test_private_team_single_member_and_separate_owner(tmp_path):
    db = open_db(tmp_path / "custom.db")
    payload = {"name": "空间", "lead": "od_general", "members": ["od_space"]}
    key = design_profiles.create(db, "u", payload)
    assert key not in design_profiles.resolve(db, "v")
    scope = ("u", "canvas", "session", key)
    run = runs.start(db, scope, "turn")
    assert run["stages"]["review"]["owner"] == "od_general"
    assert run["stages"]["review"]["depends"] == ["od_space"]
    db.close()


def test_design_budget_shared_across_turns_and_restarts(tmp_path, monkeypatch):
    from opendesign_backend.domains.assistant_engine import turn_budget
    monkeypatch.setenv(turn_budget.REQUESTS_ENV, "0")
    monkeypatch.setenv(turn_budget.TOOL_STEPS_ENV, "3")
    open_budget = turn_budget.open_design_budget
    solo = open_budget(tmp_path, "s", "one", False)
    assert (solo.max_requests, solo.max_tool_steps) == (12, 3)
    first = open_budget(tmp_path, "s", "team", True)
    assert (first.max_requests, first.max_tool_steps) == (32, 3)
    first.spend_request()
    first.spend_tool_step()
    second = open_budget(tmp_path, "s", "team", True, limits=(2, 2))
    assert (second.requests, second.tool_steps) == (1, 1)
    second.spend_request()
    with pytest.raises(turn_budget.BudgetError) as raised:
        second.spend_request()
    assert raised.value.reason == "design_team_budget_exhausted"
    with pytest.raises(turn_budget.BudgetError):
        open_budget(tmp_path, "s", "team", True).spend_request()
    assert open_budget(tmp_path, "s", "one", False).requests == 0


def test_stage_skills_and_revision_limit(tmp_path):
    import json
    from opendesign_backend.domains.ops.factory import build_ops_registry
    from opendesign_backend.domains.assistant_engine.assistant_tools import AssistantScope
    from opendesign_backend.domains.assistant_engine.design_scope import DesignScope
    db = open_db(tmp_path / "limits.db")
    scope = ("u", "c", "s", "od_team_brand")
    turn = runs.StageTurn(db, scope, "task", None)
    cards = turn.run["snapshot"]
    member = turn.prepare(design_profiles.runtime_agent(cards, scope[3]))
    assert member.agent_id == "od_strategy" and member.tool_mode == "read"
    assert member.skill_ids == tuple(cards[scope[3]]["slots"][1]["skills"])
    pin = (member.skill_ids[0], "v1", "hash")
    base = AssistantScope("c", skill_pins=[pin], skill_installed=lambda _: True)
    guard = DesignScope(base, member, [], lambda: {})
    op = build_ops_registry().ops["skill.get"]
    params = dict(zip(("skillId", "versionId", "contentHash"), pin))
    assert guard.allows(op, json.dumps(params)) is None
    for other in ({"versionId": "v2"}, {"skillId": "other"}, {"contentHash": ""}):
        assert guard.allows(op, json.dumps({**params, **other})) is not None
    run = turn.run
    for i in range(3):
        if i:
            run = runs.redo(db, scope, run, "brief")
        run = runs.record(db, scope, run, "brief", member.agent_id, "版本" + str(i))
    with pytest.raises(ValueError, match="修订上限"):
        runs.redo(db, scope, run, "brief")
    assert runs.latest(db, scope) == run
    db.close()


def test_copied_team_retains_graph_until_roster_changes(tmp_path):
    db = open_db(tmp_path / "copy.db")
    team = design_profiles.create(db, "u", {"name": "我的界面", "copyFrom": "od_team_interface", "revision": 0})
    cards = design_profiles.resolve(db, "u")
    assert runs._graph(cards[team]) == runs._graph(cards["od_team_interface"])
    design_profiles.save_override(db, "u", team, 0, {"members": ["od_space", "od_ui"]})
    private = design_profiles.resolve(db, "u")[team]
    assert "page" not in runs._graph(private)
    assert "od_space" in runs._graph(private)
    design_profiles.save_override(db, "u", team, 1, {}, reset=True)
    assert runs._graph(design_profiles.resolve(db, "u")[team]) == runs._graph(cards[team])
    db.close()


@pytest.mark.parametrize("case", ["bad-version", "bad-owner", "missing", "blocker", "suggestion"])
def test_review_routes_only_bound_artifacts(tmp_path, case):
    import json
    db = open_db(tmp_path / "review.db")
    scope = ("u", "c", "s", "od_team_brand")
    run = runs.start(db, scope, "r")
    while "review" not in run["ready"]:
        if run["state"] == "waiting_user":
            run = runs.decide(db, scope, run, "A")
        key = run["ready"][0]
        run = runs.record(db, scope, run, key, run["stages"][key]["owner"], sample(key))
    issue = dict(issueId="i1", artifactId="copy", version=1, location="杯身",
                 requirement="禁用承诺", evidence="含绝对化用语", owner="od_copy", fix="去除承诺",
                 recheck="逐字核对", severity="suggestion" if case == "suggestion" else "blocker")
    if case == "bad-version":
        issue["version"] = 2
    elif case == "bad-owner":
        issue["owner"] = "director"
    elif case == "missing":
        issue.pop("fix")
    report = json.dumps(dict(summary="文案问题", issues=[issue], unverified=["实物"]))
    run = runs.record(db, scope, run, "review", "od_review", report)
    accept = {"kind": "acceptSuggestion", "value": "i1", "reason": "客户确认保留",
              "revision": run["revision"], "runId": run["id"]}
    if case == "suggestion":
        assert run["ready"] == ["delivery"]
        accepted = runs.StageTurn(db, scope, "accept", accept)
        assert accepted.paused and accepted.run["ready"] == ["delivery"]
        assert accepted.run["current"] == run["current"]
        assert runs.summary(accepted.run)["review"]["issues"][0]["acceptedReason"] == "客户确认保留"
        with pytest.raises(ValueError):
            runs.StageTurn(db, scope, "duplicate", accept)
        again = runs.redo(db, scope, accepted.run, "copy")
        assert not again["feedback"]
        while "review" not in again["ready"]:
            key = again["ready"][0]
            again = runs.record(db, scope, again, key, again["stages"][key]["owner"], sample(key))
        issue.update(version=2)
        updated = runs.record(db, scope, again, "review", "od_review",
                              json.dumps(dict(summary="新版本", issues=[issue], unverified=[])))
        assert "acceptedReason" not in updated["review"]["issues"][0]
    else:
        with pytest.raises(ValueError):
            runs.StageTurn(db, scope, "next", None)
        if case == "blocker":
            assert run["state"] == "needs_revision"
            with pytest.raises(ValueError):
                runs.StageTurn(db, scope, "invalid-accept", accept)
            with pytest.raises(ValueError):
                runs.redo(db, scope, run, "review")
            run = runs.redo(db, scope, run, "copy")
            assert run["ready"] == ["copy"] and run["current"]["identity"] == 1
            assert run["feedback"] == [issue]
            while "review" not in run["ready"]:
                key = run["ready"][0]
                run = runs.record(db, scope, run, key, run["stages"][key]["owner"], sample(key))
            issue.update(version=2, issueId="other")
            report = json.dumps(dict(summary="仍有问题", issues=[issue], unverified=[]))
            run = runs.record(db, scope, run, "review", "od_review", report)
            assert run["review"]["repeated"] and run["state"] == "needs_revision"
            with pytest.raises(ValueError, match="连续两次"):
                runs.redo(db, scope, run, "copy")
        else:
            assert run["state"] == "blocked" and run["review"]["error"]
            run = runs.redo(db, scope, run, "review")
            run = runs.record(db, scope, run, "review", "od_review", "无法评审")
            with pytest.raises(ValueError, match="格式修复"):
                runs.redo(db, scope, run, "review")
            assert runs.content(db, scope, run, "review") == "无法评审"
    db.close()


@pytest.mark.parametrize("team,key,affected,retained", [
    ("graphic", "copy", "variants", "od_visual"),
    ("commerce", "scene", "page", "copy"),
    ("ip", "illustrations", "review", "character"),
    ("product", "identity", "views", "od_visual"),
    ("film", "scene", "shots", "character"),
])
def test_specialized_workflow_rework(tmp_path, team, key, affected, retained):
    db = open_db(tmp_path / "workflow.db")
    scope = ("u", "c", "s", "od_team_" + team)
    run = runs.start(db, scope, "turn")
    gates = []
    while run["state"] != "done":
        if run["state"] == "waiting_user":
            gates.append(run["gate"])
            run = runs.decide(db, scope, run, "确认样稿")
        step = run["ready"][0]
        run = runs.record(db, scope, run, step, run["stages"][step]["owner"], sample(step))
    assert gates == (["direction", "page"] if team in ("graphic", "commerce") else ["direction"])
    before = set(run["current"])
    preview = runs.summary(run)["reworkImpact"][key]
    assert runs.latest(db, scope) == run
    run = runs.redo(db, scope, run, key)
    assert set(preview) == before - run["current"].keys()
    assert affected not in run["current"] and "delivery" not in run["current"]
    assert run["current"][retained] == 1 and "pageDecision" not in run
    db.close()


@pytest.mark.parametrize("success", [False, True])
def test_invalid_draft_survives_restart_and_one_repair(tmp_path, success):
    import json
    path = tmp_path / "draft.db"
    db = open_db(path)
    scope = ("u", "canvas", "session", "od_team_brand")
    run = runs.start(db, scope, "r")
    run = runs.record(db, scope, run, "brief", "od_strategy", '{"summary":"缺少目标","unverified":[]}', authority=([], []))
    assert run["state"] == "blocked" and not run["ready"]
    assert "goal" in run["invalidDraft"]["error"] and run["invalidDraft"]["retry"]
    assert runs.content(db, scope, run, "brief").startswith('{"summary"')
    db.close()
    db = open_db(path)
    assert runs.latest(db, scope) == run
    with pytest.raises(ValueError):
        runs.StageTurn(db, scope, "action", None)
    with pytest.raises(ValueError):
        runs.decide(db, scope, run, "A")
    turn = runs.StageTurn(db, scope, "retry", {"kind": "redo", "runId": "r", "revision": run["revision"], "value": "brief"})
    agent = turn.prepare(design_profiles.runtime_agent(run["snapshot"], scope[3]))
    assert "缺少目标" in agent.persona and "goal" in agent.persona
    body = dict(summary="目标与范围", unverified=[], goal="邀请", audience="管理员", source="简报", required=[], variable=[])
    result = runs.record(db, scope, turn.run, "brief", "od_strategy", json.dumps(body) if success else "无法修复",
                         authority=([], []))
    if success:
        assert result["state"] == "ready" and "invalidDraft" not in result
        assert runs.content(db, scope, result, "brief") == "目标与范围"
        assert runs.content(db, scope, result, "brief", full=True)["goal"] == "邀请"
    else:
        assert result["state"] == "blocked" and not result["invalidDraft"]["retry"]
        with pytest.raises(ValueError):
            runs.redo(db, scope, result, "brief")
    db.close()


def test_stage_budget_reconciles_after_process_exit(tmp_path):
    from opendesign_backend.domains.assistant_engine.turn_budget import open_design_budget

    scope = ("u", "c", "s", "od_team_brand")
    path = tmp_path / "interrupted.db"
    db = open_db(path)
    turn = runs.StageTurn(db, scope, "first", None)
    budget = open_design_budget(tmp_path, "s", "first", True)
    turn.begin(budget)
    budget.spend_request()
    budget.spend_tool_step()
    db.close()
    db = open_db(path)
    pending = runs.summary(runs.latest(db, scope))["pendingAttempt"]
    assert pending == {"stage": "brief", "turnId": "first", "active": False}
    with pytest.raises(ValueError, match="尚未结算"):
        runs.StageTurn(db, scope, "second", None)
    action = {"kind": "reconcile", "runId": "first", "revision": turn.run["revision"], "value": ""}
    settled = runs.StageTurn(db, scope, "receipt", action, data_dir=tmp_path)
    assert settled.reconciled and settled.paused and not runs.summary(settled.run)["pendingAttempt"]
    assert settled.run["decisions"][-1]["sourceTurnId"] == "first"
    with pytest.raises(ValueError, match="过期"):
        runs.StageTurn(db, scope, "replay", action, data_dir=tmp_path)
    retry = runs.StageTurn(db, scope, "second", None)
    retry.begin(open_design_budget(tmp_path, "s", "first", True))
    recovered = runs.summary(runs.latest(db, scope))["usage"]
    assert len(recovered) == 1
    assert recovered[0]["turnId"] == "first" and recovered[0]["status"] == "interrupted"
    assert recovered[0]["requests"] == recovered[0]["toolSteps"] == 1
    assert recovered[0]["durationMs"] is None
    assert retry.key == "brief" and not retry.run["current"]
    retry.budget.spend_request()
    retry.settle("timeout")
    retry.settle("failed")
    run = runs.latest(db, scope)
    assert len(run["usage"]) == 2 and run["usage"][1]["status"] == "timeout"
    assert sum(u["requests"] for u in run["usage"]) == 2
    assert "attempt" not in run and run["ready"] == ["brief"]
    db.close()


def test_cancel_interrupted_run_reconciles_without_retry(tmp_path):
    from opendesign_backend.domains.assistant_engine import engine_registry, turn_budget

    path = tmp_path / "cancel.db"
    db = open_db(path)
    scope = ("u", "c", "s", "od_team_brand")
    turn = runs.StageTurn(db, scope, "crashed", None)
    budget = turn_budget.open_design_budget(tmp_path, "s", "crashed", True)
    turn.begin(budget)
    budget.spend_request()
    budget.spend_tool_step()
    action = {"runId": "crashed", "revision": turn.run["revision"], "kind": "cancel", "value": ""}
    engine_registry.register("crashed", object())
    try:
        assert runs.summary(turn.run)["pendingAttempt"]["active"]
        for kind in ("cancel", "restart", "redo", "reconcile"):
            with pytest.raises(ValueError, match="执行中"):
                runs.StageTurn(db, scope, "other", {**action, "kind": kind}, data_dir=tmp_path)
        assert runs.latest(db, scope) == turn.run
    finally:
        engine_registry.unregister("crashed")
    db.close()
    db = open_db(path)
    stopped = runs.StageTurn(db, scope, "stop", action, data_dir=tmp_path)
    assert stopped.paused and stopped.run["state"] == "cancelled"
    assert "attempt" not in stopped.run and not stopped.run["current"]
    usage, = stopped.run["usage"]
    assert usage["status"] == "interrupted" and usage["requests"] == usage["toolSteps"] == 1
    assert usage["turnId"] == "crashed" and usage["durationMs"] is None
    assert runs.latest(db, scope) == stopped.run
    db.close()


def test_process_exit_and_lost_budget_cannot_restart_spending(tmp_path):
    import os
    import subprocess
    import sys
    from opendesign_backend.domains.assistant_engine.turn_budget import open_design_budget

    path = tmp_path / "exit.db"
    open_db(path).close()
    child = """
import os, sqlite3, sys
from opendesign_backend.domains.assistant_engine import design_runs, turn_budget
db = sqlite3.connect(sys.argv[1])
stage = design_runs.StageTurn(db, ("u", "c", "s", "od_team_brand"), "first", None)
budget = turn_budget.open_design_budget(sys.argv[2], "s", "first", True)
stage.begin(budget)
budget.spend_request()
budget.spend_tool_step()
os._exit(37)
"""
    result = subprocess.run([sys.executable, "-c", child, str(path), str(tmp_path)], timeout=30,
                            env={**os.environ, "PYTHONPATH": str(Path(runs.__file__).parents[3])})
    assert result.returncode == 37
    db = open_db(path)
    scope = ("u", "c", "s", "od_team_brand")
    run = runs.latest(db, scope)
    action = {"kind": "reconcile", "runId": "first", "revision": run["revision"], "value": ""}
    ledger = open_design_budget(tmp_path, "s", "first", True).file
    displaced = ledger.rename(tmp_path / "displaced")
    with pytest.raises(ValueError, match="预算"):
        runs.StageTurn(db, scope, "receipt", action, data_dir=tmp_path)
    assert runs.latest(db, scope) == run
    displaced.rename(ledger)
    settled = runs.StageTurn(db, scope, "receipt", action, data_dir=tmp_path)
    usage, = settled.run["usage"]
    assert usage["requests"] == usage["toolSteps"] == 1 and usage["status"] == "interrupted"
    retry = runs.StageTurn(db, scope, "again", None)
    ledger.rename(displaced)
    with pytest.raises(ValueError, match="预算"):
        retry.begin(open_design_budget(tmp_path, "s", "first", True))
    assert runs.latest(db, scope) == settled.run
    db.close()


@pytest.mark.parametrize("team,target", [("od_team_brand", "copy"), ("od_team_interface", "variants")])
def test_direction_scope_preserves_gates_and_reopens(tmp_path, team, target):
    db = open_db(tmp_path / "scope.db")
    scope = ("user", "canvas", "session", team)
    run = runs.start(db, scope, "turn")
    original = run["stages"]
    while run["ready"]:
        key = run["ready"][0]
        run = runs.record(db, scope, run, key, original[key]["owner"], sample(key))
    assert target in runs.summary(run)["outputOptions"]
    for invalid in ([], ["delivery"], ["direction"], [target, target], target):
        with pytest.raises(ValueError):
            runs.decide(db, scope, run, "A", outputs=invalid)
    predicted = runs.summary(run)["outputPlans"][target]
    assert runs.latest(db, scope) == run
    run = runs.decide(db, scope, run, "A", outputs=[target])
    assert predicted == list(run["stages"])
    assert runs.latest(db, scope) == run
    if target == "copy":
        assert set(run["stages"]) - run["current"].keys() == {"copy", "delivery", "review"}
    while run["ready"]:
        key = run["ready"][0]
        run = runs.record(db, scope, run, key, original[key]["owner"], sample(key))
    if target == "variants":
        assert run["gate"] == "page"
        with pytest.raises(ValueError):
            runs.decide(db, scope, run, "B", outputs=["variants"])
    else:
        assert run["state"] == "done" and "review" in run["current"]
    assert runs.redo(db, scope, run, "direction")["stages"] == original


@pytest.mark.parametrize("field", ["requests", "toolSteps"])
def test_budget_rejects_unattributed_charge_and_wrong_attempt_start(tmp_path, field):
    from opendesign_backend.domains.assistant_engine.turn_budget import open_design_budget

    db = open_db(tmp_path / "accounting.db")
    scope = ("u", "c", "s", "od_team_brand")
    first = runs.StageTurn(db, scope, "first", None)
    budget = open_design_budget(tmp_path, "s", "first", True)
    first.begin(budget)
    budget.spend_request()
    budget.spend_tool_step()
    first.settle("timeout")
    before = runs.latest(db, scope)
    # 账本有额外支出，SQLite 却没有待结算回合。不得把这笔消耗归入下一次重试。
    (budget.spend_request if field == "requests" else budget.spend_tool_step)()
    retry = runs.StageTurn(db, scope, "second", None)
    with pytest.raises(ValueError, match="未归属"):
        retry.begin(open_design_budget(tmp_path, "s", "first", True))
    assert runs.latest(db, scope) == before
    attempt = {"requests": 1, "toolSteps": 1}
    budget.verify_run({**before, "attempt": attempt})
    with pytest.raises(ValueError, match="起始用量"):
        budget.verify_run({**before, "attempt": {**attempt, field: 0}})
    db.close()


def test_budget_json_null_is_not_a_new_ledger(tmp_path):
    from opendesign_backend.domains.assistant_engine.turn_budget import BudgetError, open_design_budget

    ledger = open_design_budget(tmp_path, "s", "first", True).file
    ledger.write_text("null")
    with pytest.raises(BudgetError, match="损坏"):
        open_design_budget(tmp_path, "s", "first", True)
    assert ledger.read_text() == "null"


def test_reselecting_scope_keeps_spent_stages_in_history_only(tmp_path):
    db = open_db(tmp_path / "history.db")
    scope = ("user", "canvas", "session", "od_team_brand")
    run = runs.start(db, scope, "first")

    def advance(run, key):
        return runs.record(db, scope, run, key, run["stages"][key]["owner"], sample(key),
                           usage={"turnId": str(run["revision"]), "requests": 1, "toolSteps": 0})

    while run["ready"]:
        run = advance(run, run["ready"][0])
    run = runs.decide(db, scope, run, "A", outputs=["identity"])
    run = advance(run, "identity")
    run = runs.redo(db, scope, run, "direction")
    run = advance(run, "direction")
    run = runs.decide(db, scope, run, "B", outputs=["copy"])
    view = runs.summary(runs.latest(db, scope))
    stages = {item["key"]: item for item in view["stages"]}
    assert {item["stage"] for item in view["usage"]} <= stages.keys()
    assert stages["identity"]["historyOnly"] and not stages["identity"]["ready"]
    assert stages["identity"]["version"] is None
    assert stages["copy"]["ready"] and not stages["copy"]["historyOnly"]
    assert "applications" not in stages and "identity" not in run["stages"]
    with pytest.raises(ValueError, match="无有效成果"):
        runs.redo(db, scope, run, "identity")
    db.close()


@pytest.mark.parametrize("access, expected", [("brief", ()), ("canvas", ("canvas.get",))])
def test_private_team_stage_access(tmp_path, access, expected):
    db = open_db(tmp_path / "scope.db")
    key = design_profiles.create(db, "u", {"name": "副本", "copyFrom": "od_team_brand", "revision": 0})
    design_profiles.save_override(db, "u", key, 0, {"memberAccess": {"od_strategy": access}})
    db.commit()
    turn = runs.StageTurn(db, ("u", "c", "s", key), "task", None)
    member = turn.prepare(design_profiles.runtime_agent(turn.run["snapshot"], key))
    assert member.agent_id == "od_strategy"
    assert member.tool_ids == expected
    assert not member.skill_ids and not member.design_vision and not member.use_project_memory
    db.close()


def test_preset_stage_duties_and_access_isolation(tmp_path):
    db = open_db(tmp_path / "team.db")
    key = "od_team_brand"
    cards = design_profiles.resolve(db, "u")
    for team in cards.values():
        if team["kind"] == "team":
            assert set(team["memberAccess"]) == {s["id"] for s in team["slots"][1:]}
            assert all(s["output"] for s in team["slots"])
    design_profiles.save_override(db, "u", key, 0, {
        "memberAccess": {"od_strategy": "brief"}, "memberDuties": {"od_strategy": "核查受众范围", "od_creative": "统一色调"},
        "leadAccess": "read"})
    db.commit()
    turn = runs.StageTurn(db, ("u", "c", "s", key), "task", None)
    lead = design_profiles.runtime_agent(turn.run["snapshot"], key)
    member = turn.prepare(lead)
    assert "核查受众范围" in member.persona and not member.tool_ids
    assert "统一色调" in lead.persona and "canvas.nodes.create" not in lead.tool_ids
    assert "核查受众范围" not in design_profiles.runtime_agent(cards, "od_strategy").persona
    for change in [{"memberAccess": {"od_strategy": "edit"}}, {"memberDuties": {"od_ui": "越界"}},
                   {"memberDuties": {"od_strategy": "长"*1001}}, {"leadAccess": "director"}]:
        with pytest.raises(ValueError):
            design_profiles.save_override(db, "u", key, 1, change)
    design_profiles.save_override(db, "u", key, 1, {}, reset=True)
    assert design_profiles.resolve(db, "u")[key]["memberAccess"] == cards[key]["memberAccess"]
    db.close()


@pytest.mark.asyncio
async def test_review_repair_reads_current_handoff_and_preserves_blockers(tmp_path, monkeypatch):
    import json
    from opendesign_backend.domains.assistant_engine import agentscope_adapter, design_recovery
    from opendesign_backend.domains.assistant_engine.engine_port import EngineEvent

    db = open_db(tmp_path / "review-repair.db")
    scope = ("u", "c", "s", "od_team_commerce")
    run = runs.start(db, scope, "r")
    while "review" not in run["ready"]:
        if run["state"] == "waiting_user":
            run = runs.decide(db, scope, run, "A")
        key = run["ready"][0]
        run = runs.record(db, scope, run, key, run["stages"][key]["owner"], sample(key))
    turn = runs.StageTurn(db, scope, "review", None)
    turn.prepare(design_profiles.runtime_agent(run["snapshot"], scope[3]))
    issue = dict(issueId="1", artifactId="page", version=1, location="标题",
                 requirement="按确认文案", evidence="缺字", owner="od_graphic", fix="补字",
                 recheck="核对标题", severity="blocker")
    report = dict(summary="缺字", issues=[issue], unverified=[])

    async def events():
        yield EngineEvent("text_delta", {"delta": json.dumps({**report, "unverified": None})})

    async def repair(model, system, text):
        assert "交付page" in text and "交付variants" in text
        return json.dumps({**report, "issues": []})

    monkeypatch.setattr(agentscope_adapter, "reply_without_tools", repair)
    async for _ in design_recovery.collect(events(), turn, lambda: None, [], []):
        pass
    assert json.loads(turn.draft)["issues"] == [issue]
    db.close()


def test_sparse_views_inherit_without_overriding_fixed():
    import json
    from opendesign_backend.domains.assistant_engine import design_artifacts

    draft = dict(summary="角色", unverified=[], objectId="角色", variable=["动作"], materials=["布"],
                 fixed={"主色": "蓝", "版次": "一"}, views={"正面": {"主色": "蓝"}, "背面": {"动作": "站立"}})
    def validate():
        return design_artifacts.validate("character", {"owner": "od_character"}, json.dumps(draft), {}, [], [])
    assert validate()["views"] == {"正面": draft["fixed"], "背面": {**draft["fixed"], "动作": "站立"}}
    draft["views"]["背面"]["主色"] = "红"
    with pytest.raises(ValueError, match="锁定项"):
        validate()
    draft["views"]["背面"] = {"动作": "站立"}
    draft["fixed"]["版次"] = "长" * 10000
    draft["views"] = {str(i): {"动作": "站立"} for i in range(8)}
    with pytest.raises(ValueError, match="上限"):
        validate()


def test_legacy_sparse_views_repair_without_request(tmp_path):
    import json
    from opendesign_backend.domains.assistant_engine.turn_budget import open_design_budget

    db = open_db(tmp_path / "legacy.db")
    scope = ("u", "canvas", "session", "od_team_ip")
    run = runs.start(db, scope, "r")
    for key in ("brief", "outline", "voice"):
        run = runs.record(db, scope, run, key, run["stages"][key]["owner"], "前序")
    draft = dict(summary="角色", unverified=[], objectId="角色", variable=[], materials=["布"],
                 fixed={"主色": "蓝"}, views={"背面": {"范围": "轮廓"}})
    for version in (1, 2):
        if version == 2:
            run = runs.redo(db, scope, run, "character")
        run = runs.record(db, scope, run, "character", "od_character", json.dumps(draft))
    run["invalidDraft"] = dict(key="character", version=2, error="锁定项不一致", retry=False, truncated=False)
    runs._save(db, scope, run)
    db.commit()
    old = runs.latest(db, scope)
    assert old["invalidDraft"]["retry"]
    turn = runs.StageTurn(db, scope, "retry", dict(kind="redo", runId="r", revision=old["revision"], value="character"))
    turn.prepare(design_profiles.runtime_agent(old["snapshot"], scope[3]))
    turn.begin(open_design_budget(tmp_path, "session", "r", True))
    assert turn.repair_locally([], []) == "角色"
    assert turn.run["usage"][-1]["requests"] == 0 and turn.run["ready"] == ["direction"]
    assert turn.run["current"] == {**old["current"], "character": 3}
    assert runs.content(db, scope, old, "character") == json.dumps(draft)
    db.close()


def test_direction_questions_are_versioned_and_require_explicit_answers(tmp_path):
    import json
    db = open_db(tmp_path / "questions.db")
    scope = ("u", "c", "s", "od_team_brand")
    run = runs.start(db, scope, "turn")
    while "direction" not in run["ready"]:
        key = run["ready"][0]
        run = runs.record(db, scope, run, key, run["stages"][key]["owner"], sample(key))
    question = {"id": "palette", "label": "配色", "options": [
        {"id": "green", "label": "森林绿", "colors": ["#556644"]}], "recommended": ["green"],
        "reason": "适合自然主题"}
    draft = dict(summary="方向", unverified=[], goal="自然", audience="青年", required=[],
                 variable=[], source="用户", directions={"A": "林间"}, questions=[question])
    run = runs.record(db, scope, run, "direction", run["stages"]["direction"]["owner"],
                      json.dumps(draft), authority=([], []))
    assert runs.summary(run)["questions"][0]["options"][0]["colors"] == ["#556644"]
    for answers in [None, {}, {"palette": ["unknown"]}, {"palette": ["green", "green"]},
                    {"palette": ["green"], "other": ["green"]}, {"palette": "越界"}]:
        with pytest.raises(ValueError):
            runs.decide(db, scope, run, "A · 林间", answers=answers)
        assert runs.latest(db, scope) == run
    approved = runs.decide(db, scope, run, "A · 林间", answers={"palette": ["green"]})
    assert approved["decision"]["directionId"] == "A"
    assert approved["decision"]["answers"] == {"palette": ["green"]}
    assert "配色：森林绿" in approved["decision"]["choice"]
    assert runs.summary(approved)["questions"] == []
    assert "questions" not in runs.redo(db, scope, approved, "direction")


def test_manual_team_controls_survive_restart_without_model_or_replay(tmp_path):
    path = tmp_path / "manual.db"
    db = open_db(path)
    scope = ("u", "c", "s", "od_team_brand")
    original = runs.start(db, scope, "task")

    def action(run, kind, value=""):
        return {"kind": kind, "value": value, "runId": run["id"], "revision": run["revision"]}

    paused = runs.StageTurn(db, scope, "pause", action(original, "pause"))
    assert paused.paused and runs.summary(paused.run)["manualPause"]
    db.close()
    db = open_db(path)
    snapshot = runs.latest(db, scope)
    for command in [None, action(original, "next"), action(snapshot, "next"), action(snapshot, "pause")]:
        with pytest.raises(ValueError):
            runs.StageTurn(db, scope, "stale", command)
    updated = runs.StageTurn(db, scope, "edit", action(snapshot, "requirements", "保留绿色"))
    assert updated.paused and updated.run["manualPause"]
    assert runs.summary(updated.run)["requirements"] == "保留绿色"
    resumed = runs.StageTurn(db, scope, "resume", action(updated.run, "resume"))
    assert resumed.paused and not runs.summary(resumed.run)["manualPause"]
    assert resumed.run.get("usage", []) == [] and resumed.run["current"] == {}
    with pytest.raises(ValueError):
        runs.StageTurn(db, scope, "stale", action(updated.run, "resume"))
    current = runs.StageTurn(db, scope, "continue", action(resumed.run, "next"))
    assert current.key == original["ready"][0]
    agent = design_profiles.runtime_agent(current.run["snapshot"], scope[-1])
    assert "保留绿色" in current.prepare(agent).persona
    cleared = runs.StageTurn(db, scope, "clear", action(resumed.run, "requirements"))
    assert not runs.summary(cleared.run)["requirements"]
    with pytest.raises(ValueError):
        runs.StageTurn(db, scope, "bad", action(cleared.run, "requirements", "a" * 1001))
    ended = runs.StageTurn(db, scope, "cancel", action(cleared.run, "cancel"))
    assert ended.run["state"] == "cancelled"
    with pytest.raises(ValueError):
        runs.StageTurn(db, scope, "late", action(ended.run, "resume"))
    db.close()


def test_preflight_plan_matches_runtime_and_binds_selected_scope(tmp_path):
    db = open_db(tmp_path / "plan.db")
    scope = ("u", "c", "s", "od_team_brand")
    cards = design_profiles.resolve(db, "u")
    plan = runs.preview_plan(cards, scope[-1])
    assert "copy" in plan["outputs"] and "direction" not in plan["outputs"]
    assert "brief" in plan["outputs"]["copy"] and "identity" not in plan["outputs"]["copy"]
    assert runs.latest(db, scope) is None
    command = {"kind": "start", "value": plan["version"], "outputs": ["copy"]}
    for patch in [{"value": "wrong"}, {"outputs": ["brief"]}, {"outputs": []}]:
        with pytest.raises(ValueError):
            runs.StageTurn(db, scope, "t", {**command, **patch})
        assert runs.latest(db, scope) is None
    current = runs.StageTurn(db, scope, "t", command)
    with pytest.raises(ValueError):
        runs.StageTurn(db, scope, "other", command)
    run = current.run
    while run["ready"]:
        key = run["ready"][0]
        run = runs.record(db, scope, run, key, run["stages"][key]["owner"], sample(key))
    assert run["state"] == "waiting_user"
    assert runs.summary(run)["plannedOutputs"] == ["copy"]
    selected = runs.decide(db, scope, run, "A", outputs=["copy"])
    assert list(selected["stages"]) == plan["outputs"]["copy"]
    db.close()


def test_rework_targets_chosen_version_even_with_sibling_ready(tmp_path):
    db = open_db(tmp_path / "version.db")
    scope = ("u", "c", "s", "od_team_brand")
    run = runs.start(db, scope, "task")
    run = runs.record(db, scope, run, "brief", "od_strategy", "简报")
    key = "explore_od_visual"
    for version in (1, 2):
        if version == 2:
            run = runs.redo(db, scope, run, key)
        run = runs.record(db, scope, run, key, "od_visual", "初稿绿色" if version == 1 else "新版红色",
                          usage={"turnId": f"turn{version}", "status": "done"})
    action = {"kind": "redo", "revision": run["revision"], "runId": "task", "value": key}
    for invalid in [0, 3, True, "1"]:
        with pytest.raises(ValueError):
            runs.StageTurn(db, scope, "bad", {**action, "baseVersion": invalid})
        assert runs.latest(db, scope) == run
    stage = runs.StageTurn(db, scope, "edit", {**action, "baseVersion": 1, "reason": "保留造型"})
    assert stage.key == key and stage.run["ready"][0] != key
    prompt = stage.prepare(design_profiles.runtime_agent(run["snapshot"], scope[-1])).persona
    assert "初稿绿色" in prompt and "新版红色" not in prompt and "保留造型" in prompt
    assert runs.content(db, scope, run, key) == "新版红色"
    saved = runs.record(db, scope, stage.run, key, "od_visual", "第三版")
    assert saved["current"][key] == 3 and runs.content(db, scope, saved, key) == "第三版"
    db.close()


def test_continuation_requires_current_receipt_and_stops_at_gates(tmp_path):
    db = open_db(tmp_path / "chain.db")
    scope = ("u", "c", "s", "od_team_brand")
    run = runs.start(db, scope, "run")
    command = {"kind": "advance", "mode": "balanced", "runId": "run", "revision": run["revision"], "value": ""}
    step = runs.StageTurn(db, scope, "t", command)
    assert step.sequence == "balanced"
    usage = {"turnId": "t", "status": "done", "sequence": step.sequence, "requests": 1, "toolSteps": 0}
    run = runs.record(db, scope, run, "brief", "od_strategy", "稿", usage=usage)
    command.update(revision=run["revision"], value="t")
    usage = run["usage"][-1]
    assert runs.summary(run)["continueFrom"] == {"turnId": "t", "mode": "balanced"}
    for patch in [{"value": "other"}, {"revision": 0}, {"mode": "auto"}, {"mode": "invalid"}]:
        with pytest.raises(ValueError):
            runs.StageTurn(db, scope, "other", {**command, **patch})
    next_turn = runs.StageTurn(db, scope, "next", command)
    assert next_turn.key == run["ready"][0]
    for patch in [{"manualPause": True}, {"attempt": {}}, {"effectiveLimits": [1, 10]},
                  {"effectiveLimits": [5, 2], "usage": [{**usage, "toolSteps": 2}]},
                  {"usage": [{**usage, "status": "failed"}]}, {"state": "waiting_user"}]:
        assert not runs.can_continue({**run, **patch}, "balanced", "t")
    assert not runs.can_continue({**run, "ready": ["review"]}, "balanced", "t")
    assert runs.can_continue({**run, "ready": ["review"], "usage": [{**usage, "sequence": "auto"}]}, "auto", "t")
    while run["ready"]:
        key = run["ready"][0]
        run = runs.record(db, scope, run, key, run["stages"][key]["owner"], sample(key))
    assert run["state"] == "waiting_user"
    with pytest.raises(ValueError):
        runs.StageTurn(db, scope, "blocked", {**command, "value": "", "revision": run["revision"]})
    db.close()


def test_sequence_two_windows_share_one_attempt_and_cannot_replay(tmp_path):
    from opendesign_backend.domains.assistant_engine.turn_budget import open_design_budget

    path = tmp_path / "windows.db"
    db, other = open_db(path), open_db(path)
    scope = ("u", "c", "s", "od_team_brand")
    run = runs.start(db, scope, "first")
    assert not runs.can_continue({**run, "ready": ["review"]}, "balanced", "")
    source = ""
    for turn_id in ("a", "b"):
        action = dict(kind="advance", runId="first", revision=run["revision"], mode="balanced", value=source)
        first = runs.StageTurn(db, scope, turn_id, action)
        duplicate = runs.StageTurn(other, scope, "other", action)
        budget = open_design_budget(tmp_path, "s", "first", True)
        first.begin(budget)
        with pytest.raises(ValueError):
            duplicate.begin(budget)
        budget.spend_request()
        first.finish('{"summary":"目标","unverified":[],"goal":"邀请","audience":"管理员","source":"简报","required":[],"variable":[]}'
                     if first.key == "brief" else '{"summary":"视觉方向","unverified":[]}')
        run = runs.latest(other, scope)
        assert runs.summary(run)["continueFrom"] == {"turnId": turn_id, "mode": "balanced"}
        with pytest.raises(ValueError):
            runs.StageTurn(other, scope, "replay", action)
        source = turn_id
    assert [entry["requests"] for entry in run["usage"]] == [1, 1]
    db.close()
    other.close()


def test_parallel_read_only_preparation_rejects_stale_branch(tmp_path):
    """离线试点只并发读取，写入仍走现有串行驱动，不调用模型。"""
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    path = tmp_path / "parallel.db"
    db = open_db(path)
    scope = ("u", "c", "s", "od_team_brand")
    run = runs.start(db, scope, "trial")
    run = runs.record(db, scope, run, "brief", "od_strategy", "简报")
    keys = run["ready"][:2]
    assert len(keys) == 2
    barrier = Barrier(2, timeout=5)

    def prepare(key):
        reader = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            owner = run["stages"][key]["owner"]
            action = dict(kind="assign", value=key, ownerId=owner, revision=run["revision"], runId="trial")
            stage = runs.StageTurn(reader, scope, key, action)
            barrier.wait()
            role = stage.prepare(design_profiles.runtime_agent(run["snapshot"], scope[-1]))
            assert role.tool_mode == "read"
            return runs.input_versions(stage.run, key)
        finally:
            reader.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        inputs = list(pool.map(prepare, keys))
    assert inputs == [{"brief": 1}, {"brief": 1}]
    first, second = keys
    saved = runs.record(db, scope, run, second, run["stages"][second]["owner"], "先完成")
    assert first in saved["ready"] and "direction" not in saved["ready"]
    revised = runs.redo(db, scope, saved, "brief")
    assert runs.input_versions(revised, first) != inputs[0]
    with pytest.raises(ValueError):
        runs.record(db, scope, run, first, run["stages"][first]["owner"], "旧输入")
    assert runs.latest(db, scope) == revised
    db.close()


def test_creative_sequence_rejects_missing_stale_and_unrelated_receipts(tmp_path):
    from opendesign_backend.domains.assistant_engine.design_choices import recommended_draft
    db = open_db(tmp_path / "creative.db")
    scope = ("u", "c", "s", "od_team_brand")
    run = runs.start(db, scope, "brief")
    assert not runs.can_continue(run, "creative", "")
    run = runs.record(db, scope, run, "brief", "od_strategy", "草稿",
                      usage=dict(turnId="brief", sequence="creative", status="done", requests=1, toolSteps=0))
    assert runs.can_continue(run, "creative", "brief")
    for patch in ({"revision": 0}, {"attempt": {}}, {"manualPause": True}, {"state": "done"},
                  {"effectiveLimits": [1, 8]}, {"state": "needs_revision"}):
        assert not runs.can_continue({**run, **patch}, "creative", "brief")
    assert not runs.can_continue(run, "creative", "other")
    assert not runs.can_continue(run, "auto", "brief")
    assert not recommended_draft("direction", {"directions": {"B": "方案"}, "questions": [
        dict(id="x", label="颜色", recommended=[], required=True, allowCustom=False, options=[])]}, 1)
    db.close()


def test_normalize_draft_keeps_strings_and_rejects_ambiguous_data():
    from opendesign_backend.domains.assistant_engine.design_recovery import normalize_draft
    assert normalize_draft('以下是草稿：```json\n{"a":[1,],}\n```') == '{"a":[1]}'
    assert normalize_draft('{"a":",}",}') == '{"a":",}"}'
    for text in ('{"x":', '{"x":1} {"x":2}', '解释 {"x":1}', ' ' * 64000 + '{"a":1,}'):
        assert normalize_draft(text) == text
