import { useQuery } from "@tanstack/react-query";
import { Button, Checkbox, Input, Popconfirm } from "antd";
import { useState } from "react";

import { assistantChangedNodeIds } from "./canvas-assistant-copy";
import { readDesignRun } from "@/services/api/assistant-agents";
import type { AssistantAttachment, AssistantSkillSelection, DesignAction } from "@/services/api/agent-assistant";
import type { CanvasAssistantController } from "./use-canvas-assistant";

const attemptLabels = {
    done: "已交付", invalid: "格式错误", interrupted: "中断", budget: "已达限额",
    timeout: "超时", cancelled: "已停止", paused: "暂停", failed: "失败",
};

type StageSelection = { nodes: string[]; attachments: AssistantAttachment[]; skills: AssistantSkillSelection[] };

export function DesignStages({ assistant, disabled, onLocate, selection }: {
    onLocate: (ids: string[]) => void;
    assistant: CanvasAssistantController;
    disabled: boolean;
    selection: StageSelection;
}) {
    const [consent, setConsent] = useState("");
    const { agentId, canvasId, sessionId, streaming, sessionBusy, turns } = assistant;

    const query = useQuery({
        queryKey: ["design-run", canvasId, sessionId, agentId, turns.at(-1)?.turnId],
        queryFn: () => readDesignRun(canvasId, sessionId!, agentId),
        enabled: !!sessionId && !streaming,
        retry: false,
    });
    const run = query.data?.run;
    if (query.isError) return <Button size="small" onClick={() => void query.refetch()}>重新读取团队阶段</Button>;
    if (!run) return <p className="canvas-assistant-meta">发送简报开始团队设计，每次发言推进一个阶段。</p>;
    const cancelled = run.state === "cancelled";
    const pending = run.pendingAttempt;
    const busy = cancelled || !!pending?.active || disabled || streaming || sessionBusy || query.isFetching;
    const scopeKey = JSON.stringify([run.runId, run.revision, selection]);
    function act(kind: DesignAction["kind"] | "next", value: string, label: string, remember = false, outputs?: string[]) {
        if (busy || !run) return;
        const share = consent === scopeKey && (kind === "next" || kind === "choose" || kind === "redo");
        const assets = new Set(selection.attachments.flatMap((a) => a.assetId ? [a.assetId] : []));
        const references = share ? [...assets].map((id) => ({ kind: "asset" as const, id })) : [];
        setConsent("");
        void assistant.send(label, share ? selection.nodes : [], references, {
            agentId,
            ...(share ? { attachments: selection.attachments, skills: selection.skills } : {}),
            ...(kind === "next" ? {} : { designAction: { kind, value, runId: run.runId, revision: run.revision,
                ...(outputs?.length ? { outputs } : {}), ...(remember && query.data?.memoryEnabled ? { remember: true } : {}) } }),
        });
    }
    const byTurn = new Map(turns.map((turn) => [turn.turnId, turn]));
    const nodes = [...new Set((query.data?.deliveryTurns ?? []).flatMap((id) => {
        const turn = byTurn.get(id);
        return !turn || assistant.turnStatus[id]?.undone ? [] : assistantChangedNodeIds(turn.change);
    }))];
    const totals = (run.usage ?? []).reduce((sum, item) => ({
        requests: sum.requests + item.requests, tools: sum.tools + item.toolSteps,
    }), { requests: 0, tools: 0 });
    const rule = query.data?.memoryEnabled ? query.data.projectRule : null;
    const blocked = run.state === "blocked" || run.state === "needs_revision";
    const page = run.gate === "page";
    const next = run.stages.find((s) => s.ready);
    return (
        <details className="max-h-64 shrink-0 overflow-auto px-3 py-2 text-xs" open={!!pending || blocked || run.state === "waiting_user"}>
            <summary className="cursor-pointer">
                {pending ? (pending.active ? "阶段执行中" : "中断回合待核对") : cancelled ? "团队任务已取消" : run.rejected ? "已暂停，等待返工" : run.invalidDraft ? "草稿需修复" : blocked ? "评审需处理" : run.state === "waiting_user" ? (page ? "请确认代表页面" : "请确认设计方向") : next ? "下一阶段 · " + next.owner : "阶段草稿已汇总"}
            </summary>
            {next && <p>下一阶段模型 · {next.modelKey || "跟随默认助手模型"}</p>}
            {!cancelled && !pending && !!(selection.nodes.length || selection.skills.length || selection.attachments.length) && (
                <Checkbox checked={consent === scopeKey} disabled={busy}
                    onChange={(e) => setConsent(e.target.checked ? scopeKey : "")}>
                    下次推进或返工时附上已选的 {selection.nodes.length} 个节点、{selection.attachments.length} 个附件和 {selection.skills.length} 项技能。仅本次生效，不发送输入框文字。
                </Checkbox>
            )}
            {!!run.usage?.length && (
                <p>已结算 · 请求 {totals.requests}{run.limits && " / " + run.limits[0]} · 工具 {totals.tools}{run.limits && " / " + run.limits[1]}</p>
            )}
            {run.decision && <p className="break-words">本次方向 v{run.decision.version} · {run.decision.choice}</p>}
            {run.pageDecision && <p className="break-words">代表页面 v{run.pageDecision.version} · {run.pageDecision.choice}</p>}
            {pending && (pending.active
                ? <Button size="small" onClick={() => void query.refetch()}>刷新运行状态</Button>
                : <section role="alert">
                    <p>{run.stages.find((s) => s.key === pending.stage)?.owner} 的回合没有结束记录。请先核对画布、历史和已提交任务。</p>
                    <p>结算只记录已用请求和工具次数，不重发操作，也不会推进阶段。</p>
                    <Button size="small" disabled={busy} onClick={() => act("reconcile", "", "核对中断回合并结算")}>已核对，结算用量</Button>
                </section>)}
            {cancelled ? <p>历史草稿与已执行的操作仍保留。请新建对话开始下一项任务。</p> : (
                <Popconfirm title="确定取消本次团队任务？" description="将停止后续阶段，未执行提案失效，已有画布操作会保留。"
                    okText="取消任务" cancelText="保留任务" onConfirm={() => act("cancel", "", "取消团队任务")}>
                    <Button size="small" disabled={busy}>取消团队任务</Button>
                </Popconfirm>
            )}
            {!!nodes.length && <Button size="small" onClick={() => onLocate(nodes)}>定位本版交付 · {nodes.length} 个节点</Button>}
            {query.data?.memoryEnabled && !query.data.projectRule && <p>项目尚未保存方向。</p>}
            {rule && <details className="break-words">
                <summary className="cursor-pointer">项目已保存方向 v{rule.revision} · {rule.choice}</summary>
                <p>来自{rule.sourceCanvas === canvasId ? "本画布" : "画布 " + rule.sourceCanvas} · 方向 v{rule.directionVersion}</p>
                <p>来源任务 · {rule.sourceRun === run.runId ? "本次任务" : rule.sourceRun}</p>
            </details>}
            {!cancelled && run.invalidDraft && <section role="alert">
                <p>草稿 v{run.invalidDraft.version} 未通过检查 · {run.invalidDraft.error}</p>
                {run.invalidDraft.retry
                    ? <Button size="small" disabled={busy} onClick={() => act("redo", run.invalidDraft!.key, "修复草稿格式")}>修复一次</Button>
                    : <p>已保留原稿，无法继续修复。请核对后新建对话。</p>}
            </section>}
            {!cancelled && run.review?.repeated && <p role="alert">同一成果连续两次出现相同阻塞问题，已停止返工。请核对原稿并新建对话调整要求。</p>}
            {!cancelled && run.review?.error && <p role="alert">{run.review.error}，请返工评审阶段。格式只能修复一次。</p>}
            {run.review?.summary && <p>{run.review.summary}</p>}
            {!!run.review?.unverified?.length && <p>未实测 · {run.review.unverified.join("、")}</p>}
            {run.review?.issues?.map((issue) => (
                <div key={issue.issueId} className="my-2">
                    <strong>{issue.severity === "blocker" ? "阻塞" : "建议"} · {issue.location} v{issue.version}</strong>
                    <p>{issue.requirement} · {issue.evidence}</p>
                    <p>{issue.fix} · 复验要求 {issue.recheck}</p>
                    <Button size="small" disabled={busy || run.review?.repeated}
                        onClick={() => act("redo", issue.artifactId, "按评审返工：" + issue.issueId)}>
                        退回{run.stages.find((s) => s.key === issue.artifactId)?.owner}
                    </Button>
                </div>
            ))}
            {run.stages.map((s) => (
                <div className="my-2" key={s.key}>
                    <strong>{s.owner} · {s.historyOnly ? "历史阶段 · 不在本次范围" : s.version ? "v" + s.version : s.ready ? "可开始" : "等待前序"}</strong>
                    {!pending && !cancelled && !run.review?.repeated && !s.historyOnly && s.version && !run.invalidDraft && <Button type="link" size="small" disabled={busy || run.review?.repeated}
                        onClick={() => act("redo", s.key, "重新处理：" + s.task)}>返工</Button>}
                    <p>{s.task}</p>
                    {run.usage?.filter((u) => u.stage === s.key).map((u) => (
                        <details className="canvas-assistant-meta" key={u.turnId}>
                            <summary className="cursor-pointer">
                                {u.version ? "v" + u.version + (u.version === s.version ? "" : "（历史）") : "尝试"} · {attemptLabels[u.status ?? "done"]} · {u.requests} 次请求 · {u.toolSteps} 步工具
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
                            <p className="whitespace-pre-wrap break-words">{byTurn.get(u.turnId)?.reply || "请在历史对话中查看此版本。"}</p>
                        </details>
                    ))}
                </div>
            ))}
            {!cancelled && run.rejected && <p>已拒绝 v{run.rejected.version} · {run.rejected.reason || "未填写原因"}。请返工该阶段后再确认。</p>}
            {run.state === "waiting_user" && !run.rejected && (
                <DirectionChoice key={JSON.stringify([canvasId, sessionId, agentId, run.runId, run.revision, query.data?.memoryEnabled])}
                    options={run.stages.filter((s) => run.outputOptions?.includes(s.key))}
                    busy={busy} page={page} directions={run.directions} memory={!page && !!query.data?.memoryEnabled}
                    reject={(value) => act("reject", value, page ? "拒绝页面并暂停" : "拒绝方向并暂停")}
                    submit={(value, remember, outputs) => act("choose", value, (page ? "选定页面：" : "选定方向：") + value, remember, outputs)} />
            )}
            {!pending && next && <Button size="small" disabled={busy} onClick={() => act("next", "", "继续下一阶段")}>继续下一阶段</Button>}
            {!pending && run.state === "done" && <p>可在下方指定落图内容，写入仍需确认。新任务请新建对话。</p>}
        </details>
    );
}

