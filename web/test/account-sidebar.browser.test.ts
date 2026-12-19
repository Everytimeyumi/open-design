import { afterAll, beforeAll, beforeEach, expect, test } from "bun:test";
import { existsSync, readFileSync } from "node:fs";
import { chromium, type Browser } from "playwright";
import { createModelChannel, defaultConfig } from "@/stores/use-config-store";
import { readAppGlobalsSource } from "./helpers/app-styles";

let browser: Browser;
let server: ReturnType<typeof Bun.serve>;
const version = readFileSync(new URL("../../VERSION", import.meta.url), "utf8").trim();

function createGate() {
    let enteredResolve!: () => void;
    let releaseResolve!: () => void;
    const entered = new Promise<void>((resolve) => { enteredResolve = resolve; });
    const released = new Promise<void>((resolve) => { releaseResolve = resolve; });
    return {
        enter: () => {
            enteredResolve();
            return released;
        },
        entered,
        release: () => releaseResolve(),
    };
}

let legacyConnectionCalls = 0;
let blockCuratedRemote = false;
let curatedGate = createGate();
let failCuratedRemote = false;
let failNpmSearch = false;

beforeEach(() => {
    legacyConnectionCalls = 0;
    blockCuratedRemote = false;
    curatedGate.release();
    curatedGate = createGate();
    failCuratedRemote = false;
    failNpmSearch = false;
});

beforeAll(async () => {
    const build = await Bun.build({
        entrypoints: [import.meta.dir + "/fixtures/account-sidebar-harness.tsx"],
        target: "browser",
        define: {
            __APP_VERSION__: JSON.stringify(version),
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
                const globalsCssPath = Bun.resolveSync("../src/styles/globals.css", import.meta.dir);
                builder.onResolve({ filter: /\?url$/ }, (args) => ({ path: args.path, namespace: "test-url" }));
                builder.onLoad({ filter: /.*/, namespace: "test-url" }, () => ({ contents: 'export default "";', loader: "js" }));
                builder.onResolve({ filter: /^@\/.*\?raw$/ }, (args) => ({ path: Bun.resolveSync("../src/" + args.path.slice(2, -4), import.meta.dir), namespace: "test-raw" }));
                builder.onLoad({ filter: /.*/, namespace: "test-raw" }, async (args) => ({
                    contents: `export default ${JSON.stringify(args.path === globalsCssPath ? readAppGlobalsSource() : await Bun.file(args.path).text())};`,
                    loader: "js",
                }));
                builder.onResolve({ filter: /^@\/components\/model-logo$/ }, () => ({ path: "model-logo", namespace: "test-icons" }));
                builder.onLoad({ filter: /.*/, namespace: "test-icons" }, () => ({ contents: "export function ModelLogo() { return null; }", loader: "js" }));
                builder.onResolve({ filter: /^@\// }, (args) => ({ path: Bun.resolveSync("../src/" + args.path.slice(2), import.meta.dir) }));
            },
        }],
    });
    if (!build.success) throw new Error(build.logs.join("\n"));
    const js = await build.outputs.find((output) => output.path.endsWith(".js"))!.text();
    const css = (await build.outputs.find((output) => output.path.endsWith(".css"))?.text()) || "";
    const ok = (data: unknown) => Response.json({ code: 0, data });
    const savedConfig = {
        ...defaultConfig,
        channels: [createModelChannel({ id: "opendesign", pinned: true, enabled: true, models: ["gpt-6-astra"], modelProfiles: [{ model: "gpt-6-astra", capability: "text", protocol: "chat-completion" }] })],
    };

    server = Bun.serve({
        port: 0,
        async fetch(req) {
            const url = new URL(req.url);
            const path = url.pathname;
            if (path === "/harness.js") return new Response(js, { headers: { "Content-Type": "application/javascript" } });
            if (path === "/harness.css") return new Response(css, { headers: { "Content-Type": "text/css" } });
            // 官方算力连接流程已删除：任何残留调用都记录并以 404 失败，测试断言计数为 0。
            if (path.includes("/opendesign/connection")) {
                legacyConnectionCalls += 1;
                return Response.json({ code: 404, msg: "not found" }, { status: 404 });
            }
            if (path.includes("model-config")) {
                if (req.method === "GET") return ok({ config: savedConfig, revision: 1 });
                return ok({ saved: true, revision: 2 });
            }
            if (path === "/api/plugins/market/curated") {
                if (url.searchParams.get("cached") === "1") {
                    return ok({ items: [] });
                }
                if (blockCuratedRemote) {
                    blockCuratedRemote = false;
                    await curatedGate.enter();
                }
                if (failCuratedRemote) {
                    return Response.json({ code: 502, msg: "测试推荐源暂不可用" }, { status: 502 });
                }
                return ok({
                    items: [{ id: "demo-curated", packageName: "demo-curated", name: "精选演示插件", description: "用于验证冷启动加载态", version: "0.1.0", recommended: true }],
                });
            }
            if (path === "/api/plugins/market/search") {
                if (failNpmSearch) {
                    return Response.json({ code: 502, msg: "社区搜索暂不可用" }, { status: 502 });
                }
                return ok({ items: [] });
            }
            if (path.startsWith("/api/")) return ok({ items: [], plugins: [], states: {} });
            return new Response('<html><meta name="viewport" content="width=device-width"><link rel="stylesheet" href="/harness.css"><div id="root"></div><script type="module" src="/harness.js"></script></html>', {
                headers: { "Content-Type": "text/html" },
            });
        },
    });
    const executablePath = [process.env.CHROME_PATH, "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"].find((p): p is string => Boolean(p && existsSync(p)));
    browser = await chromium.launch({ executablePath, headless: true });
}, 60000);

