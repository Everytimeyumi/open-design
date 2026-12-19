import { apiBaseURL } from "./request";
import {
    AGENT_STREAM_INCOMPLETE_MESSAGE,
    AgentTurnFailedError,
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
    const token = await ensureAgentUiSession();
    options.signal?.throwIfAborted();
    const response = await fetch(`${apiBaseURL}/assistant/answer`, {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-Opendesign-Ui-Session": token },
        body: JSON.stringify({
            canvasId,
            sessionId,
            answers,
            ...(options.cancel ? { cancel: true } : {}),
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
        throw new Error(agentAssistantFailureText(reason, "回答没有送达，请再试一次"));
    }
    const result = await readAgentTurnStream(response.body, handlers, options.signal);
    if (!result.settled) throw new Error(AGENT_STREAM_INCOMPLETE_MESSAGE);
    if (result.turnEnd?.error) throw new AgentTurnFailedError(result.turnEnd.errorReason);
}
