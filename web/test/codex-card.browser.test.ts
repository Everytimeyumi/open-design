import { expect, test } from "bun:test";
import { chromium } from "playwright";

/** 独立浏览器和合成设备码，测试不依赖真实登录或本机后端。 */
test("设备码仅发起端可见，取消、成功和退出都清除显示", async () => {
    const bundle = await Bun.build({
        entrypoints: [import.meta.dir + "/fixtures/codex-card-harness.tsx"],
        target: "browser",
        define: {
            "process.env.NODE_ENV": '"production"',
            "import.meta.env.VITE_CANVAS_BACKEND_URL": '"/api"',
            "import.meta.env.DEV": "false",
            "import.meta.env.PROD": "true",
        },
    });
    if (!bundle.success) throw new Error(bundle.logs.join("\n"));
    const js = await bundle.outputs.find(file => file.path.endsWith(".js"))!.text();
    const browser = await chromium.launch({ headless: true });
    try {
        const ctx = await browser.newContext();
        let state = "disconnected";
        let starts = 0;
        const calls: string[] = [];
        await ctx.route("**/*", async route => {
            const request = route.request();
            const url = new URL(request.url());
            if (url.origin !== "http://127.0.0.1") return route.abort();
            if (url.pathname === "/") return route.fulfill({ contentType: "text/html", body: '<!doctype html><meta charset="utf-8"><div id="app"></div><script src="/app.js"></script>' });
            if (url.pathname === "/app.js") return route.fulfill({ contentType: "application/javascript", body: js });
            if (url.pathname === "/api/assistant/ui-session") return route.fulfill({ json: { code: 0, data: { token: "fake-session" } } });
            if (request.method() !== "POST" || request.headers()["x-opendesign-ui-session"] !== "fake-session") return route.abort();
            const action = url.pathname.split("/").pop();
            if (action === "chat" || action === "image") {
                calls.push(url.pathname);
                if (action === "chat") return route.fulfill({ status: 404, json: { code: 404 } });
                if (request.postDataJSON().confirmed !== true) return route.abort();
                return route.fulfill({ json: { code: 0, data: { png: "AAAA", verified: false } } });
            }
            if (action === "inventory") return route.fulfill({ json: { code: 0, data: {
                connected: true, models: [{ model: "sample", efforts: ["low", "high"], speeds: ["fast"], imageInput: true }],
                windows: [{ usedPercent: 30, windowDurationMins: 300 }],
            } } });
            if (action === "start") { starts++; state = "pending"; }
            if (action === "cancel" || action === "logout") state = "disconnected";
            return route.fulfill({ json: { code: 0, data: { state, ...(action === "start" ? { userCode: "FAKE-TEST" } : {}) } } });
        });
        const page = await ctx.newPage();
        page.setDefaultTimeout(4000);
        await page.goto("http://127.0.0.1/");
        const button = (name: string) => page.getByRole("button", { name });
        const code = page.getByText("FAKE-TEST");
        await button("设备码登录").click();
        await code.waitFor();
        expect(await page.getByRole("link").getAttribute("href")).toBe("https://auth.openai.com/codex/device");
        const other = await ctx.newPage();
        await other.goto("http://127.0.0.1/");
        await other.getByText("请在原窗口查看设备码。").waitFor({ timeout: 4000 });
        expect(await other.getByText("FAKE-TEST").count()).toBe(0);
        await other.close();
        await button("取消登录").click();
        await button("设备码登录").waitFor();
        expect(await code.count()).toBe(0);
        await button("设备码登录").click();
        await code.waitFor();
        state = "connected";
        await page.getByText(/剩余 70%/).waitFor();
        await page.getByRole("button", { name: "high", exact: true }).click();
        await page.getByRole("button", { name: "fast", exact: true }).click();
        await page.getByText(/加速可能消耗更多额度/).waitFor();
        await button("保存预设").click();
        await page.getByText("已保存在本机").waitFor();
        await page.reload();
        await button("已存预设").click();
        await page.getByRole("button", { name: /sample · high/ }).click();
        await button("更新同名预设").waitFor();
        expect(await page.getByRole("button", { name: "fast", exact: true }).getAttribute("aria-pressed")).toBe("true");
        await button("跟随模型").click();
        await button("更新同名预设").click();
        await page.getByText("已保存在本机").waitFor();
        await button("使用套餐额度").click();
        await page.getByPlaceholder("输入问题或图片创作要求").fill("测试");
        await button("咨询助手").click();
        await page.getByText(/未切换渠道/).waitFor();
        await button("确认生图").click();
        await page.getByText(/仅供预览/).waitFor();
        expect(await button("作为新节点插入画布").count()).toBe(0);
        expect(calls).toEqual(["/api/assistant/codex/chat", "/api/assistant/codex/image"]);
        await page.keyboard.press("Escape");
        await button("退出 Codex").click();
        await button("设备码登录").waitFor();
        expect(await code.count()).toBe(0);
        expect(await page.getByText(/剩余 70%/).count()).toBe(0);
        state = "busy";
        await page.reload();
        await page.getByRole("link", { name: "重新打开授权页" }).waitFor();
        await button("取消登录").click();
        await button("设备码登录").waitFor();
        expect(starts).toBe(2);
    } finally {
        await browser.close();
    }
}, 20000);
