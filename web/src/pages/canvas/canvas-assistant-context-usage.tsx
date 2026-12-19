import { Button, Popconfirm, Popover } from "antd";
import { useCallback, useEffect, useState } from "react";

import { compressAssistantMemory, getAssistantMemory, type AssistantContextUsageCategory, type AssistantMemoryStatus } from "@/services/api/assistant-memory";

type Props = {
    canvasId: string;
    sessionId: string | null;
    agentId?: string;
    /** 回合数 / 流式状态变化时刷新，保证用量与当前上下文一致。 */
    refreshKey?: string | number;
    /** 助手正在处理时不能压缩。 */
    disabled?: boolean;
};

/** 分类文案与配色：颜色复用既有节点语义色板，明暗主题都有真实色值。 */
const CATEGORY_META: Record<string, { label: string; color: string }> = {
    summary: { label: "压缩摘要", color: "var(--palette-node-script)" },
    user: { label: "你的消息", color: "var(--palette-node-audio)" },
    assistant: { label: "助手回复", color: "var(--palette-node-image)" },
    tool: { label: "工具结果", color: "var(--palette-node-frame)" },
    plan: { label: "计划", color: "var(--palette-node-skill)" },
    tools: { label: "工具定义", color: "var(--palette-node-config)" },
    other: { label: "其他", color: "var(--palette-node-text)" },
};

/** 环形图标的周长（半径 6），用来按占用比例画弧。 */
const RING_LENGTH = 2 * Math.PI * 6;

export function formatContextTokens(tokens: number) {
    if (!Number.isFinite(tokens) || tokens <= 0) return "0";
    if (tokens < 1000) return String(Math.round(tokens));
    return `${(tokens / 1000).toFixed(tokens >= 100000 ? 0 : 1)}k`;
}

/** 上下文窗口占用百分比；窗口未声明（0）时返回 0，界面不伪造百分比。 */
export function contextUsagePercent(total: number, contextWindow: number) {
    if (!Number.isFinite(total) || !Number.isFinite(contextWindow) || contextWindow <= 0 || total <= 0) return 0;
    return Math.min(100, Math.round((total / contextWindow) * 1000) / 10);
}

function categoryMeta(key: string) {
    return CATEGORY_META[key] ?? { label: "其他", color: "var(--palette-node-text)" };
}

/**
 * 输入框底部模型旁的上下文用量入口：环形小图标，点开看窗口占用、分类占比，并可手动压缩。
 *
 * 数据来自 `/api/assistant/memory` 的 usage（估算 token，与后端同口径）与 contextWindow；
 * 窗口未声明（0）时只显示已用量，不伪造百分比。
 */
