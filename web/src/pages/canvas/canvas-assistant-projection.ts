import {
    agentAssistantFailureText, assistantPermissionMode,
    type AssistantGenerationProposal, type AssistantScriptProposal,
    type AssistantAttachment, type AssistantSkillSelection, type AssistantDelegation,
    type AssistantReasoningSegment, type AgentTurnEnd, type AssistantTurn,
} from "@/services/api/agent-assistant";
import type { CanvasRun } from "./canvas-assistant-recovery";

/** 已决定过的提议只记一个键：同意用 proposalId，谢绝加后缀，两种结果不会互相冒充。 */
export function dismissedProposalKey(proposalId: string) {
    return `${proposalId}:skipped`;
}

/** 审批弹窗里「取消」只记 dismissed：不写 :skipped，卡片仍可再次打开审阅。 */
export function dismissedApprovalKey(proposalId: string) {
    return `${proposalId}:dismissed`;
}

/** 待用户确认的一项：生成提案或脚本提案。 */
export type AssistantApproval = {
    key: string;
    kind: "generation" | "script";
    turnId: string;
    canvasId: string;
    sessionId: string;
    proposal: AssistantGenerationProposal | AssistantScriptProposal;
    batch?: AssistantGenerationProposal[];
    alwaysAllowSession?: boolean;
};

/**
 * 从一回合的提案里挑出还需要用户确认的项。
 *
 * 已处理过、已谢绝、已完成或没有落地目标的提案都不再入队；
 * 保留提案顺序，实时展示时再按回合汇总。
 */
export function buildAssistantApprovals(input: {
    canvasId: string;
    sessionId: string;
    turnId: string;
    proposals?: AssistantGenerationProposal[];
    scriptProposals?: AssistantScriptProposal[];
    handled?: ReadonlySet<string>;
}): AssistantApproval[] {
    const handled = input.handled ?? new Set<string>();
    const items: AssistantApproval[] = [];
    (input.proposals ?? []).forEach((proposal) => {
        if (!proposal?.proposalId) return;
        if (proposal.status && proposal.status !== "pending") return;
        if (handled.has(proposal.proposalId)
            || handled.has(dismissedProposalKey(proposal.proposalId))
            || handled.has(dismissedApprovalKey(proposal.proposalId))) return;
        if (!proposal.nodeIds?.length) return;
        items.push({
            key: `${input.canvasId}:${input.sessionId}:${input.turnId}:${proposal.proposalId}`,
            kind: "generation",
            turnId: input.turnId,
            canvasId: input.canvasId,
            sessionId: input.sessionId,
            proposal,
        });
    });
    (input.scriptProposals ?? []).forEach((proposal, index) => {
        if (!proposal?.proposalId) return;
        if (proposal.status && proposal.status !== "pending") return;
        if (handled.has(proposal.proposalId) || handled.has(dismissedApprovalKey(proposal.proposalId))) return;
        items.push({
            key: `${input.canvasId}:${input.sessionId}:${input.turnId}:script:${index}`,
            kind: "script",
            turnId: input.turnId,
            canvasId: input.canvasId,
            sessionId: input.sessionId,
            proposal,
            alwaysAllowSession: false,
        });
    });
    return items;
}

type SettledTurnInput = {
    canvasId: string;
    userText: string;
    selectedNodeIds: string[];
    attachments: AssistantAttachment[];
    skills: AssistantSkillSelection[];
    planMode?: boolean;
    agentId?: string | null;
    delegations: AssistantDelegation[];
    reasoning: AssistantReasoningSegment[];
    supplements: CanvasRun["supplements"];
};

/** 流内 turn_end 是回合终态：发送、回答与确认三条流共用同一套投影，界面不必等历史重读才有结果。 */
export function settledTurnFromStream(end: AgentTurnEnd, input: SettledTurnInput): AssistantTurn {
    const accepted = input.supplements.filter((item) => item.status === "accepted");
    return {
        turnId: end.turnId || `${input.canvasId}:${Date.now()}`,
        continuationId: end.continuationId,
        permissionMode: assistantPermissionMode(end.permissionMode),
        planMode: end.planMode ?? input.planMode ?? undefined,
        agentId: end.agentId ?? input.agentId ?? undefined,
        agentName: end.agentName,
        ...(end.selectedModel ? { selectedModel: end.selectedModel } : {}),
        agentKind: end.agentKind,
        delegations: (end.delegations ?? input.delegations).map((item) => (item.status === "running" ? { ...item, status: "cancelled" as const } : item)),
        userText: input.userText,
        selectedNodeIds: input.selectedNodeIds,
        reply: typeof end.reply === "string" ? end.reply : "",
        toolCalls: end.toolCalls || [],
        // 宿主终态是权威值（含空数组）：照它替换，清掉流里可能已经过期的旧内容。
        // 只有字段确实缺失（旧记录、旧宿主）才退回流里已收到的片段，且这一轮已结束，不再有「正在思考」。
        reasoning: end.reasoning === undefined ? input.reasoning.map((segment) => ({ ...segment, status: "done" as const })) : end.reasoning,
        change: end.change ?? null,
        proposals: end.proposals || [],
        scriptProposals: end.scriptProposals || [],
        proposalsInvalidated: end.proposalsInvalidated,
        outputs: end.outputs || [],
        plan: end.plan ?? null,
        error: end.error ? agentAssistantFailureText(end.errorReason ?? undefined, "这一轮没有全部完成，请核对已经落地的改动。") : null,
        errorReason: end.errorReason,
        cancelled: Boolean(end.cancelled),
        supplements: end.supplements || accepted.map((item) => item.text),
        attachments: end.attachments || input.attachments,
        skills: end.skills || input.skills,
        supplementInputs: end.supplementInputs || accepted.map((item) => ({ message: item.text, attachments: item.attachments, skills: item.skills })),
        createdAt: new Date().toISOString(),
    };
}

/** 只合并同一实时回合的待生成单。保留每张单的快照和幂等键，脚本仍独立处理。 */
export function groupTurnApprovals(items: AssistantApproval[]): AssistantApproval[] {
    const result: AssistantApproval[] = [];
    for (const item of items) {
        const last = result.at(-1);
        if (item.kind === "generation" && last?.kind === "generation" &&
            item.canvasId === last.canvasId && item.sessionId === last.sessionId && item.turnId === last.turnId) {
            const batch = last.batch ?? [last.proposal as AssistantGenerationProposal];
            if (!batch.some(p => p.proposalId === item.proposal.proposalId)) {
                last.batch = [...batch, item.proposal as AssistantGenerationProposal];
            }
        } else result.push({ ...item });
    }
    return result;
}
