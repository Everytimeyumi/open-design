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

for (const remember of [false, true]) test(`默认通用助手，团队确认方向，保存项目规范 ${remember}`, async () => {
    const page = await browser.newPage();
    page.setDefaultTimeout(6000);
    try {
        const base = { enabled: true, builtin: true, description: "设计", teamMemberIds: [], toolMode: "edit", skillIds: [], toolIds: ["canvas.get"],
            designInfo: { example: "交付标语和杯身规范", category: "品牌", unavailable: [] } };
        await page.route("**/assistant/agents?*", (route) => {
            const params = new URL(route.request().url()).searchParams;
            const data = params.has("designTeam") ? { memoryEnabled: true,
                projectRule: { choice: "品牌绿", revision: 3, directionVersion: 1, sourceCanvas: "source", sourceRun: "run-original" },
                run: {
                runId: "r1", revision: 2, state: "waiting_user", directions: { A: "林间晨光" },
                outputOptions: ["copy", "identity"],
                stages: [{ key: "copy", task: "写标语", owner: "文案", ready: false },
                    { key: "identity", task: "字标", owner: "品牌", ready: false },
                    { key: "direction", task: "比较方向", owner: "创意总监", version: 1, ready: false }],
            } } : { agents: [
                { ...base, agentId: "od_general", name: "openDesign", kind: "preset" },
                { ...base, agentId: "od_team_brand", name: "品牌设计团队", kind: "team", teamMemberIds: ["od_general"] },
            ] };
            return route.fulfill({ json: { code: 0, data } });
        });
        await page.goto(server.url.toString().replace("localhost", "127.0.0.1") + "?design");
        await page.getByText("方案old", { exact: true }).waitFor();
        const picker = page.getByRole("button", { name: "选择助手" });
        await picker.getByText("openDesign", { exact: true }).waitFor();
        await picker.click();
        await page.getByText("品牌设计团队", { exact: true }).click();
        await page.getByText("助手范围与交付示例").click();
        await page.getByText("示例 · 交付标语和杯身规范").waitFor();
        const selection = page.getByRole("checkbox", { name: /下次推进或返工/ });
        expect(await selection.isChecked()).toBe(false);
        if (!remember) await selection.check();
        const confirm = page.getByRole("button", { name: "确认方向并继续" });
        expect(await confirm.isDisabled()).toBe(true);
        await page.getByText(/项目已保存方向 v3/).click();
        await page.getByText("来源任务 · run-original").waitFor();
        const consent = page.getByRole("checkbox", { name: /保存为项目方向/ });
        expect(await consent.isChecked()).toBe(false);
        if (remember) {
            await consent.check();
            await page.getByText("交付范围 · 全部").click();
            await page.getByRole("checkbox", { name: /写标语/ }).check();
        }
        if (remember) await page.getByRole("button", { name: "选用 A" }).click();
        else await page.getByLabel("选定方向").fill("林间晨光");
        const pending = page.waitForRequest("**/assistant/chat");
        await confirm.click();
        const body = (await pending).postDataJSON();
        expect(body.selectedNodeIds).toEqual(remember ? [] : ["poster"]);
        expect(body.agentId).toBe("od_team_brand");
        expect(body.designAction).toEqual({ kind: "choose", value: remember ? "A · 林间晨光" : "林间晨光", revision: 2, runId: "r1", ...(remember ? { remember, outputs: ["copy"] } : {}) });
        expect(await dialog(page).count()).toBe(0);
    } finally {
        await page.close();
    }
}, 30000);

test("历史修订按需读取，比较时保留未保存草稿", async () => {
    const page = await browser.newPage();
    page.setDefaultTimeout(6000);
    const requests: string[] = [];
    try {
        await page.route("**/assistant/agents/options?*", (route) => {
            const request = route.request();
            requests.push(request.method() + " " + new URL(request.url()).search);
            return route.fulfill({ json: { code: 0, data: {
                revision: 1, baseVersion: 1, changes: { name: "原来的品牌团队", enabled: false },
            } } });
        });
        await page.goto(server.url.toString().replace("localhost", "127.0.0.1") + "templates");
        await page.getByRole("button", { name: "设计模板" }).click();
        await page.getByLabel("显示名称").fill("未保存的新名称");
        await page.getByText("比较个人修订").click();
        expect(requests).toEqual([]);
        await page.getByRole("button", { name: "与当前修订比较" }).click();
        await page.getByText("历史 · 原来的品牌团队").waitFor();
        await page.getByText("当前 · 品牌设计团队").waitFor();
        await page.getByText("历史 · 关闭").waitFor();
        expect(await page.getByLabel("显示名称").inputValue()).toBe("未保存的新名称");
        expect(requests).toEqual(["GET ?profileId=od_team_brand&profileRevision=1"]);
        expect(chats).toBe(0);
    } finally {
        await page.close();
    }
}, 30000);