function DirectionChoice({ busy, page, memory, submit, reject, directions, options }: {
    options: { key: string; task: string; owner: string }[];
    directions?: Record<string, string> | null;
    busy: boolean;
    page: boolean;
    memory: boolean;
    reject: (reason: string) => void;
    submit: (choice: string, remember: boolean, outputs: string[]) => void;
}) {
    const [outputs, setOutputs] = useState<string[]>([]);
    const [choice, setChoice] = useState("");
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
            {!page && options.length > 1 && <details>
                <summary>交付范围 · {outputs.length ? `指定 ${outputs.length} 项` : "全部"}</summary>
                <p>勾选本次需要的成果。团队会补齐前置阶段并评审，留空则全部交付。</p>
                {options.map(({ key, owner, task }) => <div key={key}>
                    <Checkbox checked={outputs.includes(key)} disabled={busy}
                        onChange={(e) => setOutputs(e.target.checked ? [...outputs, key] : outputs.filter((k) => k !== key))}>
                        {owner} · {task}
                    </Checkbox>
                </div>)}
            </details>}
            {memory && <Checkbox checked={remember} disabled={busy} onChange={(e) => setRemember(e.target.checked)}>
                保存为项目方向，供后续设计对话使用
            </Checkbox>}
            <Button size="small" disabled={busy || !choice.trim()}
                onClick={() => submit(choice.trim(), remember, outputs)}>{page ? "确认页面并继续" : "确认方向并继续"}</Button>
            <Button size="small" disabled={busy} onClick={() => reject(choice.trim())}>拒绝并暂停</Button>
            <p>拒绝时输入框内容作为原因，不调用模型。</p>
            <p>仅确认{page ? "页面" : "方向"}，不批准写入或付费生成。</p>
        </>
    );
}
