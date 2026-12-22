import { afterAll, beforeAll, expect, test } from "bun:test";
import { existsSync, mkdirSync } from "node:fs";
import { chromium, type Browser, type Page } from "playwright";
import { compileAppStyles } from "./helpers/app-styles";

const shotDirectory = process.env.OPENDESIGN_SHOT_DIR || "/tmp/opendesign-pr-shots/f-04-10";
let browser: Browser;
let server: ReturnType<typeof Bun.serve>;

const OK_TOKEN = "ms-test-ok-1234567890";

const providers = [
    { id: "chat-completion", name: "OpenAI Chat Completions", create: "POST /chat/completions", contentType: "application/json", authType: "bearer", categories: ["text"] },
    { id: "modelscope-image", name: "ModelScope 异步生图", create: "POST /images/generations", poll: "GET /tasks/{taskId}", contentType: "application/json", authType: "bearer", categories: ["image"] },
    { id: "modelscope-video", name: "ModelScope 异步生视频", create: "POST /videos/generations", poll: "GET /tasks/{taskId}", contentType: "application/json", authType: "bearer", categories: ["video"] },
    { id: "modelscope-audio", name: "ModelScope 异步生成音乐", create: "POST /audios/generations", poll: "GET /tasks/{taskId}", contentType: "application/json", authType: "bearer", categories: ["audio"] },
].map((provider) => ({ ...provider, version: "1.0.0", vendor: "openDesign", scopes: ["user.custom-channel"], enabled: true }));

