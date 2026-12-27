import type { DesignRun } from "@/services/api/assistant-agents";

/** 从同一份运行快照计算标题、进度和操作，历史记录仅供详情查看。 */
export function designStageView(run: DesignRun) {
    const cancelled = run.state === "cancelled";
    const pending = cancelled ? null : run.pendingAttempt;
    const totals = (run.usage ?? []).reduce((sum, item) => ({
        requests: sum.requests + item.requests, tools: sum.tools + item.toolSteps,
    }), { requests: 0, tools: 0 });
    const blocked = run.state === "blocked" || run.state === "needs_revision";
    const page = run.gate === "page";
    const issue = run.invalidDraft;
    const stages = run.stages.filter((s) => !s.historyOnly);
    const exhausted = !!run.limits && run.limits[0] > 0 && totals.requests >= run.limits[0];
    const available = !run.manualPause && !pending && !issue && !run.rejected && !run.review?.error && !run.review?.repeated;
    const canChoose = available && run.state === "waiting_user";
    const next = available && !exhausted && run.state === "ready" ? stages.find((s) => s.ready) : undefined;
    const failed = stages.find((s) => s.key === issue?.key);
    const finished = stages.filter((s) => s.version && s !== failed && !(s.key === "review" && run.review?.error)).length;
    const last = run.usage?.at(-1);
    const interrupted = last && ["timeout", "failed", "budget", "cancelled"].includes(last.status ?? "");
    const title = pending ? (pending.active ? "阶段执行中" : "中断回合待核对")
        : cancelled ? "团队任务已取消" : run.manualPause ? "团队协作已暂停" : run.rejected ? "已暂停，等待返工"
        : issue ? "团队已暂停" : blocked || run.review?.error || run.review?.repeated ? "评审需处理"
        : run.state === "done" ? "阶段草稿已汇总"
        : exhausted ? "团队请求已达上限"
        : canChoose ? (page ? "请确认代表页面" : "请确认设计方向")
        : next ? (interrupted ? "阶段未完成 · " : "下一阶段 · ") + next.owner : "暂无可执行阶段";
    return { cancelled, pending, totals, blocked, page, issue, stages, next, failed, finished,
        last, interrupted, title, exhausted, canChoose };
}

export type DesignStage = DesignRun["stages"][number];

/** 依赖是计划，只有当前接收版本的成功记录能证明实际使用过该版输入。 */
export function stageHandoffs(run: DesignRun, source: DesignStage) {
    if (!source.version || source.historyOnly) return [];
    return run.stages.filter(target => !target.historyOnly && target.version && target.key !== source.key &&
        run.usage?.some(u => u.stage === target.key && u.version === target.version &&
            (!u.status || u.status === "done") && u.inputs?.stages[source.key] === source.version));
}

/** 不用成员姓名推测负责关系，旧快照没有依赖信息时显示保守状态。 */
export function stageActivity(run: DesignRun, stage: DesignStage): string {
    if (stage.historyOnly) return "历史阶段 · 不在本次范围";
    if (run.state !== "cancelled" && run.pendingAttempt?.stage === stage.key)
        return run.pendingAttempt.active ? "工作中" : "待核对";
    if (run.invalidDraft?.key === stage.key || (stage.key === "review" && run.review?.error)) return "待修复";
    if (stage.version) return "v" + stage.version;
    if (run.state === "cancelled") return "已停止";
    if (run.manualPause) return "暂停中";
    if (run.rejected) return "等待返工";
    if (run.state === "waiting_user") return "等待用户确认";
    if (stage.ready) return "可开始";
    const missing = run.stages.filter(s => !s.historyOnly && !s.version && stage.depends?.includes(s.key));
    return missing.length ? "等待" + [...new Set(missing.map(s => s.owner))].join("、") : "待开始";
}
