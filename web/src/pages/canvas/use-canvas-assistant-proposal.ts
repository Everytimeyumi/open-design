import { useCallback, useRef, useState } from "react";

import { confirmAssistantProduction, confirmAssistantProposalRunnable, type AssistantGenerationProposal } from "@/services/api/agent-assistant";
import { isTerminalTaskStatus, queryGenerationTask, subscribeGenerationTasks, type GenerationTask } from "@/services/api/task-center";
import { armAssistantContinuation, registerAssistantSubmission } from "@/services/api/assistant-continuation";
import { refreshLocalCanvasProjectIfChanged } from "@/services/local-workspace-repository";
import type { Skill } from "@/services/api/skills";
import type { CanvasConnection, CanvasNodeData } from "@/types/canvas";

import { executeAssistantProposal } from "./canvas-assistant-proposal-execution";
import { AssistantProposalBlockedError, prepareAssistantProposalSnapshot } from "./canvas-assistant-proposal-snapshot";
import { recordAssistantProposalCanvasRejection, readAssistantProposalSourceState, readPersistedAssistantProposalSource } from "./canvas-assistant-proposal-source";
import { useCanvasOwnerLifetime } from "./canvas-owner-epoch";
import type { CanvasNodeGenerationOptions } from "./use-canvas-generation-executor";

type GenerateNode = (nodeId: string, mode: "image" | "video" | "audio", prompt: string, options?: CanvasNodeGenerationOptions) => Promise<unknown>;

type AssistantOrderTaskBinding = {
    /** 节点绑定的任务刚由服务端为这次确认创建，允许覆盖节点上残留的旧任务绑定。 */
    replaceBinding?: boolean;
};

export async function consumeAssistantOrderTasks(input: {
    nodeIds: string[];
    taskIds: string[];
    queryTask?: typeof queryGenerationTask;
    bindTask: (nodeId: string, task: GenerationTask, binding?: AssistantOrderTaskBinding) => void;
    applyResult: (nodeId: string, task: GenerationTask) => Promise<void>;
    subscribeTasks?: (ids: string[], listener: (task: GenerationTask) => void) => () => void;
}) {
    const queryTask = input.queryTask ?? queryGenerationTask;
    const subscribeTasks = input.subscribeTasks ?? subscribeGenerationTasks;
    // 任务在服务端创建时可能还在排队；此时把结果写回节点只能等任务落定后订阅，
    // 否则节点会一直停在「排队中」，直到用户刷新画布才被恢复流程补写。
    const pending = new Map<string, string>();
    for (const [index, nodeId] of input.nodeIds.entries()) {
        const taskId = input.taskIds[index];
        if (!taskId) continue;
        const task = await queryTask(taskId);
        input.bindTask(nodeId, task, { replaceBinding: true });
        if (isTerminalTaskStatus(task.status)) {
            if (task.status === "succeeded") await input.applyResult(nodeId, task);
            continue;
        }
        pending.set(task.id, nodeId);
    }
    if (!pending.size) return;
    let unsubscribe: (() => void) | undefined;
    unsubscribe = subscribeTasks([...pending.keys()], task => {
        if (!isTerminalTaskStatus(task.status)) return;
        const nodeId = pending.get(task.id);
        if (!nodeId) return;
        pending.delete(task.id);
        if (task.status !== "succeeded") {
            // 失败/取消等终态必须把任务状态写回节点，否则界面会一直停在「排队中」。
            input.bindTask(nodeId, task);
            if (!pending.size) unsubscribe?.();
            return;
        }
        void (async () => {
            try {
                await input.applyResult(nodeId, task);
            } catch (error) {
                console.warn("生成任务结果写回失败", { taskId: task.id, error });
            } finally {
                if (!pending.size) unsubscribe?.();
            }
        })();
    });
}

type UseCanvasAssistantProposalOptions = {
    projectId: string;
    addedSkills: Skill[];
    nodesRef: { current: CanvasNodeData[] };
    connectionsRef: { current: CanvasConnection[] };
    handledProposals: ReadonlySet<string>;
    markProposalHandled: (proposalId: string) => void;
    handleGenerateNode: GenerateNode;
    bindGenerationTask: (nodeId: string, task: GenerationTask, binding?: AssistantOrderTaskBinding) => void;
    applyGenerationTaskResult: (nodeId: string, task: GenerationTask) => Promise<void>;
    continuationSessionId?: string | null;
    continuePlan?: boolean;
    onContinuationArmed?: () => void;
};

