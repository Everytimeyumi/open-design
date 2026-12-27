import { expect, test } from "bun:test";
import type { DesignRun } from "../src/services/api/assistant-agents";
import { designStageView, stageActivity, stageHandoffs } from "../src/pages/canvas/design-stage-view";

const stage = { key: "brief", owner: "视觉设计师", task: "简报", ready: false, version: 2 };
const run: DesignRun = {
    runId: "demo", revision: 4, state: "ready",
    stages: [{ ...stage, historyOnly: true, key: "old", ready: true }, stage,
        { key: "review", owner: stage.owner, task: "汇总", ready: true }],
};

test("按本轮阶段统计，同一负责人可接手下一阶段", () => {
    const view = designStageView(run);
    expect(view.finished).toBe(1);
    expect(view.stages).toHaveLength(2);
    expect(view.next?.key).toBe("review");
    expect(view.title).toBe("下一阶段 · 视觉设计师");
});

test("待确认、拒绝、终止与完成均不显示继续按钮", () => {
    for (const state of ["waiting_user", "cancelled", "done", "blocked", "needs_revision"] as const) {
        expect(designStageView({ ...run, state }).next).toBeUndefined();
    }
    expect(designStageView({ ...run, state: "waiting_user", gate: "page" }).title).toBe("请确认代表页面");
    expect(designStageView({ ...run, state: "waiting_user", rejected: { gate: "direction", version: 2, reason: "" } }).canChoose).toBe(false);
});

test("错误草稿与无效评审不计入完成数", () => {
    const invalidDraft = { key: "brief", version: 2, error: "字段缺失", retry: true };
    expect(designStageView({ ...run, invalidDraft }).finished).toBe(0);
    expect(designStageView({ ...run, stages: [{ ...stage, key: "review" }], review: { error: "格式错误" } }).finished).toBe(0);
});

test("待核对回合优先于方向选择，停止后不再提供核对", () => {
    const pendingAttempt = { stage: "brief", turnId: "t", active: false };
    const view = designStageView({ ...run, state: "waiting_user", pendingAttempt });
    expect(view.canChoose).toBe(false);
    expect(view.title).toBe("中断回合待核对");
    expect(designStageView({ ...run, state: "cancelled", pendingAttempt }).pending).toBeFalsy();
});

test("预算耗尽不再继续，空阶段不误报已交付", () => {
    const usage = [{ stage: "brief", requests: 2, toolSteps: 0, durationMs: null, turnId: "t" }];
    expect(designStageView({ ...run, limits: [2, 0], usage }).next).toBeUndefined();
    expect(designStageView({ ...run, stages: [] }).title).not.toBe("阶段草稿已汇总");
});

test("运行中和核对中均不允许从就绪数据再次推进", () => {
    for (const active of [true, false]) {
        const pendingAttempt = { active, stage: "review", turnId: "t" };
        const view = designStageView({ ...run, pendingAttempt });
        expect(view.next).toBeUndefined();
        expect(view.title).toBe(active ? "阶段执行中" : "中断回合待核对");
    }
});

test("旧任务没有预算数据仍可手动确认方向，超时后提示重试", () => {
    const view = designStageView({ ...run, state: "waiting_user" });
    expect(view.canChoose).toBe(true);
    expect(view.title).toBe("请确认设计方向");
    const retry = designStageView({ ...run, usage: [
        { stage: "review", requests: 1, toolSteps: 0, durationMs: 500, turnId: "t", status: "timeout" },
    ] });
    expect(retry.interrupted).toBe(true);
    expect(retry.title).toBe("阶段未完成 · 视觉设计师");
});


test("交接只接受本版已结算的输入依据，不能用配置依赖伪造收件记录", () => {
    const source = { ...stage, ownerId: "one" };
    const target = { ...stage, ownerId: "two", key: "review", depends: ["brief"] };
    const snapshot = { ...run, stages: [source, target] };
    expect(stageHandoffs(snapshot, source)).toEqual([]);
    const entry = { stage: "review", requests: 1, toolSteps: 0, durationMs: 1, turnId: "t", version: 2,
        inputs: { stages: { brief: 2 }, nodeIds: [], assetIds: [], pins: [] } };
    expect(stageHandoffs({ ...snapshot, usage: [entry] }, source)).toEqual([target]);
    expect(stageHandoffs({ ...snapshot, usage: [{ ...entry, version: 1 }] }, source)).toEqual([]);
    expect(stageHandoffs({ ...snapshot, usage: [{ ...entry, status: "failed" }] }, source)).toEqual([]);
});

test("依赖未交付、等待确认、运行中与已终止分别显示", () => {
    const task = { ...stage, key: "copy", version: undefined, depends: ["brief"] };
    const snapshot = { ...run, stages: [{ ...stage, version: undefined }, task] };
    expect(stageActivity(snapshot, task)).toContain("视觉设计师");
    expect(stageActivity({ ...run, state: "waiting_user" }, task)).toBe("等待用户确认");
    expect(stageActivity({ ...run, pendingAttempt: { active: true, stage: task.key, turnId: "t" } }, task)).toBe("工作中");
    expect(stageActivity({ ...run, state: "cancelled" }, task)).toBe("已停止");
});

test("手动暂停优先于就绪快照，恢复后仍需主动继续", () => {
    const paused = designStageView({ ...run, manualPause: true });
    expect(paused.title).toBe("团队协作已暂停");
    expect(paused.next).toBeUndefined();
    expect(paused.canChoose).toBe(false);
    expect(designStageView({ ...run, manualPause: false }).next?.key).toBe("review");
});
