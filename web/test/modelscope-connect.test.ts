import { expect, test } from "bun:test";

import {
    MODELSCOPE_ACCOUNT_URL,
    MODELSCOPE_BINDING_DOC_URL,
    MODELSCOPE_BINDING_HINT,
    MODELSCOPE_TOKEN_URL,
    maskModelscopeToken,
    modelConnectionFailureCategory,
    modelScopeAccountView,
    modelScopeBindingGuide,
    modelScopeVerifyFailurePhase,
    modelscopeLinkUrl,
    modelscopeNameSuggestion,
    modelscopeSuggestedName,
    isModelScopeAuthFailure,
    isModelScopeChannelPreset,
    nextAccountStatusOnFetchFailure,
    normalizeModelScopeAccountFields,
} from "../src/lib/modelscope-connect";

const SYNTHETIC_LONG = "ms-test-00000000-0000-0000-0000-000000000000";

test("links point to official ModelScope pages", () => {
    expect(modelscopeLinkUrl("token")).toBe(MODELSCOPE_TOKEN_URL);
    expect(modelscopeLinkUrl("account")).toBe(MODELSCOPE_ACCOUNT_URL);
    expect(modelscopeLinkUrl("binding-doc")).toBe(MODELSCOPE_BINDING_DOC_URL);
    expect(MODELSCOPE_TOKEN_URL).toBe("https://www.modelscope.cn/my/myaccesstoken");
    expect(MODELSCOPE_ACCOUNT_URL).toBe("https://modelscope.cn/my/settings/account");
    expect(MODELSCOPE_BINDING_HINT).toContain("邮箱");
    expect(MODELSCOPE_BINDING_HINT).toContain("阿里云");
});

test("maskModelscopeToken never returns the full token", () => {
    const masked = maskModelscopeToken(SYNTHETIC_LONG);
    expect(masked).toBe("ms-test…0000");
    expect(masked).not.toBe(SYNTHETIC_LONG);
    expect(maskModelscopeToken("ms-abcd")).toBe("ms-…");
    expect(maskModelscopeToken("   ")).toBe("");
    expect(maskModelscopeToken("plain-token-1234567890")).toBe("ms-plai…7890");
    // 任何输入都不应原样返回
    for (const raw of [SYNTHETIC_LONG, "ms-12345678", "a".repeat(40)]) {
        expect(maskModelscopeToken(raw)).not.toBe(raw);
    }
});

test("name suggestion only applies to untouched default names", () => {
    expect(modelscopeSuggestedName(" mock_user ")).toBe("魔搭 · mock_user");
    expect(modelscopeNameSuggestion("", false, "mock_user")).toBe("魔搭 · mock_user");
    expect(modelscopeNameSuggestion("新渠道", false, "mock_user")).toBe("魔搭 · mock_user");
    expect(modelscopeNameSuggestion("魔搭", false, "mock_user")).toBe("魔搭 · mock_user");
    expect(modelscopeNameSuggestion("ModelScope", false, "mock_user")).toBe("魔搭 · mock_user");
    expect(modelscopeNameSuggestion("", true, "mock_user")).toBeNull();
    expect(modelscopeNameSuggestion("ModelScope", true, "mock_user")).toBeNull();
    expect(modelscopeNameSuggestion("我的创作账号", false, "mock_user")).toBeNull();
    expect(modelscopeNameSuggestion("", false, "   ")).toBeNull();
});

test("verify failure reasons map to invalid-token or network-failed", () => {
    expect(modelScopeVerifyFailurePhase("modelscope_token_invalid")).toBe("invalid-token");
    expect(modelScopeVerifyFailurePhase("modelscope_forbidden")).toBe("invalid-token");
    expect(modelScopeVerifyFailurePhase(undefined, 401)).toBe("invalid-token");
    expect(modelScopeVerifyFailurePhase("modelscope_timeout")).toBe("network-failed");
    expect(modelScopeVerifyFailurePhase("modelscope_network_failed")).toBe("network-failed");
    expect(modelScopeVerifyFailurePhase("modelscope_upstream_failed", 502)).toBe("network-failed");
    expect(modelScopeVerifyFailurePhase(undefined, 504)).toBe("network-failed");
    expect(modelScopeVerifyFailurePhase(undefined)).toBe("network-failed");
});

test("binding reasons produce guidance with links", () => {
    const aliyun = modelScopeBindingGuide("modelscope_alibaba_cloud_unbound");
    expect(aliyun).not.toBeNull();
    expect(aliyun?.issue).toBe("alibaba-cloud");
    expect(aliyun?.message).toContain("阿里云");
    expect(aliyun?.link).toBe("binding-doc");
    expect(modelScopeBindingGuide("catalog_alibaba_cloud_unbound")?.issue).toBe("alibaba-cloud");
    expect(modelScopeBindingGuide("modelscope_email_unverified")?.issue).toBe("email");
    expect(modelScopeBindingGuide("catalog_email_unverified")?.issue).toBe("email");
    expect(modelScopeBindingGuide("catalog_email_unverified")?.message).toContain("邮箱");
    expect(modelScopeBindingGuide("catalog_auth_failed")).toBeNull();
    expect(modelScopeBindingGuide(undefined)).toBeNull();
});

