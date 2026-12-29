import "./design-stages.css";
import type { useDesignSequence } from "./use-design-sequence";
import { ReworkButton } from "./design-rework";
import { DirectionQuestions, decisionSummary, type Answers } from "./design-questions";
import { designStageView, stageActivity, stageHandoffs } from "./design-stage-view";
import { useQuery } from "@tanstack/react-query";
import { Button, Checkbox, Input, Popconfirm } from "antd";
import { createPortal } from "react-dom";
import { useRef, useState } from "react";

import { assistantChangedNodeIds, assistantVisibleReply } from "./canvas-assistant-copy";
import { readDesignRun, type DesignRun } from "@/services/api/assistant-agents";
import type { AssistantAttachment, AssistantSkillSelection, DesignAction } from "@/services/api/agent-assistant";
import type { CanvasAssistantController } from "./use-canvas-assistant";

const attemptLabels = {
    done: "已交付", invalid: "格式错误", interrupted: "中断", budget: "已达限额",
    timeout: "超时", cancelled: "已停止", paused: "暂停", failed: "失败",
};

type StageSelection = { nodes: string[]; attachments: AssistantAttachment[]; skills: AssistantSkillSelection[] };

/** 头像、进度和待办读取相同快照；切换会话时不会沿用旧成员的交付。 */
export function useDesignRun(assistant: CanvasAssistantController) {
    const { canvasId, agentId, sessionId, turns, streaming } = assistant;
    return useQuery({
        queryKey: ["design-run", canvasId, sessionId, agentId, turns.at(-1)?.turnId],
        queryFn: () => readDesignRun(canvasId, sessionId!, agentId),
        enabled: agentId.startsWith("od_team_") && !!sessionId && !streaming,
        retry: false,
    });
}

