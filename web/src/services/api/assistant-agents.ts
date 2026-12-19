import { withAssistantUiSession, type AssistantAgentKind } from "./agent-assistant";
import { http } from "./request";

export type AssistantToolMode = "read" | "edit" | "director";

export type AssistantAgent = {
    agentId: string;
    name: string;
    description: string;
    persona: string;
    toolMode: AssistantToolMode;
    toolIds: string[];
    /** "*" 表示全部技能；数组是白名单。 */
    skillIds: "*" | string[];
    modelKey: string;
    teamMemberIds: string[];
    builtin: boolean;
    enabled: boolean;
    kind: AssistantAgentKind;
    sortOrder: number;
    createdAt: string;
    updatedAt: string;
};

export type AssistantAgentDraft = {
    name: string;
    description?: string;
    persona?: string;
    toolMode?: AssistantToolMode;
    toolIds?: string[];
    skillIds?: "*" | string[];
    modelKey?: string;
    teamMemberIds?: string[];
    enabled?: boolean;
};

export type AssistantToolOption = {
    id: string;
    summary: string;
    group: string;
    modes: string[];
    readOnly: boolean;
};

export type AssistantAgentOptions = {
    toolModes: { id: AssistantToolMode; label: string; description: string; builtinOnly?: boolean }[];
    tools: AssistantToolOption[];
    maxTeamMembers: number;
};

export async function listAssistantAgents(): Promise<AssistantAgent[]> {
    const data = await withAssistantUiSession((config) => http.get<{ agents: AssistantAgent[] }>("/assistant/agents", config));
    return data.agents;
}

export async function listAssistantAgentOptions(): Promise<AssistantAgentOptions> {
    return withAssistantUiSession((config) => http.get<AssistantAgentOptions>("/assistant/agents/options", config));
}

export async function createAssistantAgent(draft: AssistantAgentDraft): Promise<AssistantAgent> {
    const data = await withAssistantUiSession((config) => http.post<{ agent: AssistantAgent }>("/assistant/agents", draft, config));
    return data.agent;
}

export async function updateAssistantAgent(agentId: string, draft: AssistantAgentDraft): Promise<AssistantAgent> {
    const data = await withAssistantUiSession((config) => http.put<{ agent: AssistantAgent }>(`/assistant/agents/${encodeURIComponent(agentId)}`, draft, config));
    return data.agent;
}

export async function deleteAssistantAgent(agentId: string): Promise<void> {
    await withAssistantUiSession((config) => http.delete<{ deleted: boolean }>(`/assistant/agents/${encodeURIComponent(agentId)}`, config));
}

export const AGENT_KIND_LABEL: Record<AssistantAgentKind, string> = {
    director: "导演",
    preset: "预置",
    custom: "自定义",
    team: "团队",
};

export const TOOL_MODE_LABEL: Record<AssistantToolMode, string> = {
    read: "只读",
    edit: "可编辑",
    director: "导演权限",
};

/** 权限上限：只读助手不能改画布；可编辑助手可修改画布并准备生成方案，提交仍由用户确认。 */
export type AssistantPermissionCeiling = "read-only" | "canvas" | "full-access";

export const PERMISSION_RANK: Record<AssistantPermissionCeiling, number> = {
    "read-only": 0,
    canvas: 1,
    "full-access": 2,
};

export function agentPermissionCeiling(toolMode: AssistantToolMode | undefined): AssistantPermissionCeiling {
    return toolMode === "read" ? "read-only" : toolMode === "director" ? "full-access" : "canvas";
}
