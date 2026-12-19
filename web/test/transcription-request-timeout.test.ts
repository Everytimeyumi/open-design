import { expect, test } from "bun:test";
import { AxiosError } from "axios";
import { apiClient, ApiError } from "@/services/api/request";
import { getTranscriptionModels, createTimelineTranscriptionTask } from "@/services/api/timeline-tasks";
import { isUncertainLocalExecutorSubmit, localExecutorIntentAfterError, nextLocalExecutorClientOperationId } from "@/lib/plugins/builtin/editor/local-executor-session";
import { createModelChannel, defaultConfig, useConfigStore } from "@/stores/use-config-store";

// 官方算力通道已下线：云端转写模型改由用户自己的渠道提供。
const transcriptionChannel = createModelChannel({
    id: "mine",
    name: "我的渠道",
    baseUrl: "https://example.test/v1",
    apiKey: "user-key",
    models: ["whisper-1"],
    modelProfiles: [{ model: "whisper-1", capability: "audio" }],
});

function useTranscriptionChannel(channels = [transcriptionChannel]) {
    useConfigStore.setState({ config: { ...defaultConfig, channels } });
}

function resetConfigStore() {
    useConfigStore.setState({ config: defaultConfig });
}

test("cloud catalog and admission allow the server catalog budget while preserving the signal", async () => {
    const previous = apiClient.defaults.adapter;
    const controller = new AbortController();
    const requests: Array<{ timeout?: number; data?: unknown }> = [];
    apiClient.defaults.adapter = async config => {
        requests.push(config);
        expect(config.timeout).toBe(35_000);
        expect(config.signal).toBe(controller.signal);
        return { status: 200, statusText: "OK", headers: {}, config, data: { code: 0, data: config.url?.endsWith("models") ? { models: [{ id: "hy-asr-3.0-preview", supportedEndpointTypes: ["audio.transcriptions"] }] } : { id: "task", status: "queued" } } };
    };
    useTranscriptionChannel();
    try {
        const models = await getTranscriptionModels({ signal: controller.signal });
        expect(models).toHaveLength(1);
        expect(models[0]?.id).toBe("hy-asr-3.0-preview");
        expect(models[0]?.channelName).toBe("我的渠道");
        expect((await createTimelineTranscriptionTask({ resourceId: "resource", model: "hy-asr-3.0-preview", clientOperationId: "stable-operation" }, { signal: controller.signal })).id).toBe("task");
        expect(requests).toHaveLength(2);
        expect(JSON.parse(String(requests[1].data)).clientOperationId).toBe("stable-operation");
        // 模型目录走用户自己的渠道，不再请求官方算力通道。
        const catalogRequest = JSON.parse(String(requests[0].data));
        expect(catalogRequest.baseUrl).toBe("https://example.test/v1");
        expect(catalogRequest.apiKey).toBe("user-key");
        expect(catalogRequest.apiFormat).toBe("openai");
        expect(catalogRequest.channelId).toBeUndefined();
        expect(catalogRequest.credentialRef).toBeUndefined();
    } finally {
        apiClient.defaults.adapter = previous;
        resetConfigStore();
    }
});

test("timeout is readable Chinese, never auto-retries and preserves uncertain submit identity", async () => {
    const previous = apiClient.defaults.adapter;
    let calls = 0;
    apiClient.defaults.adapter = async config => { calls++; throw new AxiosError("timeout of 35000ms exceeded", "ECONNABORTED", config); };
    useTranscriptionChannel();
    try {
        await expect(getTranscriptionModels()).rejects.toThrow("读取转写模型超时");
        expect(calls).toBe(1);
        let failure: unknown;
        try { await createTimelineTranscriptionTask({ resourceId: "resource", model: "hy-asr-3.0-preview", clientOperationId: "stable-operation" }); } catch (error) { failure = error; }
        expect(failure).toBeInstanceOf(ApiError);
        expect((failure as Error).message).toContain("任务可能已创建");
        expect(isUncertainLocalExecutorSubmit(failure)).toBe(true);
        const intent = localExecutorIntentAfterError({ clientOperationId: "stable-operation", frozenInputKey: "same-input" }, failure);
        expect(nextLocalExecutorClientOperationId(intent, "same-input")).toBe("stable-operation");
        expect(calls).toBe(2);
    } finally {
        apiClient.defaults.adapter = previous;
        resetConfigStore();
    }
});

test("没有可用渠道时给出中文提示，不发请求", async () => {
    const previous = apiClient.defaults.adapter;
    let calls = 0;
    apiClient.defaults.adapter = async config => { calls++; return { status: 200, statusText: "OK", headers: {}, config, data: { code: 0, data: { models: [] } } }; };
    // 只有没有密钥的渠道：没有可用的转写渠道。
    useTranscriptionChannel([createModelChannel({ id: "empty", name: "未配置渠道", baseUrl: "https://example.test/v1", models: ["whisper-1"] })]);
    try {
        await expect(getTranscriptionModels()).rejects.toThrow("请先在模型设置里配置支持转写的模型渠道");
        expect(calls).toBe(0);
    } finally {
        apiClient.defaults.adapter = previous;
        resetConfigStore();
    }
});