test("自建团队替换成员，配置冲突保留草稿，空白团队先选负责人和成员", async () => {
    const page = await browser.newPage();
    page.setDefaultTimeout(6000);
    try {
        await page.route("**/assistant/agents/od_team_brand", (route) =>
            route.fulfill({ status: 409, json: { code: 409, msg: "配置已变化，请刷新后重试", reason: "profile_conflict" } }));
        await page.goto(server.url.toString().replace("localhost", "127.0.0.1") + "templates?roster");
        await page.getByRole("button", { name: "设计模板" }).click();
        const choose = async (name: string, option: string) => {
            const field = page.getByRole("combobox", { name, exact: true });
            await page.locator(".ant-select").filter({ has: field }).click();
            const list = await field.getAttribute("aria-controls");
            await page.locator(".ant-select-dropdown").filter({ has: page.locator(`[id="${list}"]`) })
                .getByText(option, { exact: true }).click();
            if (name === "只读成员") await page.keyboard.press("Escape");
        };
        await page.locator(".ant-select-selection-item-remove").click();
        const save = page.getByRole("button", { name: "保存配置" });
        expect(await save.isDisabled()).toBe(true);
        await choose("只读成员", "文案设计师 · od_copy");
        const replacement = page.waitForRequest("**/assistant/agents/od_team_brand");
        await save.click();
        expect((await replacement).postDataJSON()).toMatchObject({
            revision: 2, changes: { lead: "od_creative", members: ["od_copy"] },
        });
        await page.getByText(/配置已变化，请刷新后重试/).waitFor();
        await page.getByText(/待保存：团队席位/).waitFor();
        await page.getByRole("button", { name: "新建设计团队" }).click();
        await page.getByLabel("新模板名称").fill("展览组");
        const create = page.getByRole("button", { name: "确认创建" });
        expect(await create.isDisabled()).toBe(true);
        await choose("负责人", "创意总监 · od_creative");
        await choose("只读成员", "平面设计师 · od_graphic");
        const creation = page.waitForRequest("**/assistant/agents");
        await create.click();
        expect((await creation).postDataJSON()).toEqual({
            schemaVersion: 1, name: "展览组", lead: "od_creative", members: ["od_graphic"],
        });
    } finally {
        await page.close();
    }
}, 30000);

test("模板停用显示差异，恢复默认需确认修订版本", async () => {
    const page = await browser.newPage();
    page.setDefaultTimeout(6000);
    try {
        await page.goto(server.url.toString().replace("localhost", "127.0.0.1") + "templates");
        await page.getByRole("button", { name: "设计模板" }).click();
        await page.getByText("启用模板", { exact: true }).getByRole("switch").click();
        await page.getByText(/待保存：停用/).waitFor();
        const save = page.waitForRequest("**/assistant/agents/od_team_brand");
        await page.getByRole("button", { name: "保存配置" }).click();
        expect((await save).postDataJSON()).toMatchObject({ revision: 2, changes: { enabled: false } });
        await page.getByRole("button", { name: "恢复默认" }).click();
        await page.getByText(/品牌设计团队.*→.*品牌原型/).waitFor();
        const reset = page.waitForRequest("**/assistant/agents/od_team_brand");
        await page.locator(".ant-modal-confirm .ant-btn-primary").click();
        expect((await reset).postDataJSON()).toEqual({ schemaVersion: 1, revision: 2, reset: true });
    } finally {
        await page.close();
    }
}, 30000);

