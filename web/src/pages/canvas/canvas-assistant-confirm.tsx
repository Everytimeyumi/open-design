import { App, Button } from "antd";
import { useEffect, useRef, useState } from "react";

import { streamAgentConfirm, type AgentTurnEnd, type AssistantConfirmRequest } from "@/services/api/agent-assistant";
import { emitAssistantQuestion } from "./canvas-assistant-question";

/**
 * 写操作确认：后端在写类工具前停泊并推 `require_confirm`，界面必须给出「允许 / 拒绝」，
 * 否则该回复会一直停泊（与外部提交停泊同型的死锁）。
 *
 * 确认卡片直接内嵌在对话框里（不使用 Modal）：全屏遮罩会挡住画布，用户无法对照
 * 助手要改的内容做判断。
 *
 * 用一条按 canvasId 分桶的事件总线把流事件送到卡片，避免继续膨胀 use-canvas-assistant。
 */
type Listener = (request: AssistantConfirmRequest) => void;

const listeners = new Map<string, Set<Listener>>();

export function emitAssistantConfirm(canvasId: string, request: AssistantConfirmRequest) {
    const bucket = listeners.get(canvasId);
    if (!bucket) return;
    for (const listener of bucket) listener(request);
}

export function subscribeAssistantConfirm(canvasId: string, listener: Listener) {
    const bucket = listeners.get(canvasId) ?? new Set<Listener>();
    bucket.add(listener);
    listeners.set(canvasId, bucket);
    return () => {
        bucket.delete(listener);
        if (!bucket.size) listeners.delete(canvasId);
    };
}

type Props = {
    canvasId: string;
    sessionId: string | null;
    agentId?: string;
    /** 流结算后回调：附带流内终态（未收到 turn_end 时为 null），供宿主立即对齐停泊状态。 */
    onSettled?: (end?: AgentTurnEnd | null) => void;
    /** 会话里仍停泊的写操作确认（刷新或切回会话后恢复）；变回空即表示已结算。 */
    pending?: AssistantConfirmRequest | null;
};

function confirmSignature(request: AssistantConfirmRequest | null | undefined) {
    if (!request?.toolCalls?.length) return "";
    return `${request.replyId || ""}:${request.toolCalls.map((call) => `${call.id}:${call.name}`).join("|")}`;
}

export function CanvasAssistantConfirmDialog({ canvasId, sessionId, agentId, onSettled, pending }: Props) {
    const { message } = App.useApp();
    const [request, setRequest] = useState<AssistantConfirmRequest | null>(null);
    const [submitting, setSubmitting] = useState(false);
    const requestRef = useRef<AssistantConfirmRequest | null>(null);
    requestRef.current = request;

    useEffect(() => subscribeAssistantConfirm(canvasId, (incoming) => setRequest(incoming)), [canvasId]);

    const pendingSignatureRef = useRef("");
    useEffect(() => {
        const signature = confirmSignature(pending);
        if (signature) {
            pendingSignatureRef.current = signature;
            setRequest(pending!);
            return;
        }
        if (pendingSignatureRef.current && confirmSignature(requestRef.current) === pendingSignatureRef.current) {
            setRequest(null);
        }
        pendingSignatureRef.current = "";
    }, [pending]);

    const decide = async (confirmed: boolean) => {
        const current = request;
        if (!current || !sessionId) return;
        setSubmitting(true);
        let settled: AgentTurnEnd | null = null;
        try {
            await streamAgentConfirm(
                canvasId,
                sessionId,
                current.toolCalls.map((call) => ({ id: call.id, confirmed })),
                {
                    onRequireConfirm: (incoming) => setRequest(incoming),
                    onQuestion: (incoming) => emitAssistantQuestion(canvasId, incoming),
                    onTurnEnd: (end) => { settled = end; },
                },
                { agentId },
            );
            message.success(confirmed ? "已允许，助手继续执行" : "已拒绝，助手会换一种做法");
            setRequest((value) => (value === current ? null : value));
        } catch (error) {
            message.error(error instanceof Error ? error.message : "确认没有送达");
        } finally {
            setSubmitting(false);
            onSettled?.(settled);
        }
    };

    if (!request) return null;

    return (
        <div className="canvas-assistant-card canvas-assistant-confirm" role="alertdialog" aria-label="助手要修改内容，需要你确认">
            <p className="canvas-assistant-confirm-title">助手要修改内容，需要你确认</p>
            <ul className="canvas-assistant-confirm-list">
                {request.toolCalls.map((call) => (
                    <li key={call.id}>
                        <strong>{call.name}</strong>
                        {call.input ? <pre>{call.input}</pre> : null}
                    </li>
                ))}
            </ul>
            <p className="canvas-assistant-meta">拒绝后助手不会执行这次写入，会重新规划。</p>
            <div className="canvas-assistant-card-actions">
                <Button size="small" danger loading={submitting} onClick={() => void decide(false)}>拒绝</Button>
                <Button size="small" type="primary" loading={submitting} onClick={() => void decide(true)}>允许</Button>
            </div>
        </div>
    );
}