afterAll(async () => {
    curatedGate.release();
    server?.stop(true);
    await browser?.close();
}, 30000);

test("sidebar account button opens general settings without connection requests; changelog and channel management work", async () => {
    const page = await browser.newPage({ viewport: { width: 960, height: 760 } });
    try {
        await page.emulateMedia({ reducedMotion: "reduce" });
        await page.goto(server.url.toString());
        const trigger = page.getByRole("button", { name: "账户设置", exact: true });
        await trigger.waitFor();
        expect(legacyConnectionCalls).toBe(0);

        await trigger.click();
        const modal = page.locator(".account-settings-modal");
        await modal.waitFor();

        // 默认落在通用设置；账号连接/余额入口已随连接流程一起删除。
        expect(await modal.getByRole("button", { name: "通用设置" }).getAttribute("aria-current")).toBe("page");
        expect(await modal.getByRole("button", { name: "账号与余额" }).count()).toBe(0);
        expect(await modal.getByRole("button", { name: /^登\s*录$/ }).count()).toBe(0);
        expect(await modal.innerText()).toContain(version);

        await modal.getByRole("button", { name: /查看更新日志/ }).click();
        const changelogDialog = page.locator(".app-changelog-modal .ant-modal");
        await changelogDialog.waitFor();
        expect(await changelogDialog.innerText()).toContain(version);
        await changelogDialog.locator(".ant-modal-close").click();
        await changelogDialog.waitFor({ state: "hidden" });

        // 模型页只保留静态说明和渠道管理入口，不再有连接同步/重试。
        await modal.getByRole("button", { name: "模型", exact: true }).click();
        await modal.getByText("在渠道设置中配置官方算力密钥与模型").waitFor();
        expect(await modal.getByRole("button", { name: "重试同步", exact: true }).count()).toBe(0);
        await modal.getByRole("button", { name: "管理渠道", exact: true }).click();
        await modal.waitFor({ state: "hidden" });
        expect(await page.getByTestId("router-location").textContent()).toBe("/settings?section=channels");

        // 重新打开回到通用设置，而不是停留在上次的模型页。
        await trigger.click();
        await modal.waitFor();
        expect(await modal.getByRole("button", { name: "通用设置" }).getAttribute("aria-current")).toBe("page");
        expect(legacyConnectionCalls).toBe(0);
    } finally {
        await page.close();
    }
}, 30000);

test("unconfigured social links stay disabled and diagnostics remains available", async () => {
    const page = await browser.newPage({ viewport: { width: 960, height: 760 } });
    try {
        await page.emulateMedia({ reducedMotion: "reduce" });
        await page.goto(server.url.toString());
        await page.getByRole("button", { name: "联系我们" }).click();
        const contacts = page.getByRole("group", { name: "联系方式" });
        await contacts.waitFor();
        expect(await contacts.locator("a").count()).toBe(0);
        expect(await page.getByRole("img", { name: "个人微信二维码" }).count()).toBe(0);
        for (const name of ["openDesign 官网待配置", "openDesign GitHub 待配置", "微信二维码待确认", "X 主页待配置"]) {
            expect(await page.getByRole("button", { name, exact: true }).isDisabled()).toBe(true);
        }
        await page.getByRole("button", { name: "导出诊断包", exact: true }).click();
        await page.waitForFunction(() => document.querySelector('[data-testid="router-location"]')?.textContent === "/settings?section=diagnostics");
        expect(await page.getByTestId("router-location").textContent()).toBe("/settings?section=diagnostics");
    } finally {
        await page.close();
    }
}, 30000);

