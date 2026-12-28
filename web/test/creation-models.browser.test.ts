import { expect, test } from "bun:test";
import { chromium } from "playwright";

test("单个选择器可交叉调用两个对话引擎和两个图片引擎", async () => {
    const bundle = await Bun.build({ entrypoints: [import.meta.dir + "/fixtures/creation-models-harness.tsx"],
        target: "browser", define: { "process.env.NODE_ENV": '"production"', "import.meta.env.VITE_CANVAS_BACKEND_URL": '"/api"',
            "import.meta.env.MODE": '"production"', "import.meta.env.DEV": "false", "import.meta.env.PROD": "true" } });
    if (!bundle.success) throw new Error(bundle.logs.join("\n"));
    const js = await bundle.outputs.find(f => f.path.endsWith(".js"))!.text();
    const browser = await chromium.launch({ headless: true });
    try {
        const page = await browser.newPage();
        page.setDefaultTimeout(4500);
        const calls: string[] = [];
        const efforts: unknown[] = [];
        let nodeCalls = 0;
        page.on("pageerror", e => console.error(e.message));
        await page.route("**/*", async route => {
            const req = route.request();
            const path = new URL(req.url()).pathname;
            const ok = (data: unknown) => route.fulfill({ json: { code: 0, data } });
            if (path === "/") return route.fulfill({ contentType: "text/html", body: '<meta charset="utf-8"><div id="app"></div><script type="module" src="/app.js"></script>' });
            if (path === "/app.js") return route.fulfill({ contentType: "application/javascript", body: js });
            if (path.endsWith("/ui-session")) return ok({ token: "fake-session" });
            if (path.endsWith("/inventory")) return ok({ connected: true, models: [{ model: "demo", efforts: [], imageInput: false }, { model: "second", efforts: [], imageInput: false }] });
            if (path.endsWith("/chat")) {
                const body = req.postDataJSON();
                expect(body.schemaVersion).toBe(2);
                if (path.includes("/codex/")) expect(req.headers()["x-opendesign-conversation"]).toBe("2");
                calls.push(path + " " + body.selectedModel);
                return route.fulfill({ body: JSON.stringify({ type: "turn_end", turnId: "synthetic", reply: "test prompt " + calls.length, toolCalls: [] }) + "\n" });
            }
            if (path.endsWith("/image") || path.endsWith("/mock-submit")) {
                const body = req.postDataJSON();
                if (body.message === "node prompt") {
                    nodeCalls++;
                    expect(body).toMatchObject({ agentId: "director", model: "demo", effort: "", confirmed: true, selectedIds: [] });
                    if (nodeCalls === 1) return route.fulfill({ json: { code: 503, reason: "usage_unavailable" } });
                    return ok({ verified: nodeCalls === 3, png: "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=" });
                }
                calls.push(path + " " + body.model);
                expect(body.message || body.prompt).toBe("test prompt " + (calls.length - 1));
                if (path.endsWith("/image")) { expect(body.confirmed).toBe(true); efforts.push(body.effort); }
                return ok({ verified: true, png: "AAAA" });
            }
            return route.abort();
        });
        await page.goto("http://127.0.0.1/");
        const button = (name: string) => page.getByRole("button", { name: new RegExp(name.split("").join("\\s*")) });
        const choose = async (name: string, text: string) => {
            await page.getByRole("combobox", { name }).click();
            await page.locator(".ant-select-dropdown:visible .ant-select-item-option-content").filter({ hasText: text }).first().click();
        };
        for (const chat of ["demo", "chat"]) {
            await choose("助手模型", chat);
            for (const image of ["Codex Image", "paint"]) {
                await button("对话").click();
                await page.locator("output").filter({ hasText: "test prompt " + (chat === "demo" ? (image === "paint" ? 3 : 1) : (image === "paint" ? 7 : 5)) }).waitFor();
                await button("生图").click();
                expect(await page.getByRole("dialog").count()).toBe(0);
                await choose("生图模型", image);
                await page.getByRole("button", { name: /确认生成/ }).click();
                if (image === "Codex Image") {
                    await page.getByText("作为新节点插入画布").waitFor();
                    await page.getByRole("button", { name: /关\s*闭/ }).click();
                }
                await page.getByRole("region", { name: "生成图片" }).waitFor({ state: "hidden" });
            }
        }
        const a = "/api/assistant/codex/chat codex:demo", b = "/api/assistant/chat scope::chat";
        const c = "/api/assistant/codex/image demo", d = "/api/mock-submit scope::paint";
        await button("生图").click();
        await choose("生图模型", "Codex Image");
        await page.getByRole("button", { name: "执行生图的 Codex 模型" }).click();
        await page.getByRole("menuitem", { name: "second" }).click();
        await page.getByText("Codex Image · second", { exact: false }).first().waitFor();
        await page.getByLabel("生图提示词").fill("文".repeat(8001));
        expect(await page.getByRole("button", { name: "确认生成" }).isDisabled()).toBe(true);
        await page.getByRole("button", { name: /关\s*闭/ }).click();
        await button("节点生成").click();
        await page.getByRole("alert").filter({ hasText: "套餐额度" }).waitFor();
        await button("节点生成").click();
        await page.getByRole("alert").filter({ hasText: "未取得可核验" }).waitFor();
        expect(await page.getByText("作为新节点插入画布").count()).toBe(0);
        await button("节点生成").click();
        await page.getByText("作为新节点插入画布").waitFor();
        expect(await page.getByRole("dialog").count()).toBe(0);
        expect(await page.locator("body").getAttribute("data-inserted")).toBeNull();
        await page.getByText("作为新节点插入画布").click();
        await page.locator('body[data-inserted="image/png"]').waitFor();
        expect(nodeCalls).toBe(3);
        expect(efforts).toEqual(["", ""]);
        expect(calls).toEqual([a, c, a, d, b, c, b, d]);
    } finally { await browser.close(); }
}, 30000);
