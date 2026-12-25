import { withAssistantUiSession, type AssistantAgentKind } from "./agent-assistant";
import { http } from "./request";

export type AssistantToolMode = "read" | "edit" | "director";

export type AssistantAgent = {
    agentId: string;
    designInfo?: { example: string; category?: string; boundary?: string; unavailable: string[]; firstModel?: string };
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
    designProfiles?: DesignProfile[];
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

export type DesignStageEdits = Record<string, { after?: string[]; check?: string }>;

export type DesignProfile = {
    id: string;
    version: number;
    revision: number;
    name: string;
    kind: "agent" | "team";
    category?: string;
    prompt: string;
    inputs: string;
    boundary?: string;
    example: string;
    deliverables?: string;
    workflow?: string[];
    slots?: { id: string; output: string; boundary: string; skills: string[] }[];
    skills?: string[];
    persona?: string;
    enabled: boolean;
    conflict: boolean;
    candidateOps: string[];
    effectiveOps?: string[];
    effectivePrompt?: string;
    changes?: Record<string, unknown>;
    defaults?: Record<string, unknown>;
    allowedSkills?: string[];
    optional?: string[];
    useProjectMemory?: boolean;
    stageEdits?: DesignStageEdits;
    modePreview?: Record<"canvas" | "read" | "plan" | "storyboard", string[]>;
    stagePreview?: Record<string, { baseTask?: string; required: string[]; depends: string[]; task: string; owner: string }>;
    private?: boolean;
    origin?: string;
    lead?: string;
    members?: string[];
    modelKey?: string;
    allowedOps?: string[];
    limits?: [number, number];
    memberOrder?: string[];
    unavailable: string[];
};

export async function saveDesignProfile(profile: DesignProfile, changes: Pick<DesignProfile, "name" | "persona" | "enabled" | "modelKey" | "allowedOps" | "memberOrder" | "stageEdits" | "allowedSkills" | "useProjectMemory" | "limits" | "lead" | "members"> | null) {
    const payload = { schemaVersion: 1, revision: profile.revision, ...(changes ? { changes } : { reset: true }) };
    return withAssistantUiSession((config) =>
        http.put<{ revision: number }>(`/assistant/agents/${encodeURIComponent(profile.id)}`, payload, config));
}


/** 画布显式请求新协议，旧管理页沿用原有注册表。 */
export async function listCanvasAssistants(): Promise<AssistantAgent[]> {
    const data = await withAssistantUiSession((config) =>
        http.get<{ agents: AssistantAgent[] }>("/assistant/agents?schemaVersion=1", config));
    return data.agents;
}

export type DesignRun = {
    runId: string;
    revision: number;
    decision?: { version: number; choice: string; directionId?: string | null } | null;
    pageDecision?: { version: number; choice: string } | null;
    limits?: [number, number] | null;
    pendingAttempt?: { stage: string; turnId: string; active: boolean } | null;
    directions?: Record<string, string> | null;
    invalidDraft?: { key: string; error: string; version: number; retry: boolean } | null;
    rejected?: { gate: string; version: number; reason: string } | null;
    gate?: "direction" | "page" | null;
    state: "ready" | "waiting_user" | "done" | "blocked" | "needs_revision" | "cancelled";
    review?: {
        repeated?: boolean;
        error?: string;
        summary?: string;
        unverified?: string[];
        issues?: { issueId: string; artifactId: string; version: number; location: string; evidence: string;
            severity: "blocker" | "suggestion"; owner: string; fix: string; recheck: string; requirement: string }[];
    } | null;
    usage?: { stage: string; version?: number; requests: number; toolSteps: number; durationMs: number | null; turnId: string;
        inputs?: { modelKey: string; mode: string; tools: string[]; stages: Record<string, number>; nodeIds: string[]; assetIds: string[];
            ruleRevision?: number | null; pins: { skillId: string; versionId: string; contentHash: string }[] };
        status?: "done" | "invalid" | "interrupted" | "budget" | "timeout" | "cancelled" | "paused" | "failed" }[];
    outputOptions?: string[];
    stages: { key: string; task: string; owner: string; modelKey?: string; version?: number; historyOnly?: boolean; ready: boolean }[];
};

export function readDesignRun(canvasId: string, sessionId: string, designTeam: string) {
    const params = new URLSearchParams({ canvasId, sessionId, designTeam });
    return withAssistantUiSession((config) => http.get<{ run: DesignRun | null; deliveryTurns?: string[]; memoryEnabled?: boolean; projectRule?: { choice: string; revision: number; sourceCanvas: string; sourceRun: string; directionVersion: number } | null }>(`/assistant/agents?${params}`, config));
}

type NewDesignProfile = { name: string } & ({ copyFrom: string; revision: number } | { lead: string; members: string[] });

export function createDesignProfile(draft: NewDesignProfile) {
    return withAssistantUiSession((config) =>
        http.post<{ profileId: string }>("/assistant/agents", { schemaVersion: 1, ...draft }, config));
}

export function readDesignRevision(profileId: string, revision: number) {
    const params = new URLSearchParams({ profileId, profileRevision: String(revision) });
    return withAssistantUiSession((config) => http.get<{
        revision: number; baseVersion: number; changes: Record<string, unknown>;
    }>(`/assistant/agents/options?${params}`, config));
}
