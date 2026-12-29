import { apiBaseURL } from "./request";
import {
    AGENT_STREAM_INCOMPLETE_MESSAGE,
    AgentTurnFailedError,
    AgentChatNotAdmittedError,
    AgentStreamDetachedError,
    agentAssistantFailureText,
    ensureAgentUiSession,
    isCurrentAgentUiSessionToken,
    readAgentTurnStream,
    resetAgentUiSession,
    type StreamHandlers,
} from "./agent-assistant";

/** AskUser 问询：模型停泊等用户回答，答案经 /assistant/answer 回灌后继续同一回复。 */
export type AssistantQuestionOption = { label: string; description?: string; preview?: string | null };
export type AssistantQuestion = { question: string; header?: string; context?: string | null; options: AssistantQuestionOption[]; multi_select?: boolean };
export type AssistantQuestionAnswer = { question: string; selected: string[]; other?: string | null };
export type AssistantQuestionRequest = {
    /** 要续跑的 replyId；缺省时由后端按会话里唯一的停泊回复决定。 */
    requestId?: string;
    toolCallId?: string;
    questions: AssistantQuestion[];
    participant?: "leader" | "member";
    /** 持有停泊状态的助手：答案必须发回它，否则后端找不到待回答的调用。 */
    agentId?: string;
    agentName?: string;
};

/**
 * 把用户对 AskUser 问询的回答（或取消）回灌给停泊的回复（NDJSON 流，与对话同形）。
 *
 * 答案必须按停泊时的原文逐题回传，后端逐项比对；agentId 必须是持有停泊状态的助手，
 * 否则后端找不到待回答的调用。
 */
export async function streamAgentAnswer(
    canvasId: string,
    sessionId: string,
    answers: AssistantQuestionAnswer[],
    handlers: StreamHandlers,
    options: { agentId?: string; replyId?: string; signal?: AbortSignal; cancel?: boolean } = {},
): Promise<void> {
    return resumeTurn("answer", canvasId, sessionId, { answers, ...(options.cancel ? { cancel: true } : {}) }, handlers, options);
}

/**
 * 把用户对写操作的允许/拒绝回灌给停泊的回复（NDJSON 流，与对话同形）。
 *
 * 必须见到 turn_end 才算结算；decisions 必须覆盖全部待确认调用，否则后端会拒绝。
 */
export async function streamAgentConfirm(
    canvasId: string,
    sessionId: string,
    decisions: { id: string; confirmed: boolean }[],
    handlers: StreamHandlers,
    options: { agentId?: string; replyId?: string; signal?: AbortSignal } = {},
): Promise<void> {
    return resumeTurn("confirm", canvasId, sessionId, { decisions }, handlers, options);
}

async function resumeTurn(
    action: "answer" | "confirm", canvasId: string, sessionId: string,
    payload: { answers: AssistantQuestionAnswer[]; cancel?: boolean } | { decisions: { id: string; confirmed: boolean }[] },
    handlers: StreamHandlers, options: { agentId?: string; replyId?: string; signal?: AbortSignal },
) {
    const token = await ensureAgentUiSession().catch(() => {
        throw new AgentChatNotAdmittedError("无法连接本地助手，本次操作尚未发送。请检查连接后重试。");
    });
    options.signal?.throwIfAborted();
    const response = await fetch(`${apiBaseURL}/assistant/${action}`, {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-Opendesign-Ui-Session": token },
        body: JSON.stringify({
            canvasId,
            sessionId,
            ...payload,
            ...(options.agentId ? { agentId: options.agentId } : {}),
            ...(options.replyId ? { replyId: options.replyId } : {}),
        }),
        signal: options.signal,
    });
    if (!response.ok || !response.body) {
        const text = await response.text().catch(() => "");
        let reason = `http_${response.status}`;
        try { reason = JSON.parse(text)?.reason || reason; } catch { /* 非 JSON */ }
        if (response.status === 403 && isCurrentAgentUiSessionToken(token)) resetAgentUiSession();
        const Failure = response.status >= 400 && response.status < 500 && ![408, 409].includes(response.status)
            ? AgentChatNotAdmittedError : Error;
        throw new Failure(agentAssistantFailureText(reason, action === "answer" ? "回答没有送达，请再试一次" : "确认没有送达，请再试一次"));
    }
    handlers.onConnected?.();
    const result = await readAgentTurnStream(response.body, handlers, options.signal);
    if (!result.settled) throw result.detached ? new AgentStreamDetachedError(result.detached) : new Error(AGENT_STREAM_INCOMPLETE_MESSAGE);
    if (result.turnEnd?.error) throw new AgentTurnFailedError(result.turnEnd.errorReason);
}
