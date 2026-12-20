import { App, Button, Select, Tag } from "antd";
import { Check, ChevronLeft, ChevronRight, ChevronsUpDown, Pencil } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";

import type { AgentTurnEnd } from "@/services/api/agent-assistant";
import {
    streamAgentAnswer,
    type AssistantQuestion,
    type AssistantQuestionAnswer,
    type AssistantQuestionRequest,
} from "@/services/api/agent-assistant-question";
import { emitAssistantConfirm } from "./canvas-assistant-confirm";
import "./canvas-assistant-question.css";

/**
 * AskUser 问询卡片：模型停泊等用户回答，提交后走 /assistant/answer 续跑同一回复。
 *
 * 流内 `question` 事件与历史里的停泊问询都汇到这里；用按 canvasId 分桶的事件总线接收流事件，
 * 避免继续膨胀 use-canvas-assistant。
 */
type Listener = (request: AssistantQuestionRequest) => void;
const listeners = new Map<string, Set<Listener>>();

export function emitAssistantQuestion(canvasId: string, request: AssistantQuestionRequest) {
    const bucket = listeners.get(canvasId);
    if (!bucket) return;
    for (const listener of bucket) listener(request);
}

export function subscribeAssistantQuestion(canvasId: string, listener: Listener) {
    const bucket = listeners.get(canvasId) ?? new Set<Listener>();
    bucket.add(listener);
    listeners.set(canvasId, bucket);
    return () => {
        bucket.delete(listener);
        if (!bucket.size) listeners.delete(canvasId);
    };
}

function signatureOf(request: AssistantQuestionRequest | null | undefined) {
    if (!request?.questions?.length) return "";
    return `${request.requestId || ""}:${request.questions.map((question) => question.question).join("|")}`;
}

function isRecommended(option: { label: string; description?: string }) {
    return /recommended|（推荐）|\(推荐\)|^推荐|推荐[:：]/i.test(`${option.label} ${option.description || ""}`);
}

type Props = {
    canvasId: string;
    sessionId: string | null;
    agentId?: string;
    /** 流结算后回调：附带流内终态（未收到 turn_end 时为 null），供宿主立即对齐停泊状态。 */
    onSettled?: (end?: AgentTurnEnd | null) => void;
    /** 会话里仍停泊的待回答问询（刷新或切回画布后重新展示）；变回空即表示已结算。 */
    pending?: AssistantQuestionRequest | null;
};

type DraftAnswer = { selected: string[]; other: string };

export function CanvasAssistantQuestionCard({ canvasId, sessionId, agentId, onSettled, pending }: Props) {
    const { message } = App.useApp();
    const [request, setRequest] = useState<AssistantQuestionRequest | null>(null);
    const [index, setIndex] = useState(0);
    const [answers, setAnswers] = useState<Record<string, DraftAnswer>>({});
    const [expanded, setExpanded] = useState(false);
    const [collapsed, setCollapsed] = useState(false);
    const [submitting, setSubmitting] = useState(false);
    const [activeOption, setActiveOption] = useState(-1);
    const containerRef = useRef<HTMLDivElement | null>(null);
    const requestRef = useRef<AssistantQuestionRequest | null>(null);
    requestRef.current = request;

    const accept = useCallback((incoming: AssistantQuestionRequest) => {
        if (!incoming?.questions?.length) return;
        const current = requestRef.current;
        if (current && signatureOf(incoming) === signatureOf(current)) return;
        const initial: Record<string, DraftAnswer> = {};
        for (const question of incoming.questions) initial[question.question] = { selected: [], other: "" };
        setAnswers(initial);
        setIndex(0);
        setExpanded(false);
        setCollapsed(false);
        setActiveOption(-1);
        setRequest(incoming);
        window.setTimeout(() => containerRef.current?.focus(), 0);
    }, []);

    useEffect(() => subscribeAssistantQuestion(canvasId, accept), [canvasId, accept]);

    const pendingSignatureRef = useRef("");
    useEffect(() => {
        const signature = signatureOf(pending);
        if (signature) {
            pendingSignatureRef.current = signature;
            accept(pending!);
            return;
        }
        // 停泊已结算：只收起与它同源的卡片，别把流里刚送来的新问询一起清掉。
        if (pendingSignatureRef.current && signatureOf(requestRef.current) === pendingSignatureRef.current) {
            setRequest(null);
        }
        pendingSignatureRef.current = "";
    }, [pending, accept]);

    const questions = request?.questions ?? [];
    const question: AssistantQuestion | undefined = questions[index];
    const answerOf = (item: AssistantQuestion): DraftAnswer => answers[item.question] ?? { selected: [], other: "" };

    const updateAnswer = (item: AssistantQuestion, next: DraftAnswer) => {
        setAnswers((current) => ({ ...current, [item.question]: next }));
    };

    const chooseOption = (item: AssistantQuestion, label: string) => {
        const current = answerOf(item);
        if (item.multi_select) {
            const selected = current.selected.includes(label)
                ? current.selected.filter((value) => value !== label)
                : [...current.selected, label];
            updateAnswer(item, { selected, other: current.other });
        } else {
            const selected = current.selected.includes(label) && !current.other ? [] : [label];
            updateAnswer(item, { selected, other: "" });
        }
    };

    const settle = async (payload: AssistantQuestionAnswer[], cancel: boolean) => {
        const current = requestRef.current;
        if (!current || !sessionId || submitting) return;
        setSubmitting(true);
        let settled: AgentTurnEnd | null = null;
        try {
            await streamAgentAnswer(canvasId, sessionId, payload, {
                onRequireConfirm: (incoming) => emitAssistantConfirm(canvasId, incoming),
                onQuestion: (incoming) => emitAssistantQuestion(canvasId, incoming),
                onTurnEnd: (end) => { settled = end; },
            }, { agentId: current.agentId || agentId, replyId: current.requestId, cancel });
            if (cancel) message.info("已取消提问，助手会总结当前状态");
            else message.success("已回答，助手继续执行");
            setRequest((value) => (value === current ? null : value));
        } catch (error) {
            message.error(error instanceof Error ? error.message : "回答没有送达，请重试");
        } finally {
            setSubmitting(false);
            onSettled?.(settled);
        }
    };

    const submit = async (responses = answers) => {
        const current = requestRef.current;
        if (!current) return;
        const payload: AssistantQuestionAnswer[] = current.questions.map((item) => {
            const draft = responses[item.question] ?? { selected: [], other: "" };
            return { question: item.question, selected: draft.selected, other: draft.other.trim() || null };
        });
        await settle(payload, false);
    };

    const submitWithCurrent = (item: AssistantQuestion, draft: DraftAnswer) => {
        const next = { ...answers, [item.question]: draft };
        setAnswers(next);
        if (index < questions.length - 1) {
            setIndex(index + 1);
            setActiveOption(-1);
            return;
        }
        void submit(next);
    };

    if (!request || !question) return null;
    const current = answerOf(question);
    const hasAnswer = current.selected.length > 0 || Boolean(current.other.trim());

    const handleKeyDown = (event: React.KeyboardEvent<HTMLDivElement>) => {
        const target = event.target as HTMLElement | null;
        if (target && (target.tagName === "INPUT" || target.tagName === "TEXTAREA" || target.isContentEditable)) {
            if (event.key === "Escape") { event.preventDefault(); setCollapsed(true); }
            return;
        }
        if (collapsed) return;
        if (event.key === "Escape") {
            event.preventDefault();
            setCollapsed(true);
            return;
        }
        if (event.key === "ArrowDown") {
            event.preventDefault();
            setActiveOption((value) => (value + 1) % question.options.length);
            return;
        }
        if (event.key === "ArrowUp") {
            event.preventDefault();
            setActiveOption((value) => (value <= 0 ? question.options.length - 1 : value - 1));
            return;
        }
        if (/^[1-4]$/.test(event.key)) {
            const option = question.options[Number(event.key) - 1];
            if (option) {
                event.preventDefault();
                setActiveOption(Number(event.key) - 1);
                chooseOption(question, option.label);
            }
            return;
        }
        if (event.key === "Enter") {
            event.preventDefault();
            if (question.multi_select && activeOption >= 0 && activeOption < question.options.length
                && !current.selected.includes(question.options[activeOption].label)) {
                chooseOption(question, question.options[activeOption].label);
                return;
            }
            submitWithCurrent(question, current);
        }
    };

    return (
        <div
            ref={containerRef}
            tabIndex={0}
            className="canvas-assistant-card canvas-assistant-question"
            role="dialog"
            aria-label={question.question}
            onKeyDown={handleKeyDown}
        >
            <div className="canvas-assistant-question-head">
                <div className="canvas-assistant-question-heading">
                    {request.participant === "member" && request.agentName ? (
                        <span className="canvas-assistant-meta">成员「{request.agentName}」想确认</span>
                    ) : null}
                    {question.header ? <Tag>{question.header}</Tag> : null}
                    <button type="button" className="canvas-assistant-question-title" onClick={() => setCollapsed((value) => !value)}>
                        {question.question}
                    </button>
                </div>
                <div className="canvas-assistant-question-tools">
                    {questions.length > 1 ? (
                        <div className="canvas-assistant-question-pager" aria-label="问题翻页">
                            <Button size="small" type="text" aria-label="上一个问题" disabled={index <= 0}
                                icon={<ChevronLeft className="size-3" />} onClick={() => setIndex((value) => Math.max(0, value - 1))} />
                            <span>{index + 1}/{questions.length}</span>
                            <Button size="small" type="text" aria-label="下一个问题" disabled={index >= questions.length - 1}
                                icon={<ChevronRight className="size-3" />} onClick={() => setIndex((value) => Math.min(questions.length - 1, value + 1))} />
                        </div>
                    ) : null}
                    <Button size="small" type="text" aria-label={expanded ? "收起详情" : "展开详情"}
                        icon={<ChevronsUpDown className="size-3" />} onClick={() => setExpanded((value) => !value)} />
                </div>
            </div>
            {collapsed ? (
                <p className="canvas-assistant-meta">已收起，点击问题标题重新展开。</p>
            ) : (
                <>
                    {question.context || expanded ? (
                        <div className="canvas-assistant-question-context">
                            {question.context ? <p>{question.context}</p> : null}
                            {expanded && request.agentName ? <p className="canvas-assistant-meta">来自：{request.agentName}</p> : null}
                        </div>
                    ) : null}
                    <ol className="canvas-assistant-question-options">
                        {question.options.map((option, optionIndex) => {
                            const selected = current.selected.includes(option.label);
                            return (
                                <li key={option.label}>
                                    <button
                                        type="button"
                                        className={`canvas-assistant-question-option ${selected ? "is-selected" : ""} ${activeOption === optionIndex ? "is-active" : ""}`}
                                        aria-pressed={selected}
                                        onClick={() => chooseOption(question, option.label)}
                                        onMouseEnter={() => setActiveOption(optionIndex)}
                                    >
                                        <span className="canvas-assistant-question-index" aria-hidden="true">
                                            {selected ? <Check className="size-3" /> : optionIndex + 1}
                                        </span>
                                        <span className="canvas-assistant-question-option-copy">
                                            <span className="canvas-assistant-question-option-label">
                                                {option.label}
                                                {isRecommended(option) ? <Tag color="gold">推荐</Tag> : null}
                                            </span>
                                            {option.description ? <span className="canvas-assistant-meta">{option.description}</span> : null}
                                            {option.preview ? <pre className="canvas-assistant-question-preview">{option.preview}</pre> : null}
                                        </span>
                                    </button>
                                </li>
                            );
                        })}
                    </ol>
                    <div className="canvas-assistant-question-footer">
                        <label className="canvas-assistant-question-other">
                            <Pencil className="size-3" aria-hidden="true" />
                            <input
                                value={current.other}
                                placeholder="输入其他答案"
                                aria-label="输入其他答案"
                                onChange={(event) => updateAnswer(question, { selected: [], other: event.target.value })}
                                onKeyDown={(event) => {
                                    if (event.key === "Enter" && !event.nativeEvent.isComposing) {
                                        event.preventDefault();
                                        submitWithCurrent(question, current);
                                    }
                                }}
                            />
                        </label>
                        <Select
                            size="small"
                            variant="borderless"
                            aria-label="回答偏好"
                            value={hasAnswer ? "custom" : "none"}
                            options={[{ value: "none", label: "无偏好" }, { value: "custom", label: "已选择" }]}
                            onChange={(value) => {
                                if (value === "none") updateAnswer(question, { selected: [], other: "" });
                            }}
                        />
                    </div>
                    <div className="canvas-assistant-card-actions">
                        <span className="canvas-assistant-meta">
                            {question.multi_select ? "可多选 · " : ""}未选择时将按「无偏好」交给助手决定
                        </span>
                        <div className="canvas-assistant-question-buttons">
                            <Button size="small" type="text" disabled={submitting} onClick={() => void settle([], true)}>取消提问</Button>
                            <Button size="small" type="primary" loading={submitting} disabled={submitting}
                                onClick={() => submitWithCurrent(question, current)}>
                                {index < questions.length - 1 ? "下一题" : "提交回答"}
                            </Button>
                        </div>
                    </div>
                </>
            )}
        </div>
    );
}
