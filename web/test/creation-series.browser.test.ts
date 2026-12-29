import { expect, test } from "bun:test";
import { chromium } from "playwright";

test("系列创作仅提交选中镜头，人工确认后可保留或附样片全部重做", async () => {
    const build = await Bun.build({ entrypoints: [import.meta.dir + "/fixtures/creation-series-harness.tsx"], target: "browser",
        define: { "process.env.NODE_ENV": '"production"', "import.meta.env.VITE_CANVAS_BACKEND_URL": '"/api"',
            "import.meta.env": "{}", "import.meta.env.MODE": '"production"', "import.meta.env.DEV": "false", "import.meta.env.PROD": "true" } });
    if (!build.success) throw new Error(build.logs.join("\n"));
    const js = await build.outputs.find(f => f.path.endsWith(".js"))!.text();
    const browser = await chromium.launch();
    try {
        for (const keep of [true, false]) {
            const page = await browser.newPage();
            page.setDefaultTimeout(5500);
            const counts: number[] = [];
            page.on("pageerror", error => console.error(error.message));
            await page.route("**/*", route => {
                const req = route.request();
                const path = new URL(req.url()).pathname;
                const ok = (data: unknown) => route.fulfill({ json: { code: 0, data } });
                if (path === "/") return route.fulfill({ contentType: "text/html", body: '<meta charset="utf-8"><div id="app"></div><script type="module" src="/app.js"></script>' });
                if (path === "/app.js") return route.fulfill({ contentType: "application/javascript", body: js });
                if (path.endsWith("/ui-session")) return ok({ token: "test-session" });
                if (path.endsWith("/inventory")) return ok({ connected: true, models: [{ model: "test", imageInput: true }] });
                if (path.endsWith("/codex/image")) {
                    const { sources } = req.postDataJSON();
                    counts.push(sources.length);
                    return ok({ verified: counts.length > 2, png: sources[0] });
                }
                return route.abort();
            });
            await page.goto("http://127.0.0.1/");
            const button = (name: string) => page.getByRole("button", { name, exact: true });
            await button("打开面板").click();
            await button("先生成样片").click();
            await page.getByRole("checkbox", { name: "镜头4" }).last().check();
            await button("确认先生成样片 · 本次 2 张").click();
            await page.getByRole("dialog").waitFor({ state: "hidden" });
            await button("2 张待核对").waitFor();
            await button("离开画布").click();
            await button("返回画布").click();
            await button("2 张待核对").waitFor();
            expect(await page.locator("output").innerText()).toBe("0");
            await button("打开面板").click();
            await button("确认回填").first().click();
            await page.locator("output").filter({ hasText: "1" }).waitFor();
            await button("确认回填").first().click();
            const action = keep ? "保留样片并继续" : "作为参考全部重做";
            const n = keep ? 6 : 8;
            await button(action + " · 新增 " + n + " 张").click();
            expect(counts).toEqual([2, 2]);
            await button("确认" + action + " · 本次 " + n + " 张").click();
            await page.locator("output").filter({ hasText: String(n + 2) }).waitFor();
            expect(counts).toEqual([2, 2, ...Array(n).fill(4)]);
            await page.close();
        }
    } finally { await browser.close(); }
}, 40000);
