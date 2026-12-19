import { afterEach, beforeEach, describe, expect, spyOn, test } from "bun:test";

/**
 * AskUser 问询闭环的前端边界：流内 question 事件解析、回答回灌请求体、
 * 问询事件总线与用户消息里 @ 引用记号的显示。
 */

const requests: Array<{ url: string; method: string; body: string }> = [];
let answerResponse: () => Response | Promise<Response> = () => new Response(null, { status: 500 });

const { http, apiClient, configureApiRuntime } = await import("@/services/api/request");
const requestRuntime = await import("@/services/api/request");
const {
    AgentTurnFailedError,
    agentAssistantFailureText,
    getAssistantHistory,
    resetAgentUiSession,
} = await import("@/services/api/agent-assistant");
const { streamAgentAnswer } = await import("@/services/api/agent-assistant-question");
const { emitAssistantQuestion, subscribeAssistantQuestion } = await import("@/pages/canvas/canvas-assistant-question");
const { buildAssistantMentionLabels, splitAssistantMentionText } = await import("@/pages/canvas/canvas-assistant-mentions");

let previousFetch: typeof fetch;
let previousBaseURL: string;
let previousDesktopToken: unknown;
let httpGetSpy: ReturnType<typeof spyOn>;
let httpPostSpy: ReturnType<typeof spyOn>;

function streamOf(chunks: string[]): ReadableStream<Uint8Array> {
    const encoder = new TextEncoder();
    return new ReadableStream({
        start(controller) {
            for (const chunk of chunks) controller.enqueue(encoder.encode(chunk));
            controller.close();
        },
    });
}

function chatResponseOf(chunks: string[]): Response {
    return new Response(streamOf(chunks), { status: 200, headers: { "Content-Type": "application/x-ndjson" } });
}

const TURN_END = JSON.stringify({ type: "turn_end", reply: "完成", toolCalls: [], error: null, cancelled: false });
const QUESTIONS = [{ question: "要哪种风格？", header: "风格", options: [{ label: "写实" }, { label: "插画" }] }];

beforeEach(() => {
    previousFetch = globalThis.fetch;
    previousBaseURL = requestRuntime.apiBaseURL;
    previousDesktopToken = apiClient.defaults.headers.common["X-Desktop-Token"];
    configureApiRuntime("http://127.0.0.1:54321/api", "");
    httpPostSpy = spyOn(http, "post").mockImplementation(async () => ({ token: "ui-token", expiresAt: new Date(Date.now() + 1_800_000).toISOString() }) as never);
    httpGetSpy = spyOn(http, "get").mockImplementation(async () => ({}) as never);
    requests.length = 0;
    answerResponse = () => new Response(null, { status: 500 });
    resetAgentUiSession();
    globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === "string" ? input : input instanceof URL ? input.toString() : input.url;
        requests.push({ url, method: init?.method || "GET", body: String(init?.body || "") });
        if (url.includes("/api/assistant/answer")) return answerResponse();
        return new Response("{}", { status: 200 });
    }) as typeof fetch;
});

afterEach(() => {
    resetAgentUiSession();
    globalThis.fetch = previousFetch;
    httpPostSpy.mockRestore();
    httpGetSpy.mockRestore();
    configureApiRuntime(previousBaseURL, String(previousDesktopToken || ""));
    if (previousDesktopToken === undefined) delete apiClient.defaults.headers.common["X-Desktop-Token"];
});

describe("AskUser 问询事件总线", () => {
    test("按画布投递，退订后收不到", () => {
        const seen: string[] = [];
        const off = subscribeAssistantQuestion("canvas-q", (request) => seen.push(`${request.requestId || ""}:${request.questions[0].question}`));
        emitAssistantQuestion("canvas-other", { requestId: "r0", questions: QUESTIONS });
        emitAssistantQuestion("canvas-q", { requestId: "r1", toolCallId: "call-1", questions: QUESTIONS, participant: "leader", agentId: "director", agentName: "导演" });
        off();
        emitAssistantQuestion("canvas-q", { requestId: "r2", questions: QUESTIONS });
        expect(seen).toEqual(["r1:要哪种风格？"]);
        expect(() => emitAssistantQuestion("canvas-none", { questions: QUESTIONS })).not.toThrow();
    });
});

