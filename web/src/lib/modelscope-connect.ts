import type { ModelChannel } from "@/stores/use-config-store";

/** ModelScope 账号直连相关的纯逻辑：状态机枚举、脱敏、名称建议、错误分类与绑定指引。 */

export const MODELSCOPE_TOKEN_URL = "https://www.modelscope.cn/my/myaccesstoken";
export const MODELSCOPE_ACCOUNT_URL = "https://modelscope.cn/my/settings/account";
export const MODELSCOPE_BINDING_DOC_URL = "https://www.modelscope.cn/docs/accounts/aliyun-binding-and-authorization";

export type ModelScopeLinkKind = "token" | "account" | "binding-doc";

export function modelscopeLinkUrl(kind: ModelScopeLinkKind): string {
    if (kind === "token") return MODELSCOPE_TOKEN_URL;
    if (kind === "account") return MODELSCOPE_ACCOUNT_URL;
    return MODELSCOPE_BINDING_DOC_URL;
}

export const MODELSCOPE_BINDING_HINT = "使用模型前，需先在魔搭账号中绑定邮箱并绑定阿里云账号。";

export const MODELSCOPE_PHASES = ["disconnected", "awaiting-paste", "verifying", "connected", "invalid-token", "network-failed"] as const;
export type ModelScopeConnectPhase = (typeof MODELSCOPE_PHASES)[number];

export type ModelScopeAccount = { username: string; avatarUrl: string };

export type ModelScopeAccountStatus = "connected" | "expired";

export type ModelScopeAccountFields = {
    accountName?: string;
    accountAvatarUrl?: string;
    accountStatus?: ModelScopeAccountStatus;
};

const MAX_ACCOUNT_NAME = 128;
const MAX_AVATAR_URL = 2048;

/** 账号展示元数据（非凭据）：规整并丢弃非法字段，供 store 白名单重建使用。 */
export function normalizeModelScopeAccountFields(source: { accountName?: unknown; accountAvatarUrl?: unknown; accountStatus?: unknown } | undefined): ModelScopeAccountFields {
    const name = typeof source?.accountName === "string" ? source.accountName.trim() : "";
    const accountName = name && name.length <= MAX_ACCOUNT_NAME ? name : undefined;
    let accountAvatarUrl: string | undefined;
    const avatar = typeof source?.accountAvatarUrl === "string" ? source.accountAvatarUrl.trim() : "";
    if (avatar && avatar.length <= MAX_AVATAR_URL) {
        try {
            if (new URL(avatar).protocol === "https:") accountAvatarUrl = avatar;
        } catch {
            accountAvatarUrl = undefined;
        }
    }
    const status = source?.accountStatus;
    const accountStatus: ModelScopeAccountStatus | undefined = status === "connected" || status === "expired" ? status : undefined;
    return { accountName, accountAvatarUrl, accountStatus };
}

export function isModelScopeChannelPreset(presetId: string): boolean {
    return presetId === "modelscope";
}

/** 编辑已有渠道时的连接卡初始态：已保存账号且未标记失效才算已连接。 */
export function initialModelscopePhase(channel: Pick<ModelChannel, "accountName" | "accountStatus" | "apiKey" | "hasApiKey">): ModelScopeConnectPhase {
    const hasCredential = Boolean(channel.apiKey?.trim() || channel.hasApiKey);
    if (channel.accountName?.trim() && hasCredential && channel.accountStatus === "connected") return "connected";
    return "disconnected";
}

/** 令牌脱敏展示：最多露出前 4 / 后 4 位，任何输入都不返回完整令牌。 */
export function maskModelscopeToken(token: string): string {
    const raw = (token || "").trim();
    if (!raw) return "";
    const body = raw.startsWith("ms-") ? raw.slice(3) : raw;
    if (body.length <= 8) return "ms-…";
    return `ms-${body.slice(0, 4)}…${body.slice(-4)}`;
}

export function modelscopeSuggestedName(username: string): string {
    return `魔搭 · ${username.trim()}`;
}

/** 连接名称建议：用户手动改过名或已有自定义名称时不覆盖。 */
export function modelscopeNameSuggestion(currentName: string, touched: boolean, username: string): string | null {
    if (touched) return null;
    const name = username.trim();
    if (!name) return null;
    const current = (currentName || "").trim();
    if (current === "" || current === "新渠道" || current === "魔搭" || current === "ModelScope") return modelscopeSuggestedName(name);
    return null;
}

const INVALID_TOKEN_REASONS = new Set([
    "modelscope_token_invalid",
    "modelscope_forbidden",
    "catalog_auth_failed",
    "modelscope_alibaba_cloud_unbound",
    "modelscope_email_unverified",
]);

