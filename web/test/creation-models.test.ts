import { expect, test } from "bun:test";
import { codexImageInputError, creationModels, isCodexModel } from "@/lib/creation-models";
import { createModelChannel, defaultConfig } from "@/stores/use-config-store";

const channel = createModelChannel({
    id: "scope", name: "ModelScope", apiKey: "fake-test-only", models: ["chat", "paint", "film"],
    modelProfiles: [{ model: "chat", capability: "text", protocol: "chat-completion" },
        { model: "paint", capability: "image", protocol: "modelscope-image" },
        { model: "film", capability: "video", protocol: "modelscope-video" }],
});
const config = { ...defaultConfig, channels: [channel] };
const catalog = { connected: true, models: [{ model: "demo", efforts: [], imageInput: false }] };
test("对话与生图独立选择，四种组合和两种接口", () => {
    const chat = creationModels(config, catalog, "assistant");
    const image = creationModels(config, catalog, "image");
    expect(chat.map(x => x.value)).toEqual(["codex:demo", "scope::chat"]);
    expect(image.map(x => x.value)).toEqual(["codex:demo", "scope::paint"]);
    expect(chat.flatMap(c => image.map(i => [isCodexModel(c.value), isCodexModel(i.value)])))
        .toEqual([[true, true], [true, false], [false, true], [false, false]]);
});
test("断开授权、无密钥、停用与同名模型", () => {
    expect(creationModels(config, { ...catalog, connected: false }, "image").map(x => x.value)).toEqual(["scope::paint"]);
    const channels = [channel, { ...channel, id: "two" }, { ...channel, id: "empty", apiKey: "" }, { ...channel, id: "off", enabled: false }];
    const choices = creationModels({ ...config, channels }, undefined, "assistant");
    expect(choices.filter(x => !x.disabled).map(x => x.value)).toEqual(["scope::chat", "two::chat"]);
    expect(isCodexModel("codex::demo")).toBe(false);
});

test("提示词可用，引用的文字或媒体不得静默丢弃", () => {
    const input = { textCount: 1, imageCount: 0, videoCount: 0, audioCount: 0, characterCount: 0 };
    expect(codexImageInputError(input)).toBe("");
    expect(codexImageInputError(input, false)).toBeTruthy();
    expect(codexImageInputError({ ...input, textCount: 2 })).toBeTruthy();
    expect(codexImageInputError({ ...input, imageCount: 1 })).toBeTruthy();
});

test("多个 Codex 对话模型只提供一个生图入口，保留指定的执行模型", () => {
    const inventory = { connected: true, models: [...catalog.models, { model: "other", efforts: [], imageInput: true }] };
    expect(creationModels(config, inventory, "assistant").map(c => c.value)).toEqual(["codex:demo", "codex:other", "scope::chat"]);
    expect(creationModels(config, inventory, "image", "codex:other").map(c => c.value)).toEqual(["codex:other", "scope::paint"]);
});

test("单图编辑须明确支持输入，多图及混合引用禁止提交", () => {
    const input = { textCount: 1, imageCount: 1, videoCount: 0, audioCount: 0, characterCount: 0 };
    expect(codexImageInputError(input, true, true)).toBe("");
    for (const key of Object.keys(input)) {
        expect(codexImageInputError({ ...input, [key]: 2 }, true, true)).toBeTruthy();
    }
});
