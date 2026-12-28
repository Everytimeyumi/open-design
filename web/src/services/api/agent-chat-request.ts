import type { AgentChatReference, AssistantAttachment, AssistantPermissionMode, AssistantSkillSelection, DesignAction } from "./agent-assistant";

export type AgentChatRequest = {
    selectedModel?: string;
    designAction?: DesignAction;
    permissionMode?: AssistantPermissionMode;
    /** 本回合由哪个助手应答；缺省是内置导演。 */
    agentId?: string;
    /** 本回合只做只读调研与计划，不改动画布。 */
    planMode?: boolean;
    signal?: AbortSignal;
    selectedNodeIds?: string[];
    /** 当前消息里 @ 引用到的资源；后端逐项校验归属，任何一项非法都整轮拒绝。 */
    references?: AgentChatReference[];
    /** 只发当前会话；后端发现它已不是该画布的当前会话会整回合拒绝。 */
    sessionId?: string;
    /** 这次发送自己的标识：停止只指向它；同一标识重发不会再执行一次。 */
    requestId?: string;
    attachments?: AssistantAttachment[];
    skills?: AssistantSkillSelection[];
};

/** API 标识延用 channel::model。Codex 只携带目录 ID，不能作为渠道地址解析。 */
export function isCodexModel(value?: string): boolean {
    return !!value && value.startsWith("codex:") && !value.includes("::");
}
