import { expect, test } from "bun:test";
import { mergeManagedOpenDesignCatalog, modelConfigChannelPresentation, modelConfigChannelStatusLabel, withChannels } from "../src/pages/settings/channel-settings-pane";
import { createModelChannel, defaultConfig, resolveModelRequestConfig } from "../src/stores/use-config-store";
import { buildGenerationConfig } from "../src/lib/canvas/canvas-generation-config";
import { defaultModelCapabilityConfig, modelCapabilityConfigFor } from "../src/lib/model-capabilities";
import type { CanvasNodeData } from "../src/types/canvas";

test("removing a channel clears its legacy and assistant selections", () => {
    const removed = createModelChannel({ id: "removed", apiKey: "dummy", models: ["chat"], modelProfiles: [{ model: "chat", capability: "text", protocol: "chat-completion" }] });
    const kept = createModelChannel({ id: "kept", apiKey: "dummy", models: ["other"], modelProfiles: [{ model: "other", capability: "text", protocol: "chat-completion" }] });
    const next = withChannels({ ...defaultConfig, channels: [removed, kept], model: "removed::chat", textModel: "removed::chat", assistantModel: "removed::chat" }, [kept]);
    expect(next.model).toBe("kept::other");
    expect(next.textModel).toBe("kept::other");
    expect(next.assistantModel).toBe("");
});

test("pinned openDesign is visible and cannot be deleted before models are fetched", () => {
    const channel = createModelChannel({
        id: "opendesign",
        name: "openDesign",
        baseUrl: "https://example.test",
        apiKey: "",
        models: [],
        pinned: true,
        presetVersion: 1,
    });
    expect(modelConfigChannelPresentation(channel)).toEqual({ builtin: true, deletable: false, adapterLabel: "应用内置适配" });
    expect(modelConfigChannelStatusLabel(channel, { status: "idle", revision: 0, dirty: false, error: "" })).toBe("待配置");
});

test("官方算力下线后，本地托管渠道从目录移除，用户自己的渠道保持原样", () => {
    const current = {
        ...defaultConfig,
        imageModel: "manual::local-image",
        channels: [
            createModelChannel({
                id: "opendesign",
                name: "openDesign",
                pinned: true,
                enabled: false,
                models: ["stale-image"],
                modelProfiles: [{ model: "stale-image", capability: "image" }],
            }),
            createModelChannel({ id: "manual", name: "工作室渠道", apiKey: "manual-key", models: ["local-image"], modelProfiles: [{ model: "local-image", capability: "image" }] }),
        ],
    };
    // 服务端不再提供官方算力渠道，只剩用户自己的渠道。
    const server = {
        ...defaultConfig,
        channels: [
            createModelChannel({ id: "manual", name: "旧名称", apiKey: "old-key", models: ["old-image"] }),
        ],
    };
    const merged = mergeManagedOpenDesignCatalog(current, server);
    const manual = merged.channels.find((channel) => channel.id === "manual");
    expect(merged.channels.find((channel) => channel.id === "opendesign")).toBeUndefined();
    expect(manual?.name).toBe("工作室渠道");
    expect(manual?.apiKey).toBe("manual-key");
    expect(manual?.models).toEqual(["local-image"]);
    expect(merged.imageModel).toBe("manual::local-image");
});

// 升级前存的官方服务使用旧别名。官方算力下线后旧服务从设置里去掉，
// 老画布节点里的旧别名::模型回落到用户自己的服务，不再带托管凭据。
test("官方算力下线后，老画布节点上的旧官方模型引用不再走托管凭据", () => {
    const oldOfficial = createModelChannel({ id: "legacy-official", name: "openDesign", pinned: true, credentialRef: "legacy-official-enterprise", models: ["seedream-x"] });
    const own = createModelChannel({ id: "channel-2", name: "我的服务", apiKey: "k", baseUrl: "https://own.example.com", models: ["own-image"], modelProfiles: [{ model: "own-image", capability: "image", protocol: "openai-image" }] });
    const current = { ...defaultConfig, channels: [oldOfficial, own], imageModel: "channel-2::own-image" };
    const server = {
        ...defaultConfig,
        channels: [
            createModelChannel({ id: "channel-2", name: "我的服务", baseUrl: "https://own.example.com", models: ["own-image"], modelProfiles: [{ model: "own-image", capability: "image", protocol: "openai-image" }] }),
        ],
    };
    const merged = mergeManagedOpenDesignCatalog(current, server);
    expect(merged.channels.map((channel) => channel.id)).toEqual(["channel-2"]);
    const node = { id: "n1", type: "image", title: "首帧", position: { x: 0, y: 0 }, width: 100, height: 100, metadata: { model: "legacy-official::seedream-x" } } as unknown as CanvasNodeData;
    const generation = buildGenerationConfig(merged, node, "image");
    const request = resolveModelRequestConfig(generation, generation.model);
    expect(request.credentialRef).toBeUndefined();
    expect(request.baseUrl).toBe("https://own.example.com");
});

// 旧版存的助手和默认模型使用旧官方别名。官方算力下线后这些选择没有对应渠道，要被清空，
// 不能留着指向已下线服务的引用。
test("官方算力下线后，老官方服务上的助手与默认模型被清空", () => {
    const oldOfficial = createModelChannel({ id: "legacy-official", name: "openDesign", pinned: true, credentialRef: "legacy-official-enterprise", models: ["chat-b"] });
    const current = { ...defaultConfig, channels: [oldOfficial], assistantModel: "legacy-official::chat-b", textModel: "legacy-official::chat-b", model: "legacy-official::chat-b" };
    const merged = mergeManagedOpenDesignCatalog(current, { ...defaultConfig, channels: [] });
    expect(merged.channels).toEqual([]);
    expect(merged.assistantModel).toBe("");
    expect(merged.textModel).toBe("");
    expect(merged.model).toBe("");
});


// 能力判断也要按服务现在的条目读：别的服务排在前面、有同名模型时，旧引用仍读官方服务的能力。
test("capabilities of an old official model reference come from the official service", () => {
    const withMaxImages = (maxImages: number) => {
        const capabilityConfig = defaultModelCapabilityConfig("openai-image", "shared-image");
        capabilityConfig.image!.references.maxImages = maxImages;
        return { model: "shared-image", capability: "image" as const, protocol: "openai-image", capabilityConfig, imageCapabilitiesVersion: "test-1" };
    };
    const own = createModelChannel({ id: "channel-2", name: "我的服务", apiKey: "k", models: ["shared-image"], modelProfiles: [withMaxImages(0)] });
    const official = createModelChannel({ id: "opendesign", name: "openDesign", pinned: true, legacyIds: ["legacy-official"], credentialRef: "opendesign", hasApiKey: true, models: ["shared-image"], modelProfiles: [withMaxImages(8)] });
    const config = { ...defaultConfig, channels: [own, official] };
    expect(modelCapabilityConfigFor(config, "legacy-official::shared-image").image?.references.maxImages).toBe(8);
    expect(modelCapabilityConfigFor(config, "channel-2::shared-image").image?.references.maxImages).toBe(0);
});
