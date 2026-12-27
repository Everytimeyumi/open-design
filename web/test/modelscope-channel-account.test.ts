import { expect, test } from "bun:test";

import { configWithoutCachedSecrets, createModelChannel, defaultConfig, normalizeConfigSnapshot } from "../src/stores/use-config-store";

const ACCOUNT = {
    accountName: "mock_user",
    accountAvatarUrl: "https://img.example.com/a.png",
    accountStatus: "connected" as const,
};

test("createModelChannel preserves valid account metadata", () => {
    const channel = createModelChannel({ name: "魔搭 · mock_user", baseUrl: "https://api-inference.modelscope.cn/v1", apiKey: "ms-test-key", ...ACCOUNT });
    expect(channel.accountName).toBe("mock_user");
    expect(channel.accountAvatarUrl).toBe("https://img.example.com/a.png");
    expect(channel.accountStatus).toBe("connected");
});

test("createModelChannel drops invalid account metadata", () => {
    const channel = createModelChannel({
        ...ACCOUNT,
        accountName: "x".repeat(129),
        accountAvatarUrl: "http://insecure.example.com/a.png",
        accountStatus: "broken" as unknown as "connected",
    });
    expect(channel.accountName).toBeUndefined();
    expect(channel.accountAvatarUrl).toBeUndefined();
    expect(channel.accountStatus).toBeUndefined();
});

test("config normalization round-trips account metadata", () => {
    const channel = createModelChannel({ name: "魔搭", baseUrl: "https://api-inference.modelscope.cn/v1", ...ACCOUNT });
    const normalized = normalizeConfigSnapshot({ config: { ...defaultConfig, channels: [channel] } }).config;
    const restored = normalized.channels.find((item) => item.id === channel.id)!;
    expect(restored.accountName).toBe("mock_user");
    expect(restored.accountAvatarUrl).toBe("https://img.example.com/a.png");
    expect(restored.accountStatus).toBe("connected");
});

test("cached config strips secrets but keeps account metadata", () => {
    const channel = createModelChannel({
        name: "魔搭",
        baseUrl: "https://api-inference.modelscope.cn/v1",
        apiKey: "ms-test-key",
        secretKey: "secret-xyz",
        headers: [{ name: "X-Test", value: "1" }],
        ...ACCOUNT,
    });
    const cached = configWithoutCachedSecrets({ ...defaultConfig, channels: [channel] });
    const stripped = cached.channels[0];
    expect(stripped.apiKey).toBe("");
    expect(stripped.secretKey).toBe("");
    expect(stripped.headers).toEqual([]);
    expect(stripped.accountName).toBe("mock_user");
    expect(stripped.accountAvatarUrl).toBe("https://img.example.com/a.png");
    expect(stripped.accountStatus).toBe("connected");
});