test("account view derives row presentation from channel fields", () => {
    expect(modelScopeAccountView({})).toMatchObject({ show: false, status: "none" });
    const connected = modelScopeAccountView({
        accountName: "mock_user",
        accountAvatarUrl: "https://img.example.com/a.png",
        accountStatus: "connected",
    });
    expect(connected).toEqual({
        show: true,
        username: "mock_user",
        avatarUrl: "https://img.example.com/a.png",
        status: "connected",
        statusLabel: "已连接",
        statusClass: "is-ready",
        canReconnect: false,
    });
    const expired = modelScopeAccountView({ accountName: "mock_user", accountStatus: "expired" });
    expect(expired.show).toBe(true);
    expect(expired.status).toBe("expired");
    expect(expired.statusLabel).toBe("连接已失效");
    expect(expired.statusClass).toBe("is-warning");
    expect(expired.canReconnect).toBe(true);
    expect(expired.avatarUrl).toBe("");
});

test("auth failure detection excludes binding issues", () => {
    expect(isModelScopeAuthFailure({ reason: "catalog_auth_failed" })).toBe(true);
    expect(isModelScopeAuthFailure({ reason: "modelscope_token_invalid" })).toBe(true);
    expect(isModelScopeAuthFailure({ reason: "modelscope_forbidden" })).toBe(true);
    expect(isModelScopeAuthFailure({ status: 401 })).toBe(true);
    expect(isModelScopeAuthFailure({ reason: "catalog_alibaba_cloud_unbound", status: 401 })).toBe(false);
    expect(isModelScopeAuthFailure({ reason: "catalog_email_unverified", status: 403 })).toBe(false);
    expect(isModelScopeAuthFailure({ reason: "catalog_rate_limited", status: 429 })).toBe(false);
    expect(isModelScopeAuthFailure(new Error("boom"))).toBe(false);
    expect(isModelScopeAuthFailure(null)).toBe(false);
});

test("fetch failure marks only connected channels expired on auth errors", () => {
    expect(nextAccountStatusOnFetchFailure({ accountStatus: "connected" }, { reason: "catalog_auth_failed" })).toBe("expired");
    expect(nextAccountStatusOnFetchFailure({ accountStatus: "connected" }, { reason: "catalog_rate_limited" })).toBeNull();
    expect(nextAccountStatusOnFetchFailure({ accountStatus: "expired" }, { reason: "catalog_auth_failed" })).toBeNull();
    expect(nextAccountStatusOnFetchFailure({}, { reason: "catalog_auth_failed" })).toBeNull();
});

test("channel preset detection is limited to builtin modelscope", () => {
    expect(isModelScopeChannelPreset("modelscope")).toBe(true);
    expect(isModelScopeChannelPreset("modelscope-image")).toBe(false);
    expect(isModelScopeChannelPreset("openai")).toBe(false);
    expect(isModelScopeChannelPreset("compatible")).toBe(false);
});

test("account fields normalize and reject invalid metadata", () => {
    expect(normalizeModelScopeAccountFields({
        accountName: "  mock_user  ",
        accountAvatarUrl: "https://img.example.com/a.png",
        accountStatus: "connected",
    })).toEqual({ accountName: "mock_user", accountAvatarUrl: "https://img.example.com/a.png", accountStatus: "connected" });
    expect(normalizeModelScopeAccountFields({
        accountName: "x".repeat(129),
        accountAvatarUrl: "http://insecure.example.com/a.png",
        accountStatus: "weird",
    })).toEqual({ accountName: undefined, accountAvatarUrl: undefined, accountStatus: undefined });
    expect(normalizeModelScopeAccountFields({
        accountName: 123,
        accountAvatarUrl: "javascript:alert(1)",
        accountStatus: null,
    })).toEqual({ accountName: undefined, accountAvatarUrl: undefined, accountStatus: undefined });
    expect(normalizeModelScopeAccountFields({
        accountAvatarUrl: "https://img.example.com/" + "a".repeat(2048),
    }).accountAvatarUrl).toBeUndefined();
    expect(normalizeModelScopeAccountFields({}).accountStatus).toBeUndefined();
});

test("model connection failure category distinguishes auth and network", () => {
    expect(modelConnectionFailureCategory("模型服务鉴权失败，请检查 API Key 或服务商访问权限")).toBe("auth");
    expect(modelConnectionFailureCategory("HTTP 401 unauthorized")).toBe("auth");
    expect(modelConnectionFailureCategory("模型提交接口返回 403")).toBe("auth");
    expect(modelConnectionFailureCategory("令牌无效或已被重置，请重新复制")).toBe("auth");
    expect(modelConnectionFailureCategory("请求超时，请稍后重试")).toBe("network");
    expect(modelConnectionFailureCategory("网络不通，请重试")).toBe("network");
    expect(modelConnectionFailureCategory("任务已结束，但没有返回可用结果")).toBe("other");
});