describe("AskUser 问询流与回答回灌", () => {
    test("流内 question 事件解析成问询请求（含持有停泊状态的助手）", async () => {
        answerResponse = () => chatResponseOf([
            JSON.stringify({ type: "question", requestId: "r1", replyId: "r1", toolCallId: "call-1", questions: QUESTIONS, participant: "member", agentId: "agent-2", agentName: "美术" }) + "\n",
            JSON.stringify({ type: "turn_end", reply: "", toolCalls: [], error: null, cancelled: false, pendingQuestion: { requestId: "r1", toolCallId: "call-1", questions: QUESTIONS, participant: "member", agentId: "agent-2", agentName: "美术" } }) + "\n",
        ]);
        const seen: unknown[] = [];
        let ended: unknown = null;
        await streamAgentAnswer("c1", "s1", [{ question: "要哪种风格？", selected: ["写实"], other: null }], {
            onQuestion: (request) => seen.push(request),
            onTurnEnd: (end) => { ended = end; },
        }, { agentId: "agent-2", replyId: "r1" });
        expect(seen).toEqual([{ requestId: "r1", toolCallId: "call-1", questions: QUESTIONS, participant: "member", agentId: "agent-2", agentName: "美术" }]);
        expect((ended as { pendingQuestion?: unknown } | null)?.pendingQuestion).toEqual({ requestId: "r1", toolCallId: "call-1", questions: QUESTIONS, participant: "member", agentId: "agent-2", agentName: "美术" });
    });

    test("回答请求体携带画布、会话、逐题答案与停泊回复标识", async () => {
        answerResponse = () => chatResponseOf([`${TURN_END}\n`]);
        await streamAgentAnswer("c1", "s1", [{ question: "要哪种风格？", selected: ["写实"], other: null }], {}, { agentId: "agent-2", replyId: "r1" });
        await streamAgentAnswer("c1", "s1", [], {}, { agentId: "director", replyId: "r2", cancel: true });
        const bodies = requests.filter((item) => item.url.endsWith("/api/assistant/answer")).map((item) => JSON.parse(item.body));
        expect(bodies).toEqual([
            { canvasId: "c1", sessionId: "s1", answers: [{ question: "要哪种风格？", selected: ["写实"], other: null }], agentId: "agent-2", replyId: "r1" },
            { canvasId: "c1", sessionId: "s1", answers: [], cancel: true, agentId: "director", replyId: "r2" },
        ]);
    });

    test("没有结算事件或终态报错都算失败，失败原因可读", async () => {
        answerResponse = () => chatResponseOf([`{"type":"text_delta","delta":"半截"}\n`]);
        await expect(streamAgentAnswer("c1", "s1", [], {})).rejects.toThrow("没有完整结束");
        answerResponse = () => chatResponseOf([`${JSON.stringify({ type: "turn_end", error: "failed", errorReason: "question_not_parked" })}\n`]);
        const error = await streamAgentAnswer("c1", "s1", [], {}).catch((caught: unknown) => caught);
        expect(error).toBeInstanceOf(AgentTurnFailedError);
        expect((error as Error).message).toContain("没有待回答的问题");
        expect(agentAssistantFailureText("question_pending")).toContain("问询卡片");
        answerResponse = () => new Response(JSON.stringify({ reason: "answer_mismatch" }), { status: 409 });
        await expect(streamAgentAnswer("c1", "s1", [], {})).rejects.toThrow("回答与待回答的问题不一致");
    });

    test("新消息撞上停泊问询时给出可操作的提示", () => {
        expect(agentAssistantFailureText("question_pending", "兜底")).toBe("助手还在等你回答上一个问题，请先在问询卡片里选择或取消。");
    });

    test("读取历史时保留停泊问询，刷新后据此恢复卡片", async () => {
        httpGetSpy.mockImplementationOnce(async () => ({
            sessionId: "s1",
            turns: [],
            pendingQuestion: { requestId: "r1", toolCallId: "call-1", questions: QUESTIONS, participant: "leader", agentId: "director" },
        }) as never);
        const history = await getAssistantHistory("c1", "s1");
        expect(history.pendingQuestion).toEqual({ requestId: "r1", toolCallId: "call-1", questions: QUESTIONS, participant: "leader", agentId: "director" });
        httpGetSpy.mockImplementationOnce(async () => ({ sessionId: "s1", turns: [] }) as never);
        expect((await getAssistantHistory("c1", "s1")).pendingQuestion).toBeNull();
    });
});

describe("用户消息里的 @ 引用显示", () => {
    test("节点与素材库的记号换成真实名字，取不到的按种类给通用称呼", () => {
        const labels = buildAssistantMentionLabels(
            [{ id: "node-1", nodeId: "node-1", kind: "image", label: "图片1", title: "雨夜海报", active: true, mentionToken: "@[node:node-1]" } as never],
            [{ id: "node-2", title: "分镜 02" } as never],
            [{ id: "asset-1", title: "角色母版" } as never],
        );
        expect(labels.get("node:node-1")).toBe("雨夜海报");
        expect(labels.get("node:node-2")).toBe("分镜 02");
        expect(labels.get("asset:asset-1")).toBe("角色母版");
        const parts = splitAssistantMentionText("@[node:node-2c0ff0686522aa19test] 你好 @[asset:asset-1] @[node:node-2] @[file:x] @[memory:m] 结束", new Map([["asset:asset-1", "角色母版"], ["node:node-2", "分镜 02"]]));
        expect(parts).toEqual([
            { type: "mention", text: "节点", token: "@[node:node-2c0ff0686522aa19test]" },
            { type: "text", text: " 你好 " },
            { type: "mention", text: "角色母版", token: "@[asset:asset-1]" },
            { type: "text", text: " " },
            { type: "mention", text: "分镜 02", token: "@[node:node-2]" },
            { type: "text", text: " " },
            { type: "mention", text: "文件", token: "@[file:x]" },
            { type: "text", text: " " },
            { type: "mention", text: "记忆", token: "@[memory:m]" },
            { type: "text", text: " 结束" },
        ]);
    });

    test("没有记号的普通文本原样返回", () => {
        expect(splitAssistantMentionText("普通消息")).toEqual([{ type: "text", text: "普通消息" }]);
        expect(splitAssistantMentionText("")).toEqual([]);
    });
});
