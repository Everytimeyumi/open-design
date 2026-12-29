import { useEffect, useRef, useState } from "react";
import { AssistantReasoning } from "@/components/ai/message-reasoning";
import { getActiveUserScope } from "@/lib/user-scope";
import { AgentTurnFailedError, AgentChatNotAdmittedError, AgentStreamDetachedError, type AgentTurnEnd, type AssistantReasoningSegment, type StreamHandlers } from "@/services/api/agent-assistant";
import { AssistantActivity } from "./canvas-assistant-activity";
import { assistantLifecycleText, completedToolLabel } from "./canvas-assistant-copy";
import { ASSISTANT_LIVE_TURN_KEY } from "./canvas-assistant-recovery";
import type { CanvasAssistantController } from "./use-canvas-assistant";

type Activity = {
    label: string;
    lastEvent: number;
    history: string[];
    segments: AssistantReasoningSegment[];
    warning?: string;
    rejected?: boolean;
};
export type ResumeAction = (label: string, send: (handlers: StreamHandlers, signal: AbortSignal) => Promise<void>,
    clear: () => void) => Promise<void>;

/** 问询和权限决定只提交一次。中断时只重新读取历史，不重复发送答案或写操作。 */
export function useAssistantResume(assistant: CanvasAssistantController, series: boolean) {
    const scope = JSON.stringify([getActiveUserScope(), assistant.canvasId, assistant.sessionId]);
    const current = useRef<AbortController | null>(null);
    const [state, update] = useState<Activity>();
    useEffect(() => {
        update(undefined);
        return () => {
            current.current?.abort();
            current.current = null;
        };
    }, [scope]);

    const check = async () => {
        current.current?.abort();
        const controller = new AbortController();
        current.current = controller;
        update({ label: "正在核对对话记录…", lastEvent: Date.now(), history: [], segments: [] });
        const ok = await assistant.reloadHistory().catch(() => false);
        if (controller.signal.aborted) return;
        current.current = null;
        update(ok ? undefined : { label: "", history: [], segments: [], lastEvent: Date.now(),
            warning: "暂时无法核对结果，请检查连接后再试。没有重新提交。" });
    };

    const submit: ResumeAction = async (label, send, clear) => {
        if (current.current || (state && !state.rejected)) return;
        const controller = new AbortController();
        const { signal } = controller;
        current.current = controller;
        let activity: Activity = { label, history: [], lastEvent: Date.now(), segments: [] };
        update(activity);
        function report(label: string, patch: Partial<Activity> = {}) {
            if (signal.aborted) return;
            activity = { ...activity, ...patch, label, lastEvent: Date.now() };
            update(activity);
        }
        const members = new Map<string, string>();
        const writing = () => report("正在撰写回复…");
        const received: Partial<Pick<AgentTurnEnd, "pendingQuestion" | "pendingConfirm">> & { end?: AgentTurnEnd } = {};
        try {
            await send({
                onConnected: () => report("已连接，等待助手响应…"),
                onSession: () => report("助手已响应，正在继续处理…"),
                onText: writing,
                onDelta: writing,
                onPlan: () => report("正在更新创作计划…"),
                onReasoning: segments => report(segments.at(-1)?.status === "streaming" ? "正在思考…" : "正在整理下一步…", { segments }),
                onLifecycle: event => {
                    const completed = completedToolLabel(event);
                    report(assistantLifecycleText(event) || (event.phase === "tool" ? "正在执行操作…" : "正在继续处理…"),
                        completed ? { history: [...activity.history, completed] } : {});
                },
                onDelegation: e => {
                    const name = e.memberName || "团队成员";
                    if (e.phase === "start") members.set(e.delegationId, name);
                    else members.delete(e.delegationId);
                    const running = members.size > 1 ? `${members.size} 位成员正在协作…` : `${members.values().next().value || name}正在处理…`;
                    const completed = e.phase === "end" && e.status === "completed";
                    report(members.size ? running : completed ? "正在汇总成员结果…" : "成员未完成，正在核对进度…",
                        completed ? { history: [...activity.history, name + "已返回结果"] } : {});
                },
                onQuestion: value => { received.pendingQuestion = value; report("正在准备下一组问题…"); },
                onRequireConfirm: value => { received.pendingConfirm = value; report("正在准备操作确认…"); },
                onTurnEnd: end => { received.end = end; },
            }, signal);
        } catch (error) {
            if (signal.aborted) return;
            // 回答不匹配也可能由 HTTP 200 流中的失败终态返回，保留用户输入。
            const mismatch = error instanceof AgentTurnFailedError &&
                (error.reason === "question_mismatch" || error.reason === "answer_mismatch");
            if (mismatch || !(error instanceof AgentTurnFailedError)) {
                const rejected = mismatch || error instanceof AgentChatNotAdmittedError;
                const warning = rejected ? error.message : error instanceof AgentStreamDetachedError
                    ? "进度连接中断，任务可能仍在执行。请核对最新状态。"
                    : "连接中断，尚未确认执行结果。请先核对最新状态，避免重复提交。";
                report("", { rejected, warning, segments: activity.segments.map(s => ({ ...s, status: "done" })) });
                current.current = null;
                return;
            }
        }
        if (signal.aborted) return;
        const end = received.end;
        if (end) {
            clear();
            update(undefined);
            current.current = null;
            await assistant.applyStreamSettlement({
                pendingQuestion: received.pendingQuestion,
                pendingConfirm: received.pendingConfirm,
                ...end,
                reasoning: end.reasoning ?? activity.segments.map(s => ({ ...s, status: "done" })),
            });
        } else {
            current.current = null;
            report("", { warning: "未收到完整回执，请核对最新状态。" });
        }
    };
    const panel = state && <div className="canvas-resume-activity">
        <AssistantReasoning segments={state.segments} open={assistant.reasoningOpen[ASSISTANT_LIVE_TURN_KEY] === true}
            onOpenChange={open => assistant.setReasoningOpen(ASSISTANT_LIVE_TURN_KEY, open)} />
        <AssistantActivity {...state} series={series} onCheck={() => void check()} />
    </div>;
    return { submit, panel, blocked: !!state && !state.rejected };
}
