export type AssistantAgentKind = "director" | "preset" | "custom" | "team";
export type AssistantDelegationStatus = "running" | "completed" | "error" | "truncated" | "cancelled";

/** 团队领导把子任务交给成员的一次委派；正文只给最终摘要，不暴露成员中间步骤。 */
export type AssistantDelegation = {
    delegationId: string;
    memberAgentId: string;
    memberName: string;
    prompt: string;
    status: AssistantDelegationStatus;
    reply?: string;
    summaryTruncated?: boolean;
};

/** NDJSON delegation 行：phase=start 先占位，phase=end 补状态与最终回复。 */
export type AssistantDelegationEvent = Omit<AssistantDelegation, "status"> & {
    phase: "start" | "end";
    status: AssistantDelegationStatus;
};