export function useCanvasAssistantProposal({
    projectId,
    addedSkills,
    nodesRef,
    connectionsRef,
    handledProposals,
    markProposalHandled,
    handleGenerateNode,
    bindGenerationTask,
    applyGenerationTaskResult,
    continuationSessionId,
    continuePlan,
    onContinuationArmed,
}: UseCanvasAssistantProposalOptions) {
    const claimsRef = useRef(new Set<string>());
    const attemptedProductionsRef = useRef(new Set<string>());
    const [assistantProposalFeedback, setAssistantProposalFeedback] = useState<Record<string, string>>({});
    const [runningProposalIds, setRunningProposalIds] = useState<ReadonlySet<string>>(() => new Set());
    const handledRef = useRef(handledProposals);
    handledRef.current = handledProposals;
    const markHandledRef = useRef(markProposalHandled);
    markHandledRef.current = markProposalHandled;
    const handleGenerateNodeRef = useRef(handleGenerateNode);
    handleGenerateNodeRef.current = handleGenerateNode;
    const addedSkillsRef = useRef(addedSkills);
    addedSkillsRef.current = addedSkills;
    const projectIdRef = useRef(projectId);
    projectIdRef.current = projectId;
    const { lifetime } = useCanvasOwnerLifetime(projectId);

    const runAssistantProposal = useCallback(
        (proposal: AssistantGenerationProposal, turnId: string) => {
            const owner = lifetime.capture(projectId);
            const generateForThisRun = handleGenerateNodeRef.current;
            const proposalId = proposal.proposalId;
            const sessionId = continuationSessionId;
            // 只有真正停泊等确认的 external 提交提案才有可等的外部结果：
            // propose-only 的提案（自定义助手/团队领导）不产生自动继续。
            const wantsContinuation = Boolean(continuePlan && sessionId && proposal.parked);
            let continuationId: string | undefined;
            setAssistantProposalFeedback((current) => ({ ...current, [proposalId]: "" }));
            setRunningProposalIds((current) => new Set(current).add(proposalId));
            if (proposal.production) {
                if (claimsRef.current.has(proposalId) || handledRef.current.has(proposalId)) {
                    setRunningProposalIds(current => { const next = new Set(current); next.delete(proposalId); return next; });
                    return;
                }
                claimsRef.current.add(proposalId);
                const confirmationKey = `${owner.canvasId}:${turnId}:${proposalId}`;
                void (async () => {
                    if (!attemptedProductionsRef.current.has(confirmationKey)) {
                        await prepareAssistantProposalSnapshot(
                            proposal,
                            () => readAssistantProposalSourceState(owner.canvasId, nodesRef.current, connectionsRef.current, addedSkillsRef.current),
                            () => readPersistedAssistantProposalSource(owner.canvasId),
                        );
                    }
                    if (!lifetime.matches(owner, projectIdRef.current)) return;
                    // An unknown HTTP result is recovered using the same immutable
                    // plan. The backend rechecks it and reuses accepted task IDs.
                    attemptedProductionsRef.current.add(confirmationKey);
                    const result = await confirmAssistantProduction(owner.canvasId, turnId, proposal, wantsContinuation, sessionId ?? undefined);
                    await refreshLocalCanvasProjectIfChanged(owner.canvasId);
                    if (!lifetime.matches(owner, projectIdRef.current)) return;
                    await consumeAssistantOrderTasks({
                        nodeIds: proposal.nodeIds,
                        taskIds: result.taskIds,
                        bindTask: bindGenerationTask,
                        applyResult: applyGenerationTaskResult,
                    });
                    if (!lifetime.matches(owner, projectIdRef.current)) return;
                    markHandledRef.current(proposalId);
                    if (result.continuationId) onContinuationArmed?.();
                    setAssistantProposalFeedback(current => ({ ...current, [proposalId]: result.continuationId ? "已登记自动继续，等待生成结果。" : "任务已提交，可在任务中心查看进度。" }));
                })().catch(error => {
                    if (!lifetime.matches(owner, projectIdRef.current)) return;
                    if (error instanceof AssistantProposalBlockedError && (error.reason === "canvas_saving" || error.reason === "canvas_conflict")) recordAssistantProposalCanvasRejection(owner.canvasId);
                    setAssistantProposalFeedback(current => ({ ...current, [proposalId]: error instanceof AssistantProposalBlockedError ? error.message : "暂未确认制作是否开始，请重试查询同一方案，不会重复提交已接受的素材。" }));
                }).finally(() => {
                    claimsRef.current.delete(proposalId);
                    setRunningProposalIds(current => { const next = new Set(current); next.delete(proposalId); return next; });
                });
                return;
            }
            void executeAssistantProposal({
                proposal,
                nodes: nodesRef.current,
                claims: claimsRef.current,
                isHandled: handledRef.current.has(proposal.proposalId),
                confirmRunnable: () => confirmAssistantProposalRunnable(turnId, proposal.proposalId, owner.canvasId),
                prepare: async () => {
                    const snapshot = await prepareAssistantProposalSnapshot(
                        proposal,
                        () => readAssistantProposalSourceState(owner.canvasId, nodesRef.current, connectionsRef.current, addedSkillsRef.current),
                        () => readPersistedAssistantProposalSource(owner.canvasId),
                    ).catch(error => {
                        if (error instanceof AssistantProposalBlockedError && (error.reason === "canvas_saving" || error.reason === "canvas_conflict") && lifetime.matches(owner, projectIdRef.current)) recordAssistantProposalCanvasRejection(owner.canvasId);
                        throw error;
                    });
                    return snapshot;
                },
                confirmOrder: async (confirmedInputs) => {
                    const canConfirmViaOrder = confirmedInputs.nodes
                        .filter((node) => proposal.nodeIds.includes(node.id))
                        .every((node) => {
                            const count = Number(node.metadata?.count ?? 1);
                            return (!Number.isFinite(count) || count <= 1)
                                && node.metadata?.seedreamMode !== "layers"
                                && Number(node.metadata?.seedreamMaxImages ?? 1) <= 1;
                        });
                    if (!canConfirmViaOrder) {
                        if (wantsContinuation) {
                            continuationId = (await armAssistantContinuation(owner.canvasId, sessionId!, turnId, proposal)).id;
                            onContinuationArmed?.();
                        }
                        return null;
                    }
                    const result = await confirmAssistantProduction(owner.canvasId, turnId, proposal, wantsContinuation, sessionId ?? undefined);
                    await refreshLocalCanvasProjectIfChanged(owner.canvasId);
                    if (result.continuationId) {
                        continuationId = result.continuationId;
                        onContinuationArmed?.();
                    }
                    await consumeAssistantOrderTasks({
                        nodeIds: [...new Set(proposal.nodeIds)],
                        taskIds: result.taskIds,
                        bindTask: bindGenerationTask,
                        applyResult: applyGenerationTaskResult,
                    });
                    return result;
                },
                generate: (id, kind, prompt, options) => generateForThisRun(id, kind, prompt, { ...options, ...(continuationId ? { onSubmissionPlan: manifest => registerAssistantSubmission(continuationId!, manifest).then(() => undefined) } : {}) }),
                stillOwns: () => lifetime.matches(owner, projectIdRef.current),
                markHandled: (proposalId) => markHandledRef.current(proposalId),
                notify: (content) => {
                    setAssistantProposalFeedback((current) => ({ ...current, [proposalId]: content }));
                },
            }).finally(() => {
                setRunningProposalIds((current) => {
                    const next = new Set(current);
                    next.delete(proposalId);
                    return next;
                });
            });
        },
        [connectionsRef, lifetime, nodesRef, projectId, continuationSessionId, continuePlan, onContinuationArmed, bindGenerationTask, applyGenerationTaskResult],
    );

    return { runAssistantProposal, assistantProposalFeedback, runningProposalIds };
}