test("模板抽屉保存阶段检查和团队限额，复制保留来源修订", async () => {
    const page = await browser.newPage();
    page.setDefaultTimeout(6000);
    try {
        await page.goto(server.url.toString().replace("localhost", "127.0.0.1") + "templates");
        await page.getByRole("button", { name: "设计模板" }).click();
        await page.getByText(/匹配 2 \/ 2/).waitFor();
        await page.getByRole("checkbox", { name: "仅可用模板" }).check();
        await page.getByText(/匹配 1 \/ 2/).waitFor();
        await page.getByText(/阶段顺序、依赖与检查/).click();
        await page.getByLabel(/确定标语.*交付检查/).fill("标语不含绝对化承诺");
        const limit = page.getByRole("spinbutton").first();
        await limit.fill("1");
        await limit.blur();
        await page.getByText(/本地试跑/).click();
        await page.getByText(/无法跑完全部阶段/).waitFor();
        await page.getByText("检查 · 标语不含绝对化承诺").waitFor();
        await page.getByText("计划", { exact: true }).click();
        await page.getByText("本模式不可用 · canvas.node.update").waitFor();
        await page.getByText(/负责人单独答复/).waitFor();
        await limit.fill("22");
        await limit.blur();
        const saved = page.waitForRequest("**/assistant/agents/od_team_brand");
        await page.getByRole("button", { name: "保存配置" }).click();
        expect((await saved).postDataJSON()).toMatchObject({
            schemaVersion: 1, revision: 2,
            changes: { limits: [22, 40], stageEdits: { copy: { check: "标语不含绝对化承诺" } } },
        });
        await page.getByRole("button", { name: "复制模板" }).click();
        await page.getByLabel("新模板名称").fill("品牌副本");
        const created = page.waitForRequest("**/assistant/agents");
        await page.getByRole("button", { name: "确认创建" }).click();
        expect((await created).postDataJSON()).toEqual({
            schemaVersion: 1, copyFrom: "od_team_brand", revision: 2, name: "品牌副本",
        });
    } finally {
        await page.close();
    }
}, 30000);

for (const [action, name] of [
    ["cancel", "取消团队任务需二次确认并绑定运行版本"],
    ["redo", "错误草稿不能确认，展示中断消耗并定向修复"],
    ["reconcile", "中断后只结算用量，不重发或自动继续"],
]) test(name, async () => {
    const page = await browser.newPage();
    page.setDefaultTimeout(6000);
    try {
        const base = { enabled: true, builtin: true, description: "设计", toolMode: "edit", skillIds: [] };
        await page.route("**/assistant/agents?*", (route) => {
            const data = new URL(route.request().url()).searchParams.has("designTeam") ? { run: {
                runId: "r2", revision: 5,
                ...(action === "reconcile" ? {
                    state: "ready", pendingAttempt: { stage: "direction", turnId: "x", active: false },
                    stages: [{ key: "direction", task: "比较方向", owner: "创意总监", ready: true }],
                } : {
                state: "blocked", limits: [32, 40],
                invalidDraft: { key: "direction", version: 1, error: "directions 缺失", retry: true },
                usage: [{ stage: "direction", status: "interrupted", requests: 2, toolSteps: 1, durationMs: null, turnId: "x",
                    inputs: { modelKey: "fixture::model", mode: "read-only", tools: ["skill.get"], stages: { brief: 1 },
                        nodeIds: ["poster"], assetIds: [], pins: [{ skillId: "brand", versionId: "v1", contentHash: "fixture" }] } }],
                stages: [{ key: "direction", task: "比较方向", owner: "创意总监", version: 1, ready: false }],
                }),
            } } : { agents: [
                { ...base, agentId: "od_general", name: "openDesign", kind: "preset", teamMemberIds: [] },
                { ...base, agentId: "od_team_brand", name: "品牌设计团队", kind: "team", teamMemberIds: ["od_general"] },
            ] };
            return route.fulfill({ json: { code: 0, data } });
        });
        await page.goto(server.url.toString().replace("localhost", "127.0.0.1"));
        await page.getByText("方案old", { exact: true }).waitFor();
        await page.getByRole("button", { name: "选择助手" }).click();
        await page.getByText("品牌设计团队", { exact: true }).click();
        if (action === "reconcile") {
            await page.getByText("中断回合待核对").waitFor();
            expect(await page.getByRole("button", { name: "继续下一阶段" }).count()).toBe(0);
            const receipt = page.waitForRequest("**/assistant/chat");
            await page.getByRole("button", { name: "已核对，结算用量" }).click();
            expect((await receipt).postDataJSON().designAction).toEqual({ kind: action, runId: "r2", revision: 5, value: "" });
            return;
        }
        await page.getByText(/directions 缺失/).waitFor();
        await page.getByText(/中断 · 2 次请求/).click();
        await page.getByText("授权节点 · poster").waitFor();
        await page.getByText("可读技能 · brand · v1").waitFor();
        await page.getByText("已结算 · 请求 2 / 32 · 工具 1 / 40").waitFor();
        expect(await page.getByRole("button", { name: "确认方向并继续" }).count()).toBe(0);
        const request = page.waitForRequest("**/assistant/chat");
        if (action === "cancel") {
            await page.getByRole("button", { name: "取消团队任务" }).click();
            await page.getByRole("button", { name: "取消任务", exact: true }).click();
            expect((await request).postDataJSON().designAction).toEqual({ kind: "cancel", runId: "r2", revision: 5, value: "" });
            return;
        }
        await page.getByRole("button", { name: "修复一次" }).click();
        expect((await request).postDataJSON().designAction).toEqual({ kind: "redo", runId: "r2", revision: 5, value: "direction" });
    } finally { await page.close(); }
}, 30000);