export function CanvasAssistantContextUsage({ canvasId, sessionId, agentId, refreshKey, disabled }: Props) {
    const [open, setOpen] = useState(false);
    const [status, setStatus] = useState<AssistantMemoryStatus | null>(null);
    const [loading, setLoading] = useState(false);
    const [compressing, setCompressing] = useState(false);
    const [error, setError] = useState("");
    const [notice, setNotice] = useState("");
    const activeSessionId = sessionId ?? "";

    const refresh = useCallback(async () => {
        if (!activeSessionId) {
            setStatus(null);
            return;
        }
        setLoading(true);
        try {
            setStatus(await getAssistantMemory(canvasId, activeSessionId, agentId));
            setError("");
        } catch (readError) {
            setError(readError instanceof Error ? readError.message : "读取上下文用量失败");
        } finally {
            setLoading(false);
        }
    }, [canvasId, activeSessionId, agentId]);

    useEffect(() => {
        void refresh();
    }, [refresh, refreshKey]);

    const compress = async () => {
        setCompressing(true);
        setNotice("");
        setError("");
        try {
            const result = await compressAssistantMemory(canvasId, activeSessionId, agentId);
            setNotice(result.compressed
                ? `已压缩：${result.before.messageCount} → ${result.after.messageCount} 条`
                : "上下文还不够长，未压缩");
            await refresh();
        } catch (compressError) {
            setError(compressError instanceof Error ? compressError.message : "压缩没有完成");
        } finally {
            setCompressing(false);
        }
    };

    const usage = status?.usage;
    const categories: AssistantContextUsageCategory[] = usage?.categories ?? [];
    const total = usage?.total ?? 0;
    const contextWindow = status?.contextWindow ?? 0;
    const hasWindow = contextWindow > 0;
    const percent = contextUsagePercent(total, contextWindow);
    const usedRatio = hasWindow ? Math.min(1, total / contextWindow) : 0;
    const parked = (status?.parkedToolCalls ?? 0) > 0;

    const trigger = (
        <button
            type="button"
            className="canvas-assistant-usage-trigger"
            aria-label={hasWindow ? `上下文用量 ${percent}%` : "上下文用量"}
            aria-expanded={open}
        >
            <svg viewBox="0 0 16 16" width={16} height={16} aria-hidden="true">
                <circle cx="8" cy="8" r="6" className="canvas-assistant-usage-ring-track" />
                {hasWindow ? (
                    <circle
                        cx="8"
                        cy="8"
                        r="6"
                        className="canvas-assistant-usage-ring-value"
                        strokeDasharray={`${usedRatio * RING_LENGTH} ${RING_LENGTH}`}
                        transform="rotate(-90 8 8)"
                    />
                ) : null}
                <circle cx="8" cy="8" r="2" className="canvas-assistant-usage-ring-dot" />
            </svg>
        </button>
    );

    const panel = (
        <div className="canvas-assistant-usage-panel" aria-label="上下文用量">
            <div className="canvas-assistant-usage-head">
                <span>上下文窗口</span>
                <span>{hasWindow ? `${percent}%` : "未知"}</span>
            </div>
            {loading && !status ? <p className="canvas-assistant-meta">正在读取上下文用量…</p> : null}
            {error ? <p className="canvas-assistant-meta" role="status">{error}</p> : null}
            {status && !loading && !categories.length ? <p className="canvas-assistant-meta">当前会话还没有上下文。</p> : null}
            {categories.length ? (
                <>
                    <div className="canvas-assistant-usage-bar" role="img" aria-label={`已用 ${formatContextTokens(total)} token${hasWindow ? `，占上下文窗口 ${percent}%` : ""}`}>
                        {categories.map((category) => (
                            <span
                                key={category.key}
                                className="canvas-assistant-usage-segment"
                                style={{ flexGrow: category.tokens, flexBasis: 0, background: categoryMeta(category.key).color }}
                                title={`${categoryMeta(category.key).label} · ${formatContextTokens(category.tokens)} token`}
                            />
                        ))}
                        {hasWindow && usedRatio < 1 ? <span className="canvas-assistant-usage-free" style={{ flexGrow: contextWindow - total, flexBasis: 0 }} /> : null}
                    </div>
                    <ul className="canvas-assistant-usage-legend">
                        {categories.map((category) => (
                            <li key={category.key}>
                                <span className="canvas-assistant-usage-dot" style={{ background: categoryMeta(category.key).color }} aria-hidden="true" />
                                <span className="canvas-assistant-usage-name">{categoryMeta(category.key).label}</span>
                                <span className="canvas-assistant-usage-value" title={`${formatContextTokens(category.tokens)} token`}>
                                    {total ? Math.round((category.tokens / total) * 100) : 0}%
                                </span>
                            </li>
                        ))}
                    </ul>
                </>
            ) : null}
            <div className="canvas-assistant-usage-foot">
                <span className="canvas-assistant-meta">
                    {hasWindow
                        ? `已用 ${formatContextTokens(total)} / ${formatContextTokens(contextWindow)} token`
                        : `已用 ${formatContextTokens(total)} token`}
                </span>
                <Popconfirm
                    title="压缩上下文"
                    description="把较早的对话压成一段摘要，保留最近的上下文。会调用一次模型。"
                    okText="压缩"
                    cancelText="取消"
                    okButtonProps={{ autoInsertSpace: false }}
                    cancelButtonProps={{ autoInsertSpace: false }}
                    onConfirm={() => void compress()}
                >
                    <Button size="small" autoInsertSpace={false} loading={compressing} disabled={disabled || parked || !status?.hasMemory}>压缩</Button>
                </Popconfirm>
            </div>
            {parked ? <p className="canvas-assistant-meta">正在等待工具结果，暂时不能压缩。</p> : null}
            {notice ? <p className="canvas-assistant-meta" role="status">{notice}</p> : null}
        </div>
    );

    return (
        <Popover
            trigger="click"
            open={open}
            onOpenChange={setOpen}
            placement="topLeft"
            arrow={false}
            content={panel}
            overlayClassName="canvas-assistant-usage-popover"
        >
            {trigger}
        </Popover>
    );
}
