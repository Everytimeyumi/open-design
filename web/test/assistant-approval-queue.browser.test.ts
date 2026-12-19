import { afterAll, beforeAll, beforeEach, expect, test } from "bun:test";
import { existsSync } from "node:fs";
import { chromium, type Browser } from "playwright";

// 审批弹窗的端到端验收：
// - 实时回合的待确认提案自动弹窗；
// - 历史回合只保留卡片上的手动入口，不自动弹；
// - 取消只写 dismissed，卡片仍显示生成按钮，不显示「先不用」；
// - 卡片可以再次打开同一项审批；
// - 调整要求把提示词放回输入框并聚焦。

let browser: Browser, server: ReturnType<typeof Bun.serve>;
let turns: Record<string, any>[];
let stream: ReadableStreamDefaultController<Uint8Array> | null;
let chats = 0;

const proposal = (id: string) => ({
    proposalId: id,
    kind: "image",
    nodeIds: [id],
    model: "图片模型",
    modelKey: "channel::image",
});
const turn = (id: string) => ({
    turnId: id,
    userText: `请求${id}`,
    selectedNodeIds: [],
    reply: `方案${id}`,
    toolCalls: [],
    change: null,
    proposals: [proposal(id)],
    error: null,
    cancelled: false,
    createdAt: "2026-10-18",
});

beforeEach(() => {
    turns = [turn("old")];
    stream = null;
    chats = 0;
});