test("collapsing sidebar resets expanded social links without stealing focus from the collapse button", async () => {
    const page = await browser.newPage({ viewport: { width: 960, height: 760 } });
    try {
        await page.emulateMedia({ reducedMotion: "reduce" });
        await page.goto(server.url.toString());
        await page.getByRole("button", { name: "联系我们" }).click();
        await page.getByRole("button", { name: "收起联系方式" }).waitFor();

        const collapseBtn = page.getByRole("button", { name: "切换侧栏收起" });
        await collapseBtn.click();
        expect(await collapseBtn.evaluate((el) => document.activeElement === el)).toBe(true);

        await collapseBtn.click();
        const contactBtn = page.getByRole("button", { name: "联系我们" });
        expect(await contactBtn.getAttribute("aria-expanded")).toBe("false");
    } finally {
        await page.close();
    }
}, 30000);

test("plugin market keeps loading on empty cache, clears curated error after recovery, and isolates npm search errors", async () => {
    blockCuratedRemote = true;
    const page = await browser.newPage({ viewport: { width: 960, height: 760 } });
    try {
        await page.goto(new URL("/market", server.url).toString());
        await curatedGate.entered;
        await page.getByText("正在读取插件…").waitFor();
        expect(await page.locator(".plugin-market").innerText()).not.toContain("暂无推荐插件");

        curatedGate.release();
        await page.getByText("精选演示插件").waitFor();

        failCuratedRemote = true;
        await page.getByRole("combobox", { name: "安装下载源" }).click();
        await page.locator(".ant-select-item-option-content").filter({ hasText: /npmjs\.org/ }).click();
        await page.getByRole("alert").filter({ hasText: "测试推荐源暂不可用" }).waitFor();

        failCuratedRemote = false;
        await page.getByRole("combobox", { name: "安装下载源" }).click();
        await page.locator(".ant-select-item-option-content").filter({ hasText: /npmmirror/ }).click();
        await page.waitForFunction(() => !document.querySelector('[role="alert"]'));
        expect(await page.locator(".plugin-market").innerText()).toContain("精选演示插件");

        failNpmSearch = true;
        await page.getByTestId("market-tab-npm").click();
        await page.getByTestId("market-npm-search-button").click();
        await page.getByRole("alert").filter({ hasText: "社区搜索暂不可用" }).waitFor();

        await page.getByTestId("market-tab-curated").click();
        await page.waitForFunction(() => !document.querySelector('[role="alert"]'));
        expect(await page.locator(".plugin-market").innerText()).toContain("精选演示插件");
    } finally {
        await page.close();
    }
}, 30000);

test("general settings keep the task completion sound and appearance choice across modal reopen", async () => {
    const page = await browser.newPage({ viewport: { width: 960, height: 760 } });
    try {
        await page.emulateMedia({ reducedMotion: "reduce" });
        await page.goto(server.url.toString());
        const trigger = page.getByRole("button", { name: "账户设置", exact: true });
        await trigger.click();
        const modal = page.locator(".account-settings-modal");
        await modal.waitFor();

        // 任务完成提示音默认关闭，切换后立即生效并写入本地偏好。
        const soundSwitch = modal.getByRole("switch", { name: "任务完成提示音" });
        await soundSwitch.waitFor();
        expect(await soundSwitch.getAttribute("aria-checked")).toBe("false");
        await soundSwitch.click();
        expect(await soundSwitch.getAttribute("aria-checked")).toBe("true");

        await modal.locator(".account-appearance-control").getByText("深色").click();
        await page.waitForFunction(() => document.documentElement.classList.contains("dark"));

        // 切到模型页后关闭再打开：回到通用设置，偏好保持不变。
        await modal.getByRole("button", { name: "模型", exact: true }).click();
        await modal.locator(".ant-modal-close").click();
        await modal.waitFor({ state: "hidden" });
        await trigger.click();
        await modal.waitFor();
        expect(await modal.getByRole("button", { name: "通用设置" }).getAttribute("aria-current")).toBe("page");
        expect(await modal.getByRole("switch", { name: "任务完成提示音" }).getAttribute("aria-checked")).toBe("true");
        expect(await page.evaluate(() => document.documentElement.classList.contains("dark"))).toBe(true);

        await modal.locator(".account-appearance-control").getByText("浅色").click();
        await page.waitForFunction(() => !document.documentElement.classList.contains("dark"));
        expect(legacyConnectionCalls).toBe(0);
    } finally {
        await page.close();
    }
}, 30000);