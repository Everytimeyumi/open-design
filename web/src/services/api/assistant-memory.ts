// 助手记忆：短期记忆（上下文 / 摘要 / 计划）状态与操作 + 长期记忆目录（本地文件式）。
// 全部端点在 /api/assistant/memory* 下；写操作（清除 / 压缩）要求可写身份。
import { ensureAgentUiSession } from "./agent-assistant";
import { http } from "./request";

export type AssistantMemoryMember = {
    name: string;
    messageCount: number;
    estimatedTokens: number;
    hasSummary: boolean;
    summary: string;
    parkedToolCalls: number;
};

export type AssistantContextUsageCategory = { key: string; tokens: number };

export type AssistantContextUsage = {
    total: number;
    categories: AssistantContextUsageCategory[];
};

export type AssistantMemoryStatus = {
    engine: string;
    engineVersion?: string;
    hasMemory: boolean;
    messageCount: number;
    estimatedTokens: number;
    hasSummary: boolean;
    summary: string;
    parkedToolCalls: number;
    plan?: { items?: { id: string; title: string; status: string }[] } | null;
    sessionId?: string;
    agentId?: string;
    agentName?: string;
    members?: AssistantMemoryMember[];
    /** 上下文用量分类（估算 token），用于界面展示占比。 */
    usage?: AssistantContextUsage;
    /** 当前助手模型的上下文窗口；0 表示未声明，界面按「未知」处理。 */
    contextWindow?: number;
};

export type AssistantMemorySnapshot = {
    messageCount: number;
    estimatedTokens: number;
    hasSummary: boolean;
    summary: string;
};

export type AssistantMemoryClearResult = {
    cleared: boolean;
    before: AssistantMemorySnapshot | null;
    after: AssistantMemorySnapshot | null;
};

export type AssistantMemoryCompressResult = {
    compressed: boolean;
    before: AssistantMemorySnapshot;
    after: AssistantMemorySnapshot;
};

export type LongTermMemoryFile = {
    path: string;
    name: string;
    type: string;
    description: string;
    bytes: number;
    updatedAt: number;
    preview: string;
};

export type LongTermMemoryStatus = {
    dir: string;
    exists: boolean;
    fileCount: number;
    files: LongTermMemoryFile[];
    index: string;
};

export type LongTermMemoryFileContent = {
    path: string;
    name: string;
    bytes: number;
    truncated: boolean;
    content: string;
};

async function headers() {
    return { headers: { "X-Opendesign-Ui-Session": await ensureAgentUiSession() } };
}

export async function getAssistantMemory(canvasId: string, sessionId: string, agentId?: string) {
    const query = new URLSearchParams({ canvasId, sessionId });
    if (agentId) query.set("agentId", agentId);
    return http.get<AssistantMemoryStatus>(`/assistant/memory?${query.toString()}`, await headers());
}

export async function clearAssistantMemory(canvasId: string, sessionId: string, agentId?: string) {
    return http.post<AssistantMemoryClearResult>("/assistant/memory/clear",
        { canvasId, sessionId, ...(agentId ? { agentId } : {}) }, await headers());
}

export async function compressAssistantMemory(
    canvasId: string,
    sessionId: string,
    agentId?: string,
    instructions?: string,
) {
    return http.post<AssistantMemoryCompressResult>("/assistant/memory/compress",
        { canvasId, sessionId, ...(agentId ? { agentId } : {}), ...(instructions ? { instructions } : {}) },
        await headers());
}

export async function getLongTermMemory(agentId?: string) {
    const query = agentId ? `?agentId=${encodeURIComponent(agentId)}` : "";
    return http.get<LongTermMemoryStatus>(`/assistant/memory/long-term${query}`, await headers());
}

/** 点开查看单个长期记忆文件的正文（只读）。 */
export async function getLongTermMemoryFile(path: string, agentId?: string) {
    const query = new URLSearchParams({ path });
    if (agentId) query.set("agentId", agentId);
    return http.get<LongTermMemoryFileContent>(`/assistant/memory/long-term/file?${query.toString()}`, await headers());
}

export async function clearLongTermMemory(agentId?: string) {
    return http.post<{ cleared: boolean; removed: number }>("/assistant/memory/long-term/clear",
        { ...(agentId ? { agentId } : {}) }, await headers());
}