beforeAll(async () => {
    const build = await Bun.build({
        entrypoints: [import.meta.dir + "/fixtures/modelscope-connect-harness.tsx"],
        target: "browser",
        define: {
            "import.meta.env.DEV": "false",
            "import.meta.env.PROD": "true",
            "import.meta.env.MODE": '"production"',
            "import.meta.env.VITE_CANVAS_LOCAL_MODE": '"true"',
            "import.meta.env.VITE_CANVAS_BACKEND_URL": '"/api"',
            "process.env.NODE_ENV": '"production"',
        },
        plugins: [{
            name: "source",
            setup(builder) {
                // model-logo 依赖 Vite 的 import.meta.glob：测试构建替换为内联 SVG 桩，保留回落断言需要的 svg 节点。
                builder.onResolve({ filter: /^@\/components\/model-logo$/ }, () => ({ path: "model-logo-stub", namespace: "test-icons" }));
                builder.onLoad({ filter: /.*/, namespace: "test-icons" }, () => ({
                    contents: 'import { createElement } from "react"; export function ModelLogo({ size = 18 }) { return createElement("svg", { width: size, height: size, viewBox: "0 0 24 24", "aria-hidden": "true" }, createElement("path", { d: "M0 7.967h2.667v2.667H0z", fill: "#36CED0" })); }',
                    loader: "js",
                }));
                builder.onResolve({ filter: /^@\// }, (args) => ({ path: Bun.resolveSync("../src/" + args.path.slice(2), import.meta.dir) }));
                builder.onLoad({ filter: /\.(png|jpe?g|gif|webp|woff2?)$/ }, () => ({ contents: "export default ''", loader: "js" }));
            },
        }],
    });
    if (!build.success) throw new Error(build.logs.join("\n"));
    const js = await build.outputs.find((output) => output.path.endsWith(".js"))!.text();
    const cssOutput = build.outputs.find((output) => output.path.endsWith(".css"));
    const css = await compileAppStyles(cssOutput ? [await cssOutput.text()] : []);
    server = Bun.serve({
        port: 0,
        async fetch(request) {
            const url = new URL(request.url);
            if (url.pathname === "/harness.js") return new Response(js, { headers: { "Content-Type": "application/javascript" } });
            if (url.pathname === "/harness.css") return new Response(css, { headers: { "Content-Type": "text/css" } });
            if (url.pathname === "/api/plugins/catalog") return Response.json({ code: 0, data: { providers }, msg: "ok" });
            if (url.pathname === "/api/ai/modelscope/verify") {
                const body = (await request.json()) as { token?: string };
                const token = body.token || "";
                if (token === "ms-test-invalid") return Response.json({ code: 502, data: null, msg: "令牌无效或已被重置，请重新复制", reason: "modelscope_token_invalid" }, { status: 502 });
                if (token === "ms-test-net") return Response.json({ code: 504, data: null, msg: "网络不通，请重试", reason: "modelscope_timeout" }, { status: 504 });
                if (token === "ms-test-unbound") return Response.json({ code: 502, data: null, msg: "该魔搭账号尚未绑定阿里云账号，绑定后才能使用模型。", reason: "modelscope_alibaba_cloud_unbound" }, { status: 502 });
                await new Promise((resolve) => setTimeout(resolve, 300));
                return Response.json({ code: 0, data: { username: "mock_user", avatarUrl: "" }, msg: "ok" });
            }
            if (url.pathname === "/api/ai/models") {
                const body = (await request.json()) as { apiKey?: string };
                const key = body.apiKey || "";
                if (key === "ms-test-email-catalog") return Response.json({ code: 502, data: null, msg: "该魔搭账号尚未验证邮箱，验证后才能使用模型。", reason: "catalog_email_unverified" }, { status: 502 });
                if (key === "ms-test-unbound-catalog") return Response.json({ code: 502, data: null, msg: "该魔搭账号尚未绑定阿里云账号，绑定后才能使用模型。", reason: "catalog_alibaba_cloud_unbound" }, { status: 502 });
                if (key === OK_TOKEN) await new Promise((resolve) => setTimeout(resolve, 700));
                return Response.json({
                    code: 0,
                    data: { models: [{ id: "Qwen/Qwen3.5-35B-A3B", displayName: "Qwen3.5 35B A3B", modelType: "text" }] },
                    msg: "ok",
                });
            }
            if (url.pathname.startsWith("/api/")) return Response.json({ code: 0, data: {}, msg: "ok" });
            const dark = url.searchParams.get("theme") === "dark";
            return new Response(`<html class="${dark ? "dark" : ""}"><meta name="viewport" content="width=device-width"><link rel="stylesheet" href="/harness.css"><body class="app-product-overlays"><div id="root" class="app-product-workspace"></div><script type="module" src="/harness.js"></script></body></html>`, { headers: { "Content-Type": "text/html" } });
        },
    });
    const executablePath = [process.env.CHROME_PATH, "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"].find((path): path is string => Boolean(path && existsSync(path)));
    browser = await chromium.launch({ executablePath, headless: true });
    mkdirSync(shotDirectory, { recursive: true });
}, 180000);

afterAll(async () => {
    server?.stop(true);
    await browser?.close();
}, 60000);

type OpenedLinks = { __openedLinks: string[] };
const openedLinks = (page: Page) => page.evaluate(() => (window as unknown as OpenedLinks).__openedLinks);

async function openEditor(scenario: string) {
    const page = await browser.newPage({ viewport: { width: 1120, height: 900 }, deviceScaleFactor: 1 });
    await page.addInitScript(() => {
        const w = window as unknown as { __openedLinks: string[]; opendesign?: { main?: { DesktopApp?: { OpenModelScopeURL?: (url: string) => Promise<void> } } } };
        w.__openedLinks = [];
        w.opendesign = { main: { DesktopApp: { OpenModelScopeURL: async (url) => { w.__openedLinks.push(url); } } } };
    });
    await page.goto(server.url.toString() + `?scenario=${scenario}`);
    return page;
}

async function selectModelScope(page: Page) {
    await page.locator(".model-service-provider").filter({ hasText: "ModelScope" }).click();
    await page.locator(".modelscope-connect-card").waitFor();
}

test("new connection: static binding hint, open token page, verify then auto-read models", async () => {
    const page = await openEditor("new");
    try {
        await selectModelScope(page);
        await page.getByText("连接你的魔搭账号").waitFor();
        await page.getByText("使用模型前，需先在魔搭账号中绑定邮箱并绑定阿里云账号。").waitFor();
        await page.getByRole("button", { name: "如何绑定阿里云账号" }).waitFor();

        await page.getByRole("button", { name: "打开魔搭获取令牌" }).click();
        await page.getByText("已在浏览器打开令牌页，复制后粘贴到下方。").waitFor();
        expect(await openedLinks(page)).toEqual(["https://www.modelscope.cn/my/myaccesstoken"]);
        await page.waitForFunction(() => document.activeElement?.getAttribute("aria-label") === "访问令牌（ms- 开头）");

        const input = page.locator('input[aria-label="访问令牌（ms- 开头）"]');
        await input.fill(OK_TOKEN);
        await input.press("Enter");
        await page.locator(".modelscope-connect-card").getByText("正在验证令牌…").waitFor();
        await page.locator(".modelscope-connect-card .modelscope-connect-badge").waitFor({ timeout: 10000 });
        await page.locator(".modelscope-connect-card").getByText("mock_user").waitFor();
        expect(await page.locator(".modelscope-connect-card .modelscope-connect-masked").textContent()).toBe("ms-test…7890");
        expect(await page.locator('input[aria-label="访问令牌（ms- 开头）"]').count()).toBe(0);

        await page.getByText("选择你要使用的模型").waitFor({ timeout: 10000 });
        await page.getByText("魔搭 · mock_user · 目录已读取").waitFor();
        await page.getByText("Qwen3.5 35B A3B").waitFor();

        await page.getByRole("button", { name: "连接信息", exact: true }).click();
        await page.locator(".modelscope-connect-card .modelscope-connect-badge").waitFor();
        await page.getByRole("button", { name: "打开魔搭账号设置" }).click();
        expect(await openedLinks(page)).toContain("https://modelscope.cn/my/settings/account");
    } finally {
        await page.close();
    }
}, 60000);

test("invalid token keeps typed value and network failure stays retryable", async () => {
    const page = await openEditor("new");
    try {
        await selectModelScope(page);
        const input = page.locator('input[aria-label="访问令牌（ms- 开头）"]');
        await input.fill("ms-test-invalid");
        await page.locator(".modelscope-token-row button").click();
        await page.locator(".model-service-feedback").getByText("令牌无效或已被重置，请重新复制。").waitFor();
        await page.locator(".modelscope-connect-card").getByText("令牌无效或已被重置，请重新复制。").waitFor();
        expect(await input.inputValue()).toBe("ms-test-invalid");

        await input.fill("ms-test-net");
        await page.locator(".modelscope-token-row button").click();
        await page.locator(".model-service-feedback").getByText("网络不通，请重试。").waitFor();
        expect(await input.isDisabled()).toBe(false);
        expect(await input.inputValue()).toBe("ms-test-net");
    } finally {
        await page.close();
    }
}, 60000);

test("binding issues show guidance with links and never blame the token", async () => {
    const page = await openEditor("new");
    try {
        await selectModelScope(page);
        const input = page.locator('input[aria-label="访问令牌（ms- 开头）"]');
        await input.fill("ms-test-unbound");
        await page.locator(".modelscope-token-row button").click();
        const feedback = page.locator(".model-service-feedback");
        await feedback.getByText("该魔搭账号尚未绑定阿里云账号，绑定后才能使用模型。").waitFor();
        await feedback.getByRole("button", { name: "打开魔搭账号设置" }).waitFor();
        expect(await feedback.getByText("令牌无效或已被重置").count()).toBe(0);
        await page.locator(".modelscope-connect-card").getByText("连接你的魔搭账号").waitFor();

        await input.fill("ms-test-email-catalog");
        await page.locator(".modelscope-token-row button").click();
        await feedback.getByText("该魔搭账号尚未验证邮箱，验证后才能使用模型。").waitFor();
        await feedback.getByRole("button", { name: "查看阿里云绑定说明" }).waitFor();
        await page.locator(".modelscope-connect-card .modelscope-connect-badge").waitFor({ timeout: 10000 });
        await feedback.getByRole("button", { name: "打开魔搭账号设置" }).click();
        expect(await openedLinks(page)).toContain("https://modelscope.cn/my/settings/account");
    } finally {
        await page.close();
    }
}, 60000);

test("editing a connected channel shows the account card and keeps the token field hidden", async () => {
    const page = await openEditor("edit-connected");
    try {
        await page.getByRole("button", { name: "连接信息", exact: true }).click();
        await page.locator(".modelscope-connect-card").waitFor();
        await page.locator(".modelscope-connect-card").getByText("mock_user").waitFor();
        await page.locator(".modelscope-connect-card .modelscope-connect-badge").waitFor();
        expect(await page.locator(".modelscope-connect-card .modelscope-connect-masked").textContent()).toBe("ms-test…7890");
        expect(await page.locator('input[aria-label="访问令牌（ms- 开头）"]').count()).toBe(0);
        await page.getByText("使用模型前，需先在魔搭账号中绑定邮箱并绑定阿里云账号。").waitFor();
    } finally {
        await page.close();
    }
}, 60000);

test("broken avatar falls back to the ModelScope logo", async () => {
    const page = await openEditor("edit-broken-avatar");
    try {
        await page.getByRole("button", { name: "连接信息", exact: true }).click();
        await page.locator(".modelscope-connect-card .modelscope-connect-row > svg").waitFor({ timeout: 15000 });
        expect(await page.locator(".modelscope-connect-avatar").count()).toBe(0);
    } finally {
        await page.close();
    }
}, 60000);

test("expired channel row shows account status and reconnect focuses the token input", async () => {
    const page = await openEditor("pane-expired");
    try {
        const row = page.locator(".settings-channel").filter({ hasText: "mock_user" });
        await row.waitFor();
        await row.getByText("连接已失效").waitFor();
        await row.locator("h3 > svg").waitFor({ timeout: 15000 });
        expect(await row.locator("img.modelscope-channel-avatar").count()).toBe(0);
        await row.getByRole("button", { name: "重新连接" }).click();
        await page.locator(".modelscope-connect-card").waitFor();
        await page.waitForFunction(() => document.activeElement?.getAttribute("aria-label") === "访问令牌（ms- 开头）");
        await page.getByText("连接你的魔搭账号").waitFor();
        await page.getByText("使用模型前，需先在魔搭账号中绑定邮箱并绑定阿里云账号。").waitFor();
    } finally {
        await page.close();
    }
}, 60000);