/** 令牌校验失败时落到连接卡的两种失败态：令牌类问题 vs 网络/上游问题。 */
export function modelScopeVerifyFailurePhase(reason?: string, status?: number): ModelScopeConnectPhase {
    if (reason && INVALID_TOKEN_REASONS.has(reason)) return "invalid-token";
    if (status === 401 || status === 403) return "invalid-token";
    return "network-failed";
}

export type ModelScopeBindingIssue = "alibaba-cloud" | "email";
export type ModelScopeBindingGuide = {
    issue: ModelScopeBindingIssue;
    reason: string;
    message: string;
    link: "binding-doc";
};

const BINDING_GUIDES: Record<string, ModelScopeBindingGuide> = {
    modelscope_alibaba_cloud_unbound: {
        issue: "alibaba-cloud",
        reason: "modelscope_alibaba_cloud_unbound",
        message: "该魔搭账号尚未绑定阿里云账号，绑定后才能使用模型。",
        link: "binding-doc",
    },
    catalog_alibaba_cloud_unbound: {
        issue: "alibaba-cloud",
        reason: "catalog_alibaba_cloud_unbound",
        message: "该魔搭账号尚未绑定阿里云账号，绑定后才能使用模型。",
        link: "binding-doc",
    },
    modelscope_email_unverified: {
        issue: "email",
        reason: "modelscope_email_unverified",
        message: "该魔搭账号尚未验证邮箱，验证后才能使用模型。",
        link: "binding-doc",
    },
    catalog_email_unverified: {
        issue: "email",
        reason: "catalog_email_unverified",
        message: "该魔搭账号尚未验证邮箱，验证后才能使用模型。",
        link: "binding-doc",
    },
};

/** 上游返回的绑定/邮箱类错误 reason → 带链接的指引；其余返回 null。 */
export function modelScopeBindingGuide(reason?: string): ModelScopeBindingGuide | null {
    if (!reason) return null;
    return BINDING_GUIDES[reason] ?? null;
}

export type ModelScopeAccountView = {
    show: boolean;
    username: string;
    avatarUrl: string;
    status: "connected" | "expired" | "none";
    statusLabel: string;
    statusClass: "is-ready" | "is-warning";
    canReconnect: boolean;
};

/** 渠道列表行的账号展示：没有账号元数据时沿用原有 ChannelStatus。 */
export function modelScopeAccountView(channel: Pick<ModelChannel, "accountName" | "accountAvatarUrl" | "accountStatus">): ModelScopeAccountView {
    const username = channel.accountName?.trim() || "";
    if (!username) {
        return { show: false, username: "", avatarUrl: "", status: "none", statusLabel: "", statusClass: "is-ready", canReconnect: false };
    }
    const expired = channel.accountStatus === "expired";
    return {
        show: true,
        username,
        avatarUrl: channel.accountAvatarUrl?.trim() || "",
        status: expired ? "expired" : "connected",
        statusLabel: expired ? "连接已失效" : "已连接",
        statusClass: expired ? "is-warning" : "is-ready",
        canReconnect: expired,
    };
}

const AUTH_FAILURE_REASONS = new Set(["catalog_auth_failed", "modelscope_token_invalid", "modelscope_forbidden"]);

/** 拉取模型/测试失败是否属于鉴权类（令牌失效）；绑定类错误不算令牌失效。 */
export function isModelScopeAuthFailure(failure: unknown): boolean {
    if (!failure || typeof failure !== "object") return false;
    const { reason, status } = failure as { reason?: unknown; status?: unknown };
    if (typeof reason === "string") {
        if (modelScopeBindingGuide(reason)) return false;
        if (AUTH_FAILURE_REASONS.has(reason)) return true;
    }
    return status === 401;
}

/** 拉取模型鉴权失败时把已连接渠道标记为失效；其余情况不改状态。 */
export function nextAccountStatusOnFetchFailure(channel: Pick<ModelChannel, "accountStatus">, failure: unknown): "expired" | null {
    if (channel.accountStatus !== "connected") return null;
    return isModelScopeAuthFailure(failure) ? "expired" : null;
}

const AUTH_FAILURE_PATTERNS = [
    "401", "403", "鉴权失败", "令牌无效", "无效令牌", "invalid token", "invalid api key",
    "unauthorized", "无权访问", "catalog_auth_failed", "modelscope_token_invalid", "modelscope_forbidden",
];

/** 把模型连通性测试失败文案粗分类：auth（令牌/鉴权）、network（超时/网络）或 other。 */
export function modelConnectionFailureCategory(detail: string): "auth" | "network" | "other" {
    const text = (detail || "").toLowerCase();
    if (AUTH_FAILURE_PATTERNS.some((pattern) => text.includes(pattern))) return "auth";
    if (/超时|timeout|网络/.test(text)) return "network";
    return "other";
}