test("从历史团队交付定位当前版本节点，不触发重跑", async () => {
    const page = await browser.newPage();
    page.setDefaultTimeout(6000);
    const agentId = "od_team_brand";
    turns = [turn("old"), { ...turn("delivered"), agentId, proposals: [],
        change: { revisionBefore: 4, revisionAfter: 5, createdNodeIds: ["badge", "removed"],
            updatedNodeIds: ["poster", "badge"], deletedNodeIds: ["removed"], createdEdgeIds: [] } }];
    try {
        await page.route("**/assistant/agents?*", (route) => {
            const data = new URL(route.request().url()).searchParams.has("designTeam") ? {
                run: { runId: "r", revision: 7, state: "done",
                    usage: [{ stage: "identity", version: 1, turnId: "old", requests: 2, toolSteps: 1, status: "done" }],
                    stages: [{ key: "identity", owner: "品牌设计师", task: "字标结构", historyOnly: true, ready: false }],
                }, deliveryTurns: ["delivered"],
            } : { agents: [{ agentId, name: "品牌设计团队", kind: "team", teamMemberIds: ["od_copy"],
                enabled: true, builtin: true, description: "品牌", toolMode: "edit", skillIds: [] }] };
            return route.fulfill({ json: { code: 0, data } });
        });
        await page.goto(server.url.toString().replace("localhost", "127.0.0.1"));
        await page.getByText("方案old", { exact: true }).waitFor();
        await page.getByText("阶段草稿已汇总").click();
        await page.getByText("品牌设计师 · 历史阶段 · 不在本次范围").waitFor();
        await page.getByText(/v1（历史）.*2 次请求.*1 步工具/).click();
        expect(await page.getByRole("button", { name: "返工", exact: true }).count()).toBe(0);
        await page.getByRole("button", { name: "定位本版交付 · 2 个节点" }).click();
        expect(await page.evaluate(() => (window as any).__located)).toEqual(["badge", "poster"]);
        expect(chats).toBe(0);
        expect(await dialog(page).count()).toBe(0);
    } finally {
        await page.close();
    }
}, 30000);

test("窄屏模板抽屉的键盘焦点留在对话框，关闭后回到入口", async () => {
    const page = await browser.newPage({ viewport: { width: 375, height: 812 } });
    page.setDefaultTimeout(5000);
    try {
        await page.goto(server.url.toString().replace("localhost", "127.0.0.1") + "templates");
        const trigger = page.getByRole("button", { name: "设计模板" });
        await trigger.focus();
        await page.keyboard.press("Enter");
        const drawer = page.getByRole("dialog");
        await drawer.waitFor();
        await page.getByLabel("显示名称").focus();
        await page.keyboard.press("Tab");
        expect(await drawer.evaluate((node) => node.contains(document.activeElement))).toBe(true);
        const body = drawer.locator(".ant-drawer-body");
        const sizes = await body.evaluate((node) => [node.clientWidth, node.scrollWidth]);
        expect(sizes[0]).toBeLessThanOrEqual(375);
        expect(sizes[1]).toBeLessThanOrEqual(sizes[0] + 1);
        await page.keyboard.press("Escape");
        await drawer.waitFor({ state: "hidden" });
        await trigger.and(page.locator(":focus")).waitFor({ state: "visible", timeout: 2000 });
    } finally {
        await page.close();
    }
}, 30000);