export function DesignStages({ query, sequence, onTurn, actionHost, assistant, disabled, onLocate, selection }: {
    query: ReturnType<typeof useDesignRun>;
    sequence: ReturnType<typeof useDesignSequence>;
    onTurn: (id: string) => void;
    actionHost: HTMLDivElement | null;
    onLocate: (ids: string[]) => void;
    assistant: CanvasAssistantController;
    disabled: boolean;
    selection: StageSelection;
}) {
    const detailRef = useRef<HTMLDetailsElement>(null);
    const [consent, setConsent] = useState("");
    const { agentId, canvasId, sessionId, streaming, sessionBusy, turns } = assistant;

    const run = query.data?.run;
    if (sequence.running) return <div className="canvas-team-status canvas-team-heading" role="status">
        {sequence.stopping ? "本阶段结束后停止，不再推进。" : "团队正在连续推进"}
        <Button size="small" disabled={sequence.stopping} onClick={sequence.stop}>停止后续推进</Button>
    </div>;
    if (streaming) return <div className="canvas-team-status" role="status">团队正在处理，请稍候…</div>;
    if (query.isError) return <Button size="small" onClick={() => void query.refetch()}>重新读取团队阶段</Button>;
    if (query.isLoading) return <div className="canvas-team-status" role="status">正在读取团队进度…</div>;
    if (!run) return sequence.automatic ? null : <p className="canvas-assistant-meta mx-4 mb-2">发送简报开始团队设计，每次发言推进一个阶段。</p>;
    const { cancelled, pending, totals, blocked, page, issue, stages, next, failed, finished,
        last, interrupted, title, exhausted, canChoose } = designStageView(run);
    const continuous = next && !(last?.status === "timeout" && last.stage === next.key) && run.canStartSequence && sequence.mode !== "step"
        && (sequence.mode !== "balanced" || run.canStartBalanced !== false);
    const busy = cancelled || !!pending?.active || disabled || streaming || sessionBusy || query.isFetching;
    const scopeKey = JSON.stringify([run.runId, run.revision, selection]);
    function act(kind: DesignAction["kind"], value: string, label: string, remember = false, outputs?: string[], answers?: Answers, reason?: string, baseVersion?: number) {
        if (busy || !run) return;
        const share = consent === scopeKey && (kind === "next" || kind === "choose" || kind === "redo" || kind === "regenerate");
        const assets = new Set(selection.attachments.flatMap((a) => a.assetId ? [a.assetId] : []));
        const references = share ? [...assets].map((id) => ({ kind: "asset" as const, id })) : [];
        setConsent("");
        void assistant.send(label, share ? selection.nodes : [], references, {
            agentId,
            ...(share ? { attachments: selection.attachments, skills: selection.skills } : {}),
            designAction: { kind, value, ...(reason ? { reason } : {}), ...(baseVersion ? { baseVersion } : {}), runId: run.runId, revision: run.revision,
                ...(outputs?.length ? { outputs } : {}), ...(answers ? { answers } : {}), ...(remember && query.data?.memoryEnabled ? { remember: true } : {}) },
        });
    }
    const byTurn = new Map(turns.map((turn) => [turn.turnId, turn]));
    const nodes = [...new Set((query.data?.deliveryTurns ?? []).flatMap((id) => {
        const turn = byTurn.get(id);
        return !turn || assistant.turnStatus[id]?.undone ? [] : assistantChangedNodeIds(turn.change);
    }))];
    const rule = query.data?.memoryEnabled ? query.data.projectRule : null;
    // 顶部详情和底部待办共用一次查询与本次素材授权，避免两个面板分别推进同一回合。
    const shareSelection = !cancelled && !pending && !!(selection.nodes.length || selection.skills.length || selection.attachments.length) && (
        <Checkbox checked={consent === scopeKey} disabled={busy}
            onChange={(e) => setConsent(e.target.checked ? scopeKey : "")}>
            下次推进或返工时附上已选的 {selection.nodes.length} 个节点、{selection.attachments.length} 个附件和 {selection.skills.length} 项技能。仅本次生效，不发送输入框文字。
        </Checkbox>
    );
    function rework(key: string, label: string, button: string) {
        if (!run) return null;
        return <ReworkButton run={run} stageKey={key} button={button}
            disabled={busy || !!run.manualPause || exhausted || !!pending || !!run.review?.repeated}
            submit={(reason, baseVersion) => act("redo", key, label + (reason ? "，修改要求：" + reason : ""),
                false, undefined, undefined, reason, baseVersion)} />;
    }
    const needsReview = !issue && (blocked || !!run.rejected);
    const hasAction = !cancelled && (pending ? !pending.active :
        !!(run.manualPause || next || canChoose || issue || needsReview || run.review?.error || run.review?.repeated || (exhausted && run.state !== "done")));
    return (
        <section className="canvas-team-status" key={run.runId} aria-label="团队进度">
            <details className="canvas-team-details" ref={detailRef}>
                <summary>
                    <span className="canvas-team-heading">
                        <strong role="status" className={blocked || run.rejected ? "canvas-assistant-failed" : ""}>{title}</strong>
                        <span className="canvas-assistant-meta">{finished} / {stages.length} 阶段</span>
                    </span>
                    <span className="canvas-team-track" aria-hidden="true">
                        <span style={{ width: (stages.length ? finished / stages.length * 100 : 0) + "%" }} />
                    </span>
                    <span className="canvas-team-toggle">{issue ? "查看错误与阶段详情" : "查看阶段详情"}</span>
                </summary>
                {pending?.active && <Button size="small" onClick={() => void query.refetch()}>刷新运行状态</Button>}
                {!hasAction && shareSelection}
                {run.state === "done" && <p>可在下方继续调整，生成前会请你确认。新任务请新建对话。</p>}
                {issue && <p>草稿 v{issue.version} · {issue.error}</p>}
                {next && <p>下一阶段模型 · {next.modelKey || "跟随默认助手模型"}</p>}
                {!!run.usage?.length && (
                    <p>已结算 · 请求 {totals.requests}{run.limits && " / " + run.limits[0]} · 工具 {totals.tools}{run.limits && " / " + run.limits[1]}</p>
                )}
                {run.decision && <p className="break-words">{run.decision.automatic ? "推荐方向" : "本次方向"} v{run.decision.version} · {run.decision.choice}</p>}
                {run.pageDecision && <p className="break-words">代表页面 v{run.pageDecision.version} · {run.pageDecision.choice}</p>}
                <div className="design-run-controls">
                    {query.data?.memoryEnabled && !query.data.projectRule && <span>项目尚未保存方向</span>}
                    {!!nodes.length && <Button size="small" onClick={() => onLocate(nodes)}>定位本版交付 · {nodes.length} 个节点</Button>}
                    {cancelled ? <p>历史草稿与已执行的操作仍保留。请新建对话开始下一项任务。</p> : (
                        <Popconfirm title="确定取消本次团队任务？" description="将停止后续阶段，未执行提案失效，已有画布操作会保留。"
                            okText="取消任务" cancelText="保留任务" onConfirm={() => act("cancel", "", "取消团队任务")}>
                            <Button size="small" type="text" danger disabled={busy}>取消团队任务</Button>
                        </Popconfirm>
                    )}
                </div>
                {rule && <details className="break-words">
                    <summary className="cursor-pointer">项目已保存方向 v{rule.revision} · {rule.choice}</summary>
                    <p>来自{rule.sourceCanvas === canvasId ? "本画布" : "画布 " + rule.sourceCanvas} · 方向 v{rule.directionVersion}</p>
                    <p>来源任务 · {rule.sourceRun === run.runId ? "本次任务" : rule.sourceRun}</p>
                </details>}
                {run.review?.summary && <p>{run.review.summary}</p>}
                {!!run.review?.unverified?.length && <p>未实测 · {run.review.unverified.join("、")}</p>}
                {run.review?.issues?.map((issue) => {
                    const source = run.usage?.findLast(u => u.stage === issue.artifactId && u.version === issue.version &&
                        (!u.status || u.status === "done"));
                    const turn = source && byTurn.get(source.turnId);
                    const ids = turn && !assistant.turnStatus[turn.turnId]?.undone ? assistantChangedNodeIds(turn.change) : [];
                    return <div key={issue.issueId} className="my-2">
                        <strong>{issue.severity === "blocker" ? "阻塞" : "建议"} · {issue.location} v{issue.version}</strong>
                        <p>{issue.requirement} · {issue.evidence}</p>
                        <p>{issue.fix} · 复验要求 {issue.recheck}</p>
                        {!!ids.length && <Button size="small" onClick={() => onLocate(ids)}>定位关联节点</Button>}
                        {turn && <Button size="small" onClick={() => onTurn(turn.turnId)}>查看对应稿</Button>}
                        {issue.acceptedReason ? <p>本版保留 · {issue.acceptedReason}</p> : <>
                            {rework(issue.artifactId, "按评审返工：" + issue.issueId,
                                "退回" + (run.stages.find(s => s.key === issue.artifactId)?.owner ?? issue.owner))}
                            {issue.severity === "suggestion" && !cancelled && !pending && <details>
                                <summary>仅本版保留原样</summary>
                                <form onSubmit={event => {
                                    event.preventDefault();
                                    const reason = String(new FormData(event.currentTarget).get("reason") ?? "").trim();
                                    if (reason) act("acceptSuggestion", issue.issueId, "记录本版保留原因：" + reason,
                                        false, undefined, undefined, reason);
                                }}>
                                    <Input name="reason" required maxLength={300} aria-label="保留原因" placeholder="说明保留原因" />
                                    <Button disabled={busy} size="small" htmlType="submit">记录原因</Button>
                                </form>
                            </details>}
                        </>}
                    </div>;
                })}
                {run.stages.map((s) => (
                    <div className="design-timeline-step" key={s.key} data-complete={!!s.version && !s.historyOnly && s.key !== issue?.key}>
                        <div className="design-step-heading">
                            <strong>{s.owner} · <span>{stageActivity(run, s)}</span></strong>
                            {!pending && !cancelled && !run.review?.repeated && !s.historyOnly && s.version && !issue && !run.review?.error && s.version < 3 &&
                                rework(s.key, "重新处理：" + s.task, "返工")}
                        </div>
                        <p>{s.task}</p>
                        <ul className="design-step-links">
                            {stageHandoffs(run, s).map(target => <li key={target.key}>
                                <span>已交给 {target.owner}</span>
                                <span>{target.task}</span>
                            </li>)}
                        </ul>
                        {run.usage?.filter(u => u.stage === s.key && s.version && u.version === s.version &&
                            (!u.status || u.status === "done") && byTurn.has(u.turnId)).map(u =>
                            <Button key={u.turnId} size="small" onClick={() => onTurn(u.turnId)}>查看交付 v{s.version}</Button>)}
                        {run.usage?.filter((u) => u.stage === s.key).map((u) => (
                            <details className="canvas-assistant-meta" key={u.turnId}>
                                <summary className="cursor-pointer">
                                    {u.version ? "v" + u.version + (u.version === s.version ? "" : "（历史）") : "尝试"} · {u.intent === "consult" && u.status === "done" ? "已回复咨询" : attemptLabels[u.status ?? "done"]} · {u.requests} 次请求 · {u.toolSteps} 步工具
                                    {u.recovery === "continue" ? " · 自动续写" : u.recovery === "repair" ? " · 自动修复" : ""}
                                    {u.durationMs != null && " · " + (u.durationMs / 1000).toFixed(1) + " 秒"}
                                </summary>
                                {u.inputs && <div className="break-words">
                                    <p>模型 · {u.inputs.modelKey || "默认模型，未记录型号"}</p>
                                    {!!u.inputs.ruleRevision && <p>项目方向 v{u.inputs.ruleRevision}</p>}
                                    {!!Object.keys(u.inputs.stages).length && <p>依赖 · {Object.entries(u.inputs.stages).map(([key, version]) =>
                                        (run.stages.find((stage) => stage.key === key)?.owner ?? key) + "（" + key + "）v" + version).join("、")}</p>}
                                    <p>可用工具 · {u.inputs.tools.join("、") || "无"}</p>
                                    {u.inputs.pins.map((pin) => <p key={pin.skillId} title={pin.contentHash}>可读技能 · {pin.skillId} · {pin.versionId}</p>)}
                                    {!!u.inputs.nodeIds.length && <p>授权节点 · {u.inputs.nodeIds.join("、")}</p>}
                                    {!!u.inputs.assetIds.length && <p>授权素材 · {u.inputs.assetIds.join("、")}</p>}
                                </div>}
                                <p className="whitespace-pre-wrap break-words">{assistantVisibleReply(byTurn.get(u.turnId)?.reply || "") || "请在历史对话中查看此版本。"}</p>
                            </details>
                        ))}
                    </div>
                ))}
            </details>
            {actionHost && hasAction && createPortal(
                <section className="canvas-team-actions" aria-label="团队待办">
                    {!run.manualPause && !canChoose && !exhausted && !continuous && shareSelection}
                    {sequence.notice && <p role="alert">{sequence.notice}</p>}
                    {!cancelled && exhausted && <p role="alert">团队模型请求已达上限，请新建对话。</p>}
                    {!cancelled && issue && <div role="alert">
                        <p>{failed?.owner} · {issue.truncated ? "回复被截断，草稿不完整。" : "暂时无法整理创作方案。"}后续阶段尚未开始。</p>
                        {last?.recovery && <p>自动{last.recovery === "continue" ? "续写" : "修复"}后仍未通过检查。</p>}
                        {!exhausted && <div className="flex flex-wrap gap-2">
                            {issue.retry && <Button type="primary" size="small" disabled={busy} onClick={() => act("redo", issue.key, "修复草稿格式")}>修复一次</Button>}
                            {issue.version < 3
                                ? <Button size="small" disabled={busy} onClick={() => act("regenerate", issue.key, "按原要求重新生成当前阶段")}>重新生成</Button>
                                : <p>已达到修订上限，请新建对话。</p>}
                        </div>}
                    </div>}
                    {!cancelled && run.review?.repeated && <p role="alert">相同问题连续两次阻塞，请核对原稿并新建对话。</p>}
                    {!cancelled && run.review?.error && <p role="alert">{run.review.error}</p>}
                    {next && <p className="canvas-assistant-meta">{next.task}</p>}
                    {pending && !pending.active && <section role="alert">
                            <p>{run.stages.find((s) => s.key === pending.stage)?.owner} 的回合没有结束记录。请先核对画布、历史和已提交任务。</p>
                            <p>结算只记录已用请求和工具次数，不重发操作，也不会推进阶段。</p>
                            <Button size="small" disabled={busy} onClick={() => act("reconcile", "", "核对中断回合并结算")}>已核对，结算用量</Button>
                        </section>}
                    {!cancelled && run.rejected && <p>已拒绝 v{run.rejected.version} · {run.rejected.reason || "未填写原因"}。请返工该阶段后再确认。</p>}
                    {canChoose && !exhausted && <details className="canvas-team-choice">
                        <summary><strong>{page ? "等待你确认代表页面" : "等待你确认设计方向"}</strong><span className="canvas-team-open">去确认</span><span className="canvas-team-close">收起</span></summary>
                        {shareSelection}
                        <DirectionChoice key={JSON.stringify([canvasId, sessionId, agentId, run.runId, run.revision, query.data?.memoryEnabled])}
                            run={run} options={run.stages.filter((s) => run.outputOptions?.includes(s.key))}
                            busy={busy || exhausted} page={page} directions={run.directions} memory={!page && !!query.data?.memoryEnabled}
                            reject={(value) => act("reject", value, page ? "拒绝页面并暂停" : "拒绝方向并暂停")}
                            submit={(value, remember, outputs, answers) => act("choose", value, (page ? "选定页面：" : "选定方向：") + value, remember, outputs, answers)} />
                    </details>}
                    {!pending && (next || run.manualPause) && <details className="design-requirements">
                        <summary>{run.requirements ? "修改补充要求" : "补充要求"}</summary>
                        <p>保存后从下一阶段起生效，已有成果不变。清空后保存可撤销。</p>
                        <form onSubmit={event => {
                            event.preventDefault();
                            const text = String(new FormData(event.currentTarget).get("requirements") ?? "").trim();
                            act("requirements", text, text ? "更新后续阶段要求：" + text : "清空后续阶段要求");
                        }}>
                            <Input.TextArea aria-label="后续阶段要求" placeholder="例如，后续插画统一使用暖色调" name="requirements" maxLength={1000} rows={2}
                                disabled={busy} defaultValue={run.requirements} />
                            <Button size="small" htmlType="submit" disabled={busy}>保存要求</Button>
                        </form>
                    </details>}
                    {run.manualPause && !pending && <>
                        <p>后续阶段已暂停。恢复后仍需手动继续。</p>
                        <Button size="small" disabled={busy} onClick={() => act("resume", "", "恢复团队协作")}>恢复协作</Button>
                    </>}
                    <div className="design-stage-controls">
                    {next && run.canStartSequence && <label>协作方式
                        <select aria-label="协作方式" disabled={busy} value={sequence.mode}
                            onChange={e => sequence.setMode(e.target.value as typeof sequence.mode)}>
                            <option value="step">逐步推进</option>
                            <option value="balanced" disabled={run.canStartBalanced === false}>均衡协作</option>
                            <option value="auto">自主协作</option>
                        </select>
                    </label>}
                    {continuous && <>
                        <p>{sequence.mode === "balanced" ? "遇到确认点、评审或汇总前停下。" : "可连续执行至评审和汇总，遇到确认点停下。"}
                            后续请求可能计费，不附带选区、附件或技能。异常或断线即停。</p>
                        <Button type="primary" size="small" disabled={busy || !navigator.onLine}
                            onClick={() => { setConsent(""); void sequence.start(run); }}>开始连续推进</Button>
                    </>}
                    {next && !continuous && <Button type="primary" size="small" disabled={busy} onClick={() => act("next", "", interrupted ? "重试当前阶段" : "继续下一阶段")}>{interrupted ? "重试当前阶段" : "继续下一阶段"}</Button>}
                    {next && <Button size="small" disabled={busy} onClick={() => act("pause", "", "暂停团队协作")}>暂停协作</Button>}
                    </div>
                    {!cancelled && run.review?.error && !run.review.repeated && (
                        run.stages.some((s) => s.key === "review" && (s.version ?? 0) < 3) && run.reviewRetry !== false
                            ? <Button size="small" disabled={busy} onClick={() => act("redo", "review", "修复评审格式")}>修复评审</Button>
                            : <p>评审格式无法继续修复，请新建对话。</p>
                    )}
                    {needsReview && !pending && <Button size="small" onClick={() => {
                        const details = detailRef.current;
                        if (!details) return;
                        details.open = true;
                        details.querySelector("summary")?.focus();
                    }}>查看待处理阶段</Button>}
                </section>, actionHost)}
        </section>
    );
}

