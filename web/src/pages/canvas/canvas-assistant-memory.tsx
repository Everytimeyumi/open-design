import { App, Button, Popconfirm, Tag } from "antd";
import { useCallback, useEffect, useState } from "react";

import {
    clearAssistantMemory,
    clearLongTermMemory,
    compressAssistantMemory,
    getAssistantMemory,
    getLongTermMemory,
    getLongTermMemoryFile,
    type AssistantMemoryStatus,
    type LongTermMemoryFileContent,
    type LongTermMemoryStatus,
} from "@/services/api/assistant-memory";

type Props = {
    canvasId: string;
    sessionId: string | null;
    agentId?: string;
    /** 记忆被清掉/压缩后，历史回合仍要重新读取。 */
    onChanged?: () => void;
    disabled?: boolean;
};

const MEMORY_TYPE_TEXT: Record<string, string> = {
    user: "用户",
    feedback: "反馈",
    project: "项目",
    reference: "参考",
};

/**
 * 助手记忆面板：短期记忆（上下文条数 / 估算 token / 压缩摘要 / 计划）+ 长期记忆文件。
 *
 * 清除与压缩都是破坏性操作，必须二次确认；停泊中后端会拒绝（memory_busy）。
 */
export function CanvasAssistantMemoryPanel({ canvasId, sessionId, agentId, onChanged, disabled }: Props) {
    const { message } = App.useApp();
    const [open, setOpen] = useState(false);
    const [status, setStatus] = useState<AssistantMemoryStatus | null>(null);
    const [longTerm, setLongTerm] = useState<LongTermMemoryStatus | null>(null);
    const [loading, setLoading] = useState(false);
    const [busy, setBusy] = useState<"" | "clear" | "compress" | "long-term-clear">("");
    const [openedPath, setOpenedPath] = useState("");
    const [fileDetail, setFileDetail] = useState<LongTermMemoryFileContent | null>(null);
    const [fileLoading, setFileLoading] = useState(false);
    const activeSessionId = sessionId ?? "";

    const refresh = useCallback(async () => {
        if (!activeSessionId) return;
        setLoading(true);
        try {
            const [memory, files] = await Promise.all([
                getAssistantMemory(canvasId, activeSessionId, agentId),
                getLongTermMemory(agentId).catch(() => null),
            ]);
            setStatus(memory);
            setLongTerm(files);
        } catch (error) {
            message.error(error instanceof Error ? error.message : "读取记忆失败");
        } finally {
            setLoading(false);
        }
    }, [canvasId, activeSessionId, agentId, message]);

    useEffect(() => {
        if (open) void refresh();
    }, [open, refresh]);

    const run = async (kind: "clear" | "compress" | "long-term-clear", action: () => Promise<string>) => {
        setBusy(kind);
        try {
            const text = await action();
            message.success(text);
            if (kind === "long-term-clear") {
                setOpenedPath("");
                setFileDetail(null);
            }
            await refresh();
            onChanged?.();
        } catch (error) {
            message.error(error instanceof Error ? error.message : "操作失败");
        } finally {
            setBusy("");
        }
    };

    const parked = (status?.parkedToolCalls ?? 0) > 0;

    /** 点开某个长期记忆文件查看正文；再点一次收起。 */
    const toggleFile = async (path: string) => {
        if (openedPath === path) {
            setOpenedPath("");
            setFileDetail(null);
            return;
        }
        setOpenedPath(path);
        setFileDetail(null);
        setFileLoading(true);
        try {
            setFileDetail(await getLongTermMemoryFile(path, agentId));
        } catch (error) {
            setOpenedPath("");
            message.error(error instanceof Error ? error.message : "读取记忆文件失败");
        } finally {
            setFileLoading(false);
        }
    };

    return (
        <details
            className="canvas-assistant-card canvas-assistant-memory"
            open={open}
            onToggle={(event) => setOpen((event.currentTarget as HTMLDetailsElement).open)}
            aria-label="助手记忆"
        >
            <summary>
                记忆{status ? ` · ${status.messageCount} 条 · ~${status.estimatedTokens} token` : ""}
            </summary>
            {loading && !status ? <p className="canvas-assistant-meta">正在读取记忆…</p> : null}
            {status ? (
                <>
                    <p className="canvas-assistant-meta">
                        {status.hasMemory ? "上下文" : "当前会话还没有记忆"}
                        {status.hasSummary ? " · 已压缩出摘要" : ""}
                        {parked ? " · 正在等待工具结果，清除与压缩已锁定" : ""}
                        {status.members?.length ? ` · 团队成员 ${status.members.length} 位` : ""}
                    </p>
                    {status.hasSummary ? (
                        <details className="canvas-assistant-memory-summary">
                            <summary>压缩摘要</summary>
                            <pre>{status.summary}</pre>
                        </details>
                    ) : null}
                    {status.members?.length ? (
                        <ul className="canvas-assistant-memory-members">
                            {status.members.map((member) => (
                                <li key={member.name}>
                                    {member.name} · {member.messageCount} 条 · ~{member.estimatedTokens} token
                                </li>
                            ))}
                        </ul>
                    ) : null}
                    <div className="canvas-assistant-card-actions">
                        <Popconfirm
                            title="压缩上下文"
                            description="把较早的对话压成一段摘要，保留最近的上下文。会调用一次模型。"
                            okText="压缩"
                            cancelText="取消"
                            onConfirm={() => void run("compress", async () => {
                                const result = await compressAssistantMemory(canvasId, activeSessionId, agentId);
                                return result.compressed
                                    ? `已压缩：${result.before.messageCount} → ${result.after.messageCount} 条`
                                    : "上下文还不够长，未压缩";
                            })}
                        >
                            <Button size="small" loading={busy === "compress"} disabled={disabled || parked || !status.hasMemory}>
                                压缩上下文
                            </Button>
                        </Popconfirm>
                        <Popconfirm
                            title="清除记忆"
                            description="清空当前会话的上下文与压缩摘要；历史回合记录与计划保留，不可撤销。"
                            okText="清除"
                            okButtonProps={{ danger: true }}
                            cancelText="取消"
                            onConfirm={() => void run("clear", async () => {
                                const result = await clearAssistantMemory(canvasId, activeSessionId, agentId);
                                return result.cleared ? "已清除当前会话的记忆" : "当前会话没有可清除的记忆";
                            })}
                        >
                            <Button size="small" danger loading={busy === "clear"} disabled={disabled || parked || !status.hasMemory}>
                                清除记忆
                            </Button>
                        </Popconfirm>
                    </div>
                </>
            ) : null}

            {longTerm ? (
                <div className="canvas-assistant-memory-long-term">
                    <p className="canvas-assistant-meta">
                        长期记忆 · {longTerm.fileCount} 个文件
                        {longTerm.exists ? "" : "（尚未建立，助手会在需要时写入）"}
                    </p>
                    {longTerm.files.length ? (
                        <ul>
                            {longTerm.files.map((file) => (
                                <li key={file.path}>
                                    <button
                                        type="button"
                                        className="canvas-assistant-memory-file"
                                        aria-expanded={openedPath === file.path}
                                        onClick={() => void toggleFile(file.path)}
                                    >
                                        <Tag>{MEMORY_TYPE_TEXT[file.type] ?? "记忆"}</Tag>
                                        <span>{file.name}</span>
                                        {file.description ? <span className="canvas-assistant-meta">{file.description}</span> : null}
                                    </button>
                                    {openedPath === file.path ? (
                                        fileLoading ? (
                                            <p className="canvas-assistant-meta">正在读取记忆文件…</p>
                                        ) : fileDetail ? (
                                            <>
                                                <pre className="canvas-assistant-memory-file-content">{fileDetail.content}</pre>
                                                {fileDetail.truncated ? <p className="canvas-assistant-meta">文件较长，仅显示前 {fileDetail.content.length} 个字符。</p> : null}
                                            </>
                                        ) : null
                                    ) : null}
                                </li>
                            ))}
                        </ul>
                    ) : null}
                    {longTerm.fileCount ? (
                        <Popconfirm
                            title="清除长期记忆"
                            description="删除该助手记忆目录下的全部 Markdown 记忆文件，不可撤销。"
                            okText="清除"
                            okButtonProps={{ danger: true }}
                            cancelText="取消"
                            onConfirm={() => void run("long-term-clear", async () => {
                                const result = await clearLongTermMemory(agentId);
                                return `已清除 ${result.removed} 个长期记忆文件`;
                            })}
                        >
                            <Button size="small" danger loading={busy === "long-term-clear"} disabled={disabled}>
                                清除长期记忆
                            </Button>
                        </Popconfirm>
                    ) : null}
                </div>
            ) : null}
        </details>
    );
}