beforeAll(async () => {
    const build = await Bun.build({ entrypoints: [import.meta.dir + "/fixtures/assistant-approval-queue-harness.tsx"], target: "browser", define: {
        "import.meta.env.DEV": "false", "import.meta.env.PROD": "true", "import.meta.env.MODE": '"production"', "import.meta.env.VITE_CANVAS_LOCAL_MODE": '"true"',
        "import.meta.env.VITE_CANVAS_BACKEND_URL": '"/api"', "process.env.NODE_ENV": '"production"',
    }, plugins: [{ name: "test-source", setup(builder) {
        builder.onResolve({ filter: /^@\/components\/model-logo$/ }, () => ({ path: "model-logo", namespace: "test-icons" }));
        builder.onLoad({ filter: /.*/, namespace: "test-icons" }, () => ({ contents: "export function ModelLogo() { return null; }", loader: "js" }));
        builder.onResolve({ filter: /^@\// }, args => ({ path: Bun.resolveSync("../src/" + args.path.slice(2), import.meta.dir) }));
    } }] });
    if (!build.success) throw new Error(build.logs.join("\n"));
    const js = await build.outputs.find(output => output.path.endsWith(".js"))!.text();
    const css = await build.outputs.find(output => output.path.endsWith(".css"))?.text() || "";
    const ok = (data: unknown) => Response.json({ code: 0, data });
    server = Bun.serve({ port: 0, async fetch(req) {
        const path = new URL(req.url).pathname;
        if (path === "/harness.js") return new Response(js, { headers: { "content-type": "application/javascript" } });
        if (path === "/harness.css") return new Response(css, { headers: { "content-type": "text/css" } });
        if (path.endsWith("/assistant/ui-session")) return ok({ token: "synthetic", expiresAt: new Date(Date.now() + 1800000).toISOString() });
        if (path.endsWith("/assistant/status")) return ok({ available: true });
        if (path.endsWith("/assistant/sessions")) return ok({ currentSessionId: "s1", sessions: [] });
        if (path.endsWith("/assistant/agents")) return ok({ agents: [] });
        if (path.endsWith("/assistant/history")) return ok({ sessionId: "s1", turns });
        if (path.endsWith("/assistant/chat")) {
            chats++;
            return new Response(new ReadableStream<Uint8Array>({ start(controller) { stream = controller; } }), { headers: { "content-type": "application/x-ndjson" } });
        }
        if (path.startsWith("/api/")) return ok({});
        return new Response('<html><meta name="viewport" content="width=device-width"><link rel="stylesheet" href="/harness.css"><div id="root"></div><script type="module" src="/harness.js"></script></html>', { headers: { "content-type": "text/html" } });
    } });
    const executablePath = [process.env.CHROME_PATH, "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"].find((path): path is string => Boolean(path && existsSync(path)));
    browser = await chromium.launch({ executablePath, headless: true });
}, 60000);

afterAll(async () => { await browser?.close(); server?.stop(true); });

const dialog = (page: any) => page.getByRole("dialog", { name: "确认生成" });
// antd 会给双字按钮插入空格（“取 消”），用正则匹配更稳。
const cancelButton = (page: any) => page.getByRole("button", { name: /^取\s*消$/ });

test("历史回合不自动弹窗，卡片可以手动打开同一项审批，取消后仍能再次打开", async () => {
    const page = await browser.newPage();
    try {
        await page.goto(server.url.toString().replace("localhost", "127.0.0.1"));
        await page.getByText("方案old", { exact: true }).waitFor();
        // 历史回合只保留手动入口。
        expect(await dialog(page).count()).toBe(0);
        const generate = page.getByRole("button", { name: "生成", exact: true });
        expect(await generate.count()).toBe(1);
        await generate.click();
        await dialog(page).waitFor();
        // 取消只写 dismissed：卡片不会变成「先不用」，生成入口仍在。
        await cancelButton(page).click();
        await dialog(page).waitFor({ state: "hidden" });
        expect(await page.getByText("这次没有生成", { exact: true }).count()).toBe(0);
        expect(await page.getByRole("button", { name: "生成", exact: true }).count()).toBe(1);
        // 卡片可以再次打开同一项审批。
        await page.getByRole("button", { name: "生成", exact: true }).click();
        await dialog(page).waitFor();
        await cancelButton(page).click();
        await dialog(page).waitFor({ state: "hidden" });
    } finally { await page.close(); }
}, 30000);

test("实时回合结束后自动弹出审批弹窗，确认走生成执行路径", async () => {
    const page = await browser.newPage();
    try {
        await page.goto(server.url.toString().replace("localhost", "127.0.0.1"));
        await page.getByRole("textbox", { name: "给助手的消息" }).fill("做一个方案");
        await page.getByRole("button", { name: "发送", exact: true }).click();
        for (let i = 0; i < 200 && !stream; i++) await new Promise(resolve => setTimeout(resolve, 10));
        expect(stream).not.toBeNull();
        const fresh = turn("fresh");
        turns.push(fresh);
        stream.enqueue(new TextEncoder().encode(JSON.stringify({ type: "turn_end", ...fresh, sessionId: "s1" }) + "\n"));
        stream.close();
        stream = null;
        // 实时回合的提案自动弹窗。
        await dialog(page).waitFor();
        expect(chats).toBe(1);
        // 弹窗里不出现任何金额字样。
        const body = await dialog(page).textContent();
        for (const word of ["费用", "价格", "计费", "付费", "扣费", "积分", "余额", "报价", "预估"]) {
            expect(body).not.toContain(word);
        }
        await page.getByRole("button", { name: "确认生成", exact: true }).click();
        await page.waitForFunction(() => Boolean((window as any).__approvedProposal));
        expect(await page.evaluate(() => (window as any).__approvedProposal)).toBe("fresh");
    } finally { try { stream?.close(); } catch { /* 已在用例里关闭 */ } await page.close(); }
}, 30000);

test("调整要求把提示词放回输入框", async () => {
    const page = await browser.newPage();
    try {
        await page.goto(server.url.toString().replace("localhost", "127.0.0.1"));
        await page.getByText("方案old", { exact: true }).waitFor();
        await page.getByRole("button", { name: "生成", exact: true }).click();
        await dialog(page).waitFor();
        await page.getByRole("button", { name: "调整要求", exact: true }).click();
        await dialog(page).waitFor({ state: "hidden" });
        const input = page.getByRole("textbox", { name: "给助手的消息" });
        await input.waitFor();
        expect(await input.innerText()).toContain("请调整以下生成方案：");
    } finally { await page.close(); }
}, 30000);
