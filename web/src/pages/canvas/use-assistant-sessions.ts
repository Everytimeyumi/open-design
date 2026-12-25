import { useCallback, type RefObject } from "react";
import { activateAssistantSession, createAssistantSession, deleteAssistantSession } from "@/services/api/agent-assistant";
import type { CanvasRun } from "./canvas-assistant-recovery";
import type { AssistantApproval } from "./canvas-assistant-projection";

export const DEFAULT_AGENT_ID = "od_general";

type SessionOptions = {
    namespaceRef: RefObject<string>;
    activeCanvasRef: RefObject<string>;
    runFor: (id: string) => CanvasRun;
    isLiveRun: (ns: string, id: string, run: CanvasRun) => boolean;
    loadHistory: (canvasId: string, sessionId?: string) => Promise<boolean>;
    rerenderIfActive: (id: string) => void;
    setPreferredAgentIdState: (id: string) => void;
    setApprovalQueue: (queue: AssistantApproval[]) => void;
};

export function useAssistantSessions({
    namespaceRef, activeCanvasRef, runFor, isLiveRun, loadHistory, rerenderIfActive,
    setPreferredAgentIdState, setApprovalQueue,
}: SessionOptions) {
    const startNewSession = useCallback(async () => {
        const originNamespace = namespaceRef.current;
        const targetCanvas = activeCanvasRef.current;
        const run = runFor(targetCanvas);
        if (run.streaming || run.sessionBusy) return;
        run.sessionBusy = true;
        ++run.historyRequest;
        rerenderIfActive(targetCanvas);
        try {
            const sessionId = await createAssistantSession(targetCanvas);
            if (!isLiveRun(originNamespace, targetCanvas, run)) return;
            run.sessionId = sessionId;
            setPreferredAgentIdState(DEFAULT_AGENT_ID);
            run.recovery = null;
            run.turns = [];
            run.reasoning = [];
            run.reasoningOpen = {};
            run.plan = null;
            run.error = null;
            run.pendingUserText = null;
            run.pendingContinuationId = null;
            run.pendingQuestion = null;
            run.pendingConfirm = null;
            run.lastSent = null;
            run.turnStatus = {};
            run.historyLoaded = true;
            run.historyError = null;
            // 新对话开始：旧的待确认提案不再弹窗。
            setApprovalQueue([]);
            void loadHistory(targetCanvas);
        } catch {
            if (isLiveRun(originNamespace, targetCanvas, run)) run.error = "没能新建对话，当前对话仍然保留。请重试。";
        } finally {
            run.sessionBusy = false;
            if (isLiveRun(originNamespace, targetCanvas, run)) rerenderIfActive(targetCanvas);
        }
    }, [isLiveRun, loadHistory, rerenderIfActive, runFor, namespaceRef, activeCanvasRef, setApprovalQueue, setPreferredAgentIdState]);

    const activateSession = useCallback(async (sessionId: string) => {
        const originNamespace = namespaceRef.current;
        const targetCanvas = activeCanvasRef.current;
        const run = runFor(targetCanvas);
        if (run.streaming || run.sessionBusy) return;
        run.sessionBusy = true;
        ++run.historyRequest;
        rerenderIfActive(targetCanvas);
        try {
            const activated = await activateAssistantSession(targetCanvas, sessionId);
            if (!activated || !isLiveRun(originNamespace, targetCanvas, run)) return;
            // 切换对话：待确认的审批属于旧对话，不再弹窗。
            setApprovalQueue([]);
            // 激活成功但读取失败时阻止把旧显示当作新对话继续发送。
            run.historyLoaded = false;
            run.plan = null;
            if (await loadHistory(targetCanvas, activated) && isLiveRun(originNamespace, targetCanvas, run)) {
                run.recovery = null;
                run.turnStatus = {};
                run.reasoning = [];
                run.reasoningOpen = {};
                run.error = null;
                run.lastSent = null;
                run.pendingUserText = null;
                run.pendingContinuationId = null;
            }
        } catch {
            if (isLiveRun(originNamespace, targetCanvas, run)) run.error = "没能切换对话，当前对话仍然保留。请重试。";
        } finally {
            run.sessionBusy = false;
            if (isLiveRun(originNamespace, targetCanvas, run)) rerenderIfActive(targetCanvas);
        }
    }, [isLiveRun, loadHistory, rerenderIfActive, runFor, namespaceRef, activeCanvasRef, setApprovalQueue]);

    const deleteSession = useCallback(async (sessionId: string) => {
        const originNamespace = namespaceRef.current;
        const targetCanvas = activeCanvasRef.current;
        const run = runFor(targetCanvas);
        if (run.streaming || run.sessionBusy || !sessionId) return false;
        run.sessionBusy = true;
        ++run.historyRequest;
        rerenderIfActive(targetCanvas);
        try {
            const result = await deleteAssistantSession(targetCanvas, sessionId);
            if (!isLiveRun(originNamespace, targetCanvas, run)) return false;
            run.sessions = run.sessions.filter((item) => item.sessionId !== sessionId);
            if (run.sessionId === sessionId) {
                const nextSessionId = result?.currentSessionId ?? run.sessions[0]?.sessionId ?? null;
                run.sessionId = nextSessionId;
                // 被删掉的对话里的待确认提案不再弹窗。
                setApprovalQueue([]);
                run.recovery = null;
                run.turns = [];
                run.reasoning = [];
                run.reasoningOpen = {};
                run.plan = null;
                run.error = null;
                run.pendingUserText = null;
                run.pendingContinuationId = null;
                run.pendingQuestion = null;
                run.pendingConfirm = null;
                run.lastSent = null;
                run.turnStatus = {};
                if (nextSessionId) {
                    run.historyLoaded = false;
                    await loadHistory(targetCanvas, nextSessionId);
                } else {
                    run.historyLoaded = true;
                    run.historyError = null;
                }
            }
            return true;
        } catch {
            if (isLiveRun(originNamespace, targetCanvas, run)) run.error = "没能删除对话，当前对话仍然保留。请重试。";
            return false;
        } finally {
            run.sessionBusy = false;
            if (isLiveRun(originNamespace, targetCanvas, run)) rerenderIfActive(targetCanvas);
        }
    }, [isLiveRun, loadHistory, rerenderIfActive, runFor, namespaceRef, activeCanvasRef, setApprovalQueue]);

    return { startNewSession, activateSession, deleteSession };
}