function DirectionChoice({ run, busy, page, memory, submit, reject, directions, options }: {
    run: DesignRun;
    options: { key: string; task: string; owner: string }[];
    directions?: Record<string, string> | null;
    busy: boolean;
    page: boolean;
    memory: boolean;
    reject: (reason: string) => void;
    submit: (choice: string, remember: boolean, outputs: string[], answers?: Answers) => void;
}) {
    // 未指定代表全部，主动清空则必须重新选择，不能把空数组传成“全部”。
    const [selected, setSelected] = useState<string[] | null>(() => page || !run.plannedOutputs?.length ? null :
        run.plannedOutputs.filter(key => options.some(o => o.key === key)));
    const outputs = selected ?? [];
    const empty = selected !== null && !selected.length;
    const planned = new Set(outputs.flatMap(key => run.outputPlans?.[key] ?? []));
    const prerequisites = run.stages.filter(stage => !stage.version && planned.has(stage.key)
        && !outputs.includes(stage.key) && !["review", "delivery"].includes(stage.key));
    const [choice, setChoice] = useState("");
    const questions = page ? [] : run.questions ?? [];
    const [answers, setAnswers] = useState<Answers>({});
    const { missing, tooLong, accepted } = decisionSummary(questions, answers, choice);
    const [remember, setRemember] = useState(false);
    return (
        <>
            {!page && Object.entries(directions ?? {}).map(([id, label]) => (
                <div key={id} className="my-1 break-words">
                    <Button size="small" disabled={busy} onClick={() => setChoice(id + " · " + label)}>选用 {id}</Button> {label}
                </div>
            ))}
            <Input aria-label={page ? "选定页面" : "选定方向"} placeholder={page ? "填写选定页面及适配要求" : "填写选定的方向或约束"} maxLength={1000}
                value={choice} onChange={(e) => setChoice(e.target.value)} />
            {!!questions.length && <DirectionQuestions questions={questions} answers={answers} onChange={setAnswers} busy={busy} />}
            {!!missing.length && <p role="status">还需选择 · {missing.join("、")}</p>}
            {tooLong && <p role="alert">方向与选项合计超过 1000 字，请精简。</p>}
            {!page && (options.length > 1 || selected !== null) && <details>
                <summary>交付范围 · {selected ? `指定 ${outputs.length} 项` : "全部"}</summary>
                <p>勾选指定成果，团队会补齐前置任务并评审。</p>
                <Button size="small" disabled={busy || selected === null} onClick={() => setSelected(null)}>恢复全部交付</Button>
                {options.map(({ key, owner, task }) => <div key={key}>
                    <Checkbox checked={outputs.includes(key)} disabled={busy}
                        onChange={(e) => setSelected(e.target.checked ? [...outputs, key] : outputs.filter((k) => k !== key))}>
                        {owner} · {task}
                    </Checkbox>
                </div>)}
                {prerequisites.map(stage => <p key={stage.key}>前置任务 · {stage.owner} · {stage.task}</p>)}
            </details>}
            {empty && <p role="alert">请选择至少一项成果或恢复全部交付。</p>}
            {memory && <Checkbox checked={remember} disabled={busy} onChange={(e) => setRemember(e.target.checked)}>
                保存为项目方向，供后续设计对话使用
            </Checkbox>}
            <Button size="small" disabled={busy || empty || !choice.trim() || !!missing.length || tooLong}
                onClick={() => submit(choice.trim(), remember, outputs, questions.length ? accepted : undefined)}>{page ? "确认页面并继续" : "确认方向并继续"}</Button>
            <Button size="small" disabled={busy} onClick={() => reject(choice.trim())}>拒绝并暂停</Button>
            <p>拒绝时输入框内容作为原因，不调用模型。</p>
            <p>仅确认{page ? "页面" : "方向"}，不批准写入或付费生成。</p>
        </>
    );
}
