import { assertCanonicalPlan, type CanonicalPlanOptions, type CanonicalSourceMeta, type CanonicalTimelinePlan } from "@/lib/timeline/timeline-canonical-plan";
import { ApiError, getTransportFailureKind, http, type HttpRequestConfig } from "@/services/api/request";
import type { GenerationTask } from "@/services/api/task-center";
import type { TimelineProject } from "@/types/timeline";
import type { ChannelModelCatalogItem } from "@/lib/channel-model-catalog";
import { useConfigStore, type ModelChannel } from "@/stores/use-config-store";

// The local backend may spend 30 seconds fetching the managed catalog before
// admitting a cloud task. Keep a response margin without retrying submissions.
const TRANSCRIPTION_ADMISSION_TIMEOUT_MS = 35_000;

// 云端转写只走用户自己的渠道：官方算力通道已下线，这里不再向服务端请求托管目录。
const TRANSCRIPTION_ENDPOINT_TYPE = "audio.transcriptions";
const TRANSCRIPTION_MODEL_TOKENS = ["asr", "stt", "whisper", "transcription", "transcriptions", "transcribe"];
const AUDIO_MODEL_TOKENS = ["audio", "tts", "speech", "voice", "music", "sound"];

function transcriptionTransportError(error: unknown, submitting: boolean): unknown {
    const kind = getTransportFailureKind(error);
    if (!kind) return error;
    const cause = error instanceof ApiError ? error.cause : error;
    const timedOut = kind === "timeout";
    return new ApiError(submitting
        ? (timedOut ? "转写提交等待超时，任务可能已创建。请先到任务中心确认状态。" : "转写提交连接中断，任务状态尚未确认。请先到任务中心查看。")
        : (timedOut ? "读取转写模型超时，请检查模型服务后重试。" : "无法连接转写模型服务，请检查模型服务后重试。"),
        { cause, status: error instanceof ApiError ? error.status : undefined });
}

export type TranscriptionModel = ChannelModelCatalogItem & { channelName?: string };

/** 渠道里是否可能出现转写模型：有音频能力的档案，或名字像转写/语音的模型。 */
function channelMayServeTranscription(channel: ModelChannel) {
    if (channel.modelProfiles?.some((profile) => profile.capability === "audio")) return true;
    return channel.models.some((model) => {
        const tokens = new Set(model.trim().toLowerCase().split(/[^a-z0-9]+/u).filter(Boolean));
        return [...TRANSCRIPTION_MODEL_TOKENS, ...AUDIO_MODEL_TOKENS].some((token) => tokens.has(token));
    });
}

/** 可用于云端转写的用户渠道：自己配置了地址和密钥。 */
function configuredUserChannels(): ModelChannel[] {
    return useConfigStore.getState().config.channels.filter((channel) => channel.scope !== "system"
        && channel.enabled !== false
        && channel.baseUrl.trim() !== ""
        && channel.apiKey.trim() !== "");
}

/**
 * 挑出可能提供转写模型的渠道：优先用声明了音频能力的渠道；
 * 一个都没有时退回到全部已配置密钥的渠道，让目录接口自己判断是否支持转写。
 */
function transcriptionChannels(): ModelChannel[] {
    const channels = configuredUserChannels();
    const audioChannels = channels.filter(channelMayServeTranscription);
    return audioChannels.length ? audioChannels : channels;
}

async function fetchChannelTranscriptionModels(channel: ModelChannel, config?: HttpRequestConfig): Promise<TranscriptionModel[]> {
    const result = await http.post<{ models: ChannelModelCatalogItem[] }>("/ai/models", {
        baseUrl: channel.baseUrl,
        apiKey: channel.apiKey,
        apiFormat: channel.apiFormat,
        headers: channel.headers || [],
        // 渠道用插件 JS 接口时，后端改由插件列出模型。
        protocol: channel.interfaceType || undefined,
    }, { timeout: TRANSCRIPTION_ADMISSION_TIMEOUT_MS, ...config });
    return result.models
        .filter(item => item.supportedEndpointTypes?.includes(TRANSCRIPTION_ENDPOINT_TYPE))
        .map(item => ({ ...item, channelName: channel.name || channel.id }));
}

export async function getTranscriptionModels(config?: HttpRequestConfig): Promise<TranscriptionModel[]> {
    try {
        const channels = transcriptionChannels();
        if (!channels.length) {
            throw new ApiError("请先在模型设置里配置支持转写的模型渠道");
        }
        const settled = await Promise.allSettled(channels.map((channel) => fetchChannelTranscriptionModels(channel, config)));
        const failures = settled.filter((item): item is PromiseRejectedResult => item.status === "rejected");
        // 所有渠道都读失败时保留第一个错误，交给统一的传输错误文案处理。
        if (failures.length === settled.length) {
            throw failures[0].reason;
        }
        return settled.flatMap((item) => item.status === "fulfilled" ? item.value : []);
    } catch (error) { throw transcriptionTransportError(error, false); }
}

// 时间线字幕转写任务 API。
// 创建入参与后端 TimelineTranscriptionCreateRequest 保持同名字段，结果由任务中心统一查询。

export type TimelineTranscriptionCreateRequest = {
    model?: string;
    resourceId: string;
    language?: string;
    projectId?: string;
    clientOperationId?: string;
};

export type TimelineTranscriptionResult = {
    segments: TimelineTranscriptionSegment[];
    srt?: string;
    language?: string;
};

export type TimelineTranscriptionSegment = {
    startMs: number;
    endMs: number;
    text: string;
};

export async function createTimelineTranscriptionTask(
    payload: TimelineTranscriptionCreateRequest,
    config?: HttpRequestConfig,
): Promise<GenerationTask> {
    try {
        return await http.post<GenerationTask>("/timeline/transcriptions", payload, { ...(payload.model ? { timeout: TRANSCRIPTION_ADMISSION_TIMEOUT_MS } : {}), ...config });
    } catch (error) { throw transcriptionTransportError(error, true); }
}

// 时间线成片渲染任务 API。
// timeline 直接传 TimelineProject；后端使用同名字段构建渲染输入，未知字段由后端边界忽略。
// 任务完成后由任务中心读取 ResultJSON，并按 TimelineRenderResult 解包。

export type TimelineRenderCreateRequest = {
    projectId: string;
    timeline: TimelineProject;
    options?: CanonicalPlanOptions;
    clientOperationId?: string;
};

export type TimelineRenderResult = {
    resourceId: string;
    fileName?: string;
    size?: number;
    durationMs?: number;
    subtitleSrt?: string;
};

export async function createTimelineRenderTask(
    payload: TimelineRenderCreateRequest,
    config?: HttpRequestConfig,
): Promise<GenerationTask> {
    return http.post<GenerationTask>("/timeline/renders", payload, config);
}

export type TimelineRenderPlanCompileRequest = {
    timeline: TimelineProject;
    sources?: CanonicalSourceMeta[];
    options?: CanonicalPlanOptions;
};

/** 只读规划：不排队、不落盘、不发起请求。失败必须上抛，导出不得改走本地语义编译。 */
export async function compileTimelineRenderPlan(
    payload: TimelineRenderPlanCompileRequest,
    signal?: AbortSignal,
): Promise<CanonicalTimelinePlan> {
    const plan = await http.post<CanonicalTimelinePlan>("/timeline/render-plan", payload, { signal });
    assertCanonicalPlan(plan);
    return plan;
}
