import { AlertTriangle, Check, ChevronDown, Loader2, Minus, Users } from "lucide-react";
import { useState } from "react";

import type { AssistantDelegation, AssistantDelegationStatus } from "@/services/api/agent-assistant";
import { CanvasAssistantReply } from "./canvas-assistant-reply";

const STATUS_TEXT: Record<AssistantDelegationStatus, string> = {
    running: "处理中",
    completed: "已返回",
    error: "未完成",
    truncated: "已截断",
    cancelled: "已停止",
};

const STATUS_TONE: Record<AssistantDelegationStatus, string> = {
    running: "is-running",
    completed: "is-completed",
    error: "is-error",
    truncated: "is-truncated",
    cancelled: "is-cancelled",
};

function statusOf(item: AssistantDelegation, live: boolean): AssistantDelegationStatus {
    // 回合一结束就不能再转圈：残留的 running 一律按已停止展示。
    return item.status === "running" && !live ? "cancelled" : item.status;
}

function StatusIcon({ status }: { status: AssistantDelegationStatus }) {
    if (status === "running") return <span className="canvas-assistant-delegation-dot" aria-hidden="true" />;
    if (status === "completed") return <Check className="size-3.5" aria-hidden="true" />;
    if (status === "cancelled") return <Minus className="size-3.5" aria-hidden="true" />;
    return <AlertTriangle className="size-3.5" aria-hidden="true" />;
}

function overallText(statuses: AssistantDelegationStatus[]) {
    if (statuses.some((status) => status === "running")) return "进行中";
    if (statuses.every((status) => status === "cancelled")) return "已停止";
    if (statuses.some((status) => status === "error" || status === "truncated")) return "部分完成";
    return "已完成";
}

/** 团队回合的委派记录：谁是负责人、把什么交给了谁、对方回了什么。 */
export function CanvasAssistantDelegations({ delegations, leaderName, live = false }: { delegations?: AssistantDelegation[]; leaderName?: string; live?: boolean }) {
    const [expanded, setExpanded] = useState<Record<string, boolean>>({});
    if (!delegations?.length) return null;
    const statuses = delegations.map((item) => statusOf(item, live));
    const runningCount = statuses.filter((status) => status === "running").length;
    const toggle = (id: string) => setExpanded((current) => ({ ...current, [id]: !current[id] }));

    return (
        <div className="canvas-assistant-card canvas-assistant-delegations" role="group" aria-label="团队协作">
            <div className="canvas-assistant-delegations-head">
                <Users className="size-3.5" aria-hidden="true" />
                <strong>团队协作 · {delegations.length} 次委派</strong>
                <span className={`canvas-assistant-delegations-status ${runningCount ? "is-running" : ""}`} aria-live="polite">
                    {runningCount ? `${runningCount} 位成员在协作` : overallText(statuses)}
                </span>
            </div>
            {leaderName ? <p className="canvas-assistant-meta">{leaderName} 分派任务并汇总结果，成员之间不直接对话。</p> : null}
            <ol>
                {delegations.map((item) => {
                    const status = statusOf(item, live);
                    const canExpand = status === "completed" || status === "truncated" || status === "error";
                    const open = Boolean(expanded[item.delegationId]);
                    return (
                        <li key={item.delegationId} className={`canvas-assistant-delegation ${STATUS_TONE[status]}`}>
                            <button
                                type="button"
                                className="canvas-assistant-delegation-row"
                                aria-expanded={canExpand ? open : undefined}
                                disabled={!canExpand}
                                onClick={() => canExpand && toggle(item.delegationId)}
                            >
                                <span className="canvas-assistant-delegation-main">
                                    <span className="canvas-assistant-delegation-name">{item.memberName}</span>
                                    <span className="canvas-assistant-delegation-prompt">{item.prompt}</span>
                                </span>
                                <span className="canvas-assistant-delegation-state">
                                    <StatusIcon status={status} />
                                    {STATUS_TEXT[status]}{item.summaryTruncated && " · 摘要已缩短"}
                                    {canExpand ? <ChevronDown className={`size-3 transition-transform ${open ? "rotate-180" : ""}`} aria-hidden="true" /> : null}
                                </span>
                            </button>
                            {open ? (
                                <div className="canvas-assistant-delegation-reply">
                                    {status === "error" ? <p className="canvas-assistant-meta">这位成员没有完成，由负责人决定是否继续。</p> : null}
                                    {status === "truncated" ? <p className="canvas-assistant-meta">回复不完整，请核对交付内容。</p> : null}
                                    {item.reply ? <CanvasAssistantReply text={item.reply} /> : status !== "error" ? <p className="canvas-assistant-meta">成员没有返回文字结果。</p> : null}
                                </div>
                            ) : null}
                        </li>
                    );
                })}
            </ol>
            <p className="canvas-assistant-meta">成员按分工协作，结果由负责人汇总。{runningCount ? "成员完成后在这里显示结果。" : ""}</p>
        </div>
    );
}
