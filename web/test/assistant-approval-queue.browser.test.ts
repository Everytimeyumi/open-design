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
        const stable = await page.locator(".canvas-assistant-panel").elementHandle();
        for (const text of ["第一段", "第一段第二段"]) {
            stream.enqueue(new TextEncoder().encode(JSON.stringify({ type: "text_snapshot", text }) + "\n"));
            await page.getByText(text, { exact: true }).first().waitFor({ timeout: 3000 });
            expect(await stable!.evaluate(el => el.isConnected && getComputedStyle(el).visibility === "visible")).toBe(true);
        }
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
    turns.push({ ...turn("long-stage"), reply: "首段说明" + "交付内容".repeat(250) + "结尾说明", proposals: [] });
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
                questions: remember ? [{ id: "palette", label: "配色", required: true, allowCustom: true,
                    multiple: false, recommended: ["green"], reason: "自然主题", options: [
                        { id: "green", label: "森林绿", colors: ["#556644"] }] }] : [],
                outputPlans: { copy: ["direction", "copy"], identity: ["direction", "identity", "copy"] },
                reworkImpact: { direction: ["direction"] },
                usage: [{ stage: "direction", version: 1, turnId: "long-stage", status: "done", requests: 1, toolSteps: 0 }],
                stages: [{ key: "copy", task: "写标语", owner: "文案", ownerId: "copy", ready: false },
                    { key: "identity", task: "字标", owner: "品牌", ready: false },
                    { key: "direction", task: "比较方向", owner: "创意总监", ownerId: "lead", version: 1, ready: false }],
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
        await picker.getByText("品牌设计团队", { exact: true }).waitFor();
        expect(await page.getByText("助手范围与交付示例").count()).toBe(0);
        expect(await page.getByText("示例 · 交付标语和杯身规范").count()).toBe(0);
        const members = page.getByRole("dialog", { name: "团队成员" });
        await page.getByRole("button", { name: "查看团队成员" }).click();
        await members.getByRole("button", { name: /创意总监/ }).click();
        const fullReply = page.locator('[data-turn-id="long-stage"] .design-stage-reply');
        expect(await fullReply.evaluate(el => el.hasAttribute("open"))).toBe(false);
        await members.getByRole("button", { name: "查看交付 v1" }).click();
        await members.waitFor({ state: "hidden" });
        expect(await page.locator('[data-turn-id="long-stage"]:focus').count()).toBe(1);
        expect(await fullReply.evaluate(el => el.hasAttribute("open"))).toBe(true);
        await page.getByRole("button", { name: "成果 1", exact: true }).click();
        const results = page.getByRole("region", { name: "团队成果" });
        await results.getByText("创意总监 · v1").waitFor();
        await page.getByRole("button", { name: "工作记录", exact: true }).click();
        await page.getByRole("region", { name: "团队工作记录" }).getByText(/1 次请求/).waitFor();
        await page.getByRole("button", { name: "返回原消息" }).click();
        await page.locator(".canvas-assistant-log").waitFor();
        const progress = page.getByRole("region", { name: "团队进度" });
        const todo = page.getByRole("region", { name: "团队待办" });
        const log = page.locator(".canvas-assistant-log");
        await todo.waitFor();
        expect(await progress.locator("details").first().evaluate((el) => el.hasAttribute("open"))).toBe(false);
        expect(await progress.evaluate((el) => el.getBoundingClientRect().bottom)).toBeLessThanOrEqual((await log.boundingBox())!.y + 1);
        expect(await log.evaluate((el) => el.getBoundingClientRect().bottom)).toBeLessThanOrEqual((await todo.boundingBox())!.y + 1);
        expect(await todo.getByLabel("选定方向").isVisible()).toBe(false);
        await todo.getByText("去确认", { exact: true }).click();
        const selection = page.getByRole("checkbox", { name: /下次推进或返工/ });
        expect(await selection.isChecked()).toBe(false);
        if (!remember) await selection.check();
        const confirm = page.getByRole("button", { name: "确认方向并继续" });
        expect(await confirm.isDisabled()).toBe(true);
        await page.getByText("查看阶段详情").click();
        await progress.getByRole("button", { name: "返工", exact: true }).click();
        await page.getByText("确认返工范围").waitFor();
        await page.getByRole("button", { name: "保留原稿" }).click();
        expect(chats).toBe(0);
        await page.getByText(/项目已保存方向 v3/).click();
        await page.getByText("来源任务 · run-original").waitFor();
        const consent = page.getByRole("checkbox", { name: /保存为项目方向/ });
        expect(await consent.isChecked()).toBe(false);
        if (remember) {
            await consent.check();
            await page.getByText("交付范围 · 全部").click();
            const copy = page.getByRole("checkbox", { name: /写标语/ });
            const identity = page.getByRole("checkbox", { name: /字标/ });
            await identity.check();
            await todo.getByText("前置任务 · 文案 · 写标语").waitFor();
            await identity.uncheck();
            await todo.getByText("请选择至少一项成果或恢复全部交付。").waitFor();
            await copy.check();
        }
        if (remember) await page.getByRole("button", { name: "选用 A" }).click();
        else await page.getByLabel("选定方向").fill("林间晨光");
        if (remember) {
            expect(await confirm.isDisabled()).toBe(true);
            await todo.getByRole("button", { name: "填入推荐选项" }).click();
            expect(await todo.getByRole("button", { name: "森林绿" }).getAttribute("aria-pressed")).toBe("true");
            expect(chats).toBe(0);
        }
        const direction = todo.getByLabel("选定方向");
        const choice = await direction.inputValue();
        await todo.getByText("收起", { exact: true }).click();
        await todo.getByText("去确认", { exact: true }).click();
        expect(await direction.inputValue()).toBe(choice);
        for (const width of [320, 400, 560]) {
            await page.locator(".canvas-assistant-panel").evaluate((el, px) => {
                el.style.width = px + "px";
                el.style.height = "740px";
            }, width);
            expect(await todo.evaluate((el) => el.scrollWidth <= el.clientWidth + 1)).toBe(true);
            expect(await progress.evaluate((el) => el.scrollWidth <= el.clientWidth + 1)).toBe(true);
            expect((await log.boundingBox())!.height).toBeGreaterThan(40);
            expect((await todo.boundingBox())!.y + (await todo.boundingBox())!.height).toBeLessThanOrEqual(
                (await page.locator(".canvas-assistant-composer").boundingBox())!.y + 1);
        }
        const pending = page.waitForRequest("**/assistant/chat");
        await confirm.click();
        const body = (await pending).postDataJSON();
        expect(body.selectedNodeIds).toEqual(remember ? [] : ["poster"]);
        expect(body.agentId).toBe("od_team_brand");
        expect(body.designAction).toEqual({ kind: "choose", value: remember ? "A · 林间晨光" : "林间晨光", revision: 2, runId: "r1", ...(remember ? { remember, outputs: ["copy"], answers: { palette: ["green"] } } : {}) });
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
        await page.getByRole("tab", { name: "高级设置" }).click();
        await page.getByText("比较个人修订").click();
        expect(requests).toEqual([]);
        await page.getByRole("button", { name: "与当前修订比较" }).click();
        await page.getByText("历史 · 原来的品牌团队").waitFor();
        await page.getByText("当前 · 品牌设计团队").waitFor();
        await page.getByText("历史 · 关闭").waitFor();
        await page.getByRole("tab", { name: "基本设置" }).click();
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
        await page.getByRole("tab", { name: "高级设置" }).click();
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
    ["regenerate", "截断时在输入框上方重新生成，保留运行版本"],
    ["redo", "错误草稿不能确认，展示中断消耗并定向修复"],
    ["reconcile", "中断后只结算用量，不重发或自动继续"],
    ["pause", "暂停后续阶段不附加画布素材"],
    ["resume", "恢复协作不代替下一阶段"],
    ["requirements", "补充要求绑定当前任务版本"],
    ["next", "继续下一阶段同时提交运行版本"],
    ["consult", "成员咨询绑定阶段和席位，不隐式执行指派"],
    ["assign", "明确选择安排任务才发送阶段指派"],
]) test(name, async () => {
    const page = await browser.newPage();
    page.setDefaultTimeout(6000);
    try {
        const base = { enabled: true, builtin: true, description: "设计", toolMode: "edit", skillIds: [] };
        if (action === "regenerate") {
            turns.unshift({ ...turn("long"), proposals: [], reply: "长对话内容。".repeat(500) });
            turns.push({ ...turn("x"), proposals: [], reply: '草稿未通过检查，已暂停。JSON 格式无效或缺失（json_invalid）\n{"summary":"未完成' });
        }
        await page.route("**/assistant/agents?*", (route) => {
            const data = new URL(route.request().url()).searchParams.has("designTeam") ? { run: {
                runId: "r2", revision: 5,
                ...(["pause", "resume", "requirements", "next", "consult", "assign"].includes(action) ? {
                    state: "ready", manualPause: action === "resume",
                    stages: [{ key: "brief", task: "整理简报", owner: "文案", ownerId: "od_copy", ready: true }],
                } : action === "reconcile" ? {
                    state: "ready", pendingAttempt: { stage: "direction", turnId: "x", active: false },
                    stages: [{ key: "direction", task: "比较方向", owner: "创意总监", ready: true }],
                } : {
                state: "blocked", limits: [32, 40],
                invalidDraft: { key: "direction", version: 1, truncated: action === "regenerate", error: "directions 缺失", retry: true },
                usage: [{ stage: "direction", status: "interrupted", requests: 2, toolSteps: 1, durationMs: null, turnId: "x",
                    inputs: { modelKey: "fixture::model", mode: "read-only", tools: ["skill.get"], stages: { brief: 1 },
                        nodeIds: ["poster"], assetIds: [], pins: [{ skillId: "brand", versionId: "v1", contentHash: "fixture" }] } }],
                stages: [{ key: "direction", task: "比较方向", owner: "创意总监", ownerId: "lead", version: 1, ready: false }],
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
        if (action === "consult" || action === "assign") {
            if (action === "consult") {
                const editor = page.getByRole("textbox", { name: "给助手的消息" });
                await page.getByRole("button", { name: "指定团队成员" }).waitFor();
                await editor.fill("保留草稿 @文案");
                expect(await page.getByText("团队成员", { exact: true }).count()).toBe(0);
                await page.keyboard.press("Escape");
                await page.getByRole("button", { name: "指定团队成员" }).click();
                await page.getByRole("button", { name: "文案 · 整理简报" }).click();
                expect(await editor.evaluate(el => el instanceof HTMLTextAreaElement ? el.value : el.textContent)).toContain("保留草稿");
                expect(chats).toBe(0);
            } else {
                await page.getByRole("button", { name: "指定团队成员" }).click();
                await page.getByRole("button", { name: "文案 · 整理简报" }).click();
            }
            expect(await page.getByRole("button", { name: "询问建议" }).getAttribute("aria-pressed")).toBe("true");
            if (action === "assign") await page.getByRole("button", { name: "安排任务" }).click();
            const input = page.getByRole("textbox", { name: "给助手的消息" });
            await input.fill("保持自然");
            const receipt = page.waitForRequest("**/assistant/chat");
            await input.press("Enter");
            const body = (await receipt).postDataJSON();
            expect(body.designAction).toEqual({ kind: action, ownerId: "od_copy", value: "brief", runId: "r2", revision: 5 });
            expect(body.message).toContain("保持自然");
            return;
        }
        if (["pause", "resume", "requirements", "next"].includes(action)) {
            const todo = page.getByRole("region", { name: "团队待办" });
            await todo.waitFor();
            if (action === "resume") expect(await todo.getByText("继续下一阶段", { exact: true }).count()).toBe(0);
            if (action === "requirements") {
                await todo.getByText("补充要求", { exact: true }).click();
                await todo.getByLabel("后续阶段要求").fill("透明背景");
            }
            const receipt = page.waitForRequest("**/assistant/chat");
            const label = action === "pause" ? "暂停协作" : action === "resume" ? "恢复协作" :
                action === "next" ? "继续下一阶段" : "保存要求";
            await todo.getByRole("button", { name: label }).click();
            const body = (await receipt).postDataJSON();
            expect(body.designAction).toEqual({ kind: action, runId: "r2", revision: 5,
                value: action === "requirements" ? "透明背景" : "" });
            expect(body.selectedNodeIds).toEqual([]);
            return;
        }
        if (action === "reconcile") {
            await page.getByText("中断回合待核对").waitFor();
            expect(await page.getByRole("button", { name: "继续下一阶段" }).count()).toBe(0);
            const receipt = page.waitForRequest("**/assistant/chat");
            await page.getByRole("button", { name: "已核对，结算用量" }).click();
            expect((await receipt).postDataJSON().designAction).toEqual({ kind: action, runId: "r2", revision: 5, value: "" });
            return;
        }
        const status = page.getByRole("region", { name: "团队进度" });
        await status.getByText("团队已暂停", { exact: true }).waitFor();
        expect(await page.locator(".canvas-assistant-log .canvas-team-status").count()).toBe(0);
        expect(await status.getByText("等待前序").isVisible()).toBe(false);
        if (action === "regenerate") {
            const recovery = page.getByRole("region", { name: "团队待办" });
            await recovery.getByText(/回复被截断/).waitFor();
            expect(await page.getByText(/json_invalid/).count()).toBe(0);
            const bounds = await status.boundingBox();
            const composer = await page.locator(".canvas-assistant-composer").boundingBox();
            expect(bounds!.y).toBeGreaterThan(0);
            expect(bounds!.y + bounds!.height).toBeLessThanOrEqual(composer!.y);
            expect(composer!.y).toBeLessThan(page.viewportSize()!.height);
            const request = page.waitForRequest("**/assistant/chat");
            await recovery.getByRole("button", { name: "重新生成" }).click();
            expect((await request).postDataJSON().designAction).toEqual({ kind: action, runId: "r2", revision: 5, value: "direction" });
            return;
        }
        await status.getByText("查看错误与阶段详情").click();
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
        await page.getByText("阶段草稿已汇总").waitFor();
        expect(await page.getByRole("region", { name: "团队待办" }).count()).toBe(0);
        await page.getByText("查看阶段详情").click();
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

test("预置团队直接修改职责与权限，切换标签保留成员草稿", async () => {
    const page = await browser.newPage({ viewport: { width: 375, height: 812 } });
    page.setDefaultTimeout(6000);
    try {
        await page.goto(server.url.toString().replace("localhost", "127.0.0.1") + "templates?preset");
        await page.getByRole("button", { name: "设计模板" }).click();
        await page.getByRole("button", { name: /平面设计师.*稿件/ }).click();
        await page.getByLabel("平面设计师 的团队职责").fill("负责封面布局");
        const access = page.getByRole("combobox", { name: "平面设计师 的阶段权限" });
        await page.locator(".ant-select").filter({ has: access }).click();
        await page.locator(".ant-select-dropdown").getByText("仅任务与交接", { exact: true }).click();
        await page.getByRole("tab", { name: "能力与技能" }).click();
        await page.getByRole("tab", { name: "基本设置" }).click();
        await page.getByRole("button", { name: /平面设计师.*负责封面布局.*仅任务与交接/ }).waitFor();
        const saved = page.waitForRequest("**/assistant/agents/od_team_brand");
        await page.getByRole("button", { name: "保存配置" }).click();
        expect((await saved).postDataJSON()).toMatchObject({ revision: 2, changes: {
            memberDuties: { od_graphic: "负责封面布局" }, memberAccess: { od_graphic: "brief" },
        } });
        expect(chats).toBe(0);
    } finally {
        await page.close();
    }
}, 30000);

for (const plan of [true, false]) test(plan ? "开工前选择交付范围只发送一次简报" : "评审仅允许建议记录保留原因", async () => {
    const page = await browser.newPage();
    page.setDefaultTimeout(6500);
    const agentId = "od_team_brand";
    const stages = [{ key: "brief", owner: "策略", task: "整理要求", ownerId: "od_strategy", version: 1, depends: [] },
        { key: "copy", owner: "文案", task: "设计标题", ownerId: "od_copy", version: 1, depends: ["brief"] }];
    turns = [{ ...turn("old"), agentId }];
    const issue = { artifactId: "copy", version: 1, owner: "od_copy", location: "标题", evidence: "长度", fix: "精简" };
    try {
        await page.route("**/assistant/agents?*", route => {
            const data = new URL(route.request().url()).searchParams.has("designTeam") ? { run: plan ? null : {
                runId: "review-run", revision: 6, state: "needs_revision", stages, review: { summary: "两项问题", issues: [
                    { ...issue, issueId: "1", severity: "blocker" }, { ...issue, issueId: "2", severity: "suggestion" },
                ] },
            } } : { agents: [{ agentId, name: "品牌设计团队", kind: "team", enabled: true, builtin: true,
                description: "设计", teamMemberIds: ["od_copy"], toolMode: "edit", toolIds: [], skillIds: [],
                designInfo: { example: "品牌设计", plan: { version: "test-plan", stages, outputs: { copy: ["brief", "copy"] } } },
            }] };
            return route.fulfill({ json: { code: 0, data } });
        });
        await page.goto(server.url.toString().replace("localhost", "127.0.0.1"));
        await page.getByText("方案old", { exact: true }).waitFor();
        if (plan) {
            await page.getByText(/查看工作计划/).click();
            await page.getByRole("checkbox", { name: /设计标题/ }).check();
            expect(chats).toBe(0);
            const input = page.getByRole("textbox", { name: "给助手的消息" });
            await input.fill("制作品牌设计");
            const sent = page.waitForRequest("**/assistant/chat");
            await input.press("Enter");
            expect((await sent).postDataJSON().designAction).toMatchObject({ kind: "start", value: "test-plan", outputs: ["copy"] });
        } else {
            await page.getByText("查看阶段详情").click();
            expect(await page.getByText("仅本版保留原样").count()).toBe(1);
            await page.getByText("仅本版保留原样").click();
            await page.getByLabel("保留原因").fill("保留原有品牌语气");
            const sent = page.waitForRequest("**/assistant/chat");
            await page.getByRole("button", { name: "记录原因" }).click();
            expect((await sent).postDataJSON().designAction).toEqual({ kind: "acceptSuggestion", value: "2",
                runId: "review-run", revision: 6, reason: "保留原有品牌语气" });
        }
    } finally { await page.close(); }
}, 30000);

test("版本对照选旧稿返工，保留原稿并绑定本次运行", async () => {
    const page = await browser.newPage();
    page.setDefaultTimeout(6500);
    const agentId = "od_team_brand";
    turns = [{ ...turn("old"), agentId }, { ...turn("new"), agentId }];
    try {
        await page.route("**/assistant/agents?*", route => {
            const data = new URL(route.request().url()).searchParams.has("designTeam") ? { run: {
                runId: "versions", revision: 7, state: "done", reworkImpact: { copy: ["copy"] },
                stages: [{ key: "copy", task: "杯身标语", owner: "文案", ownerId: "od_copy", version: 2, ready: false }],
                usage: ["old", "new"].map((turnId, index) => ({ stage: "copy", turnId, version: index + 1,
                    requests: 1, toolSteps: 0, status: "done" })),
            } } : { agents: [{ agentId, name: "品牌设计团队", kind: "team", enabled: true, builtin: true,
                description: "设计", teamMemberIds: ["od_copy"], toolMode: "edit", toolIds: [], skillIds: [] }] };
            return route.fulfill({ json: { code: 0, data } });
        });
        await page.goto(server.url.toString().replace("localhost", "127.0.0.1"));
        await page.getByRole("button", { name: "成果 1", exact: true }).click();
        await page.getByText("对照历史摘要 · 1 版").click();
        await page.locator(".design-compare").getByText("方案old").waitFor();
        await page.locator(".design-compare").getByText("方案new").waitFor();
        await page.getByText("查看阶段详情").click();
        await page.getByRole("button", { name: "返工", exact: true }).click();
        await page.getByLabel("修改依据").selectOption("1");
        await page.getByLabel("返工要求").fill("保留第一版语气");
        expect(chats).toBe(0);
        const sent = page.waitForRequest("**/assistant/chat");
        await page.getByRole("button", { name: "开始返工" }).click();
        expect((await sent).postDataJSON().designAction).toEqual({ kind: "redo", value: "copy", baseVersion: 1,
            runId: "versions", revision: 7, reason: "保留第一版语气" });
    } finally { await page.close(); }
}, 30000);

for (const scenario of ["gate", "pause", "stale", "offline"] as const) test("连续推进必须手动开启，遇到停止条件即停 · " + scenario, async () => {
    const page = await browser.newPage();
    page.setDefaultTimeout(6500);
    const agentId = "od_team_brand";
    turns = [{ ...turn("seed"), agentId, proposals: [] }];
    let done = 0;
    try {
        await page.route("**/assistant/agents?*", route => {
            const data = new URL(route.request().url()).searchParams.has("designTeam") ? { run: {
                runId: "chain", revision: 1 + 2 * done, state: done === 2 ? "waiting_user" : "ready",
                canStartSequence: done < 2,
                continueFrom: done === 1 ? { turnId: scenario === "stale" ? "other" : "step1", mode: "balanced" } : null,
                stages: ["brief", "direction"].map((key, i) => ({ key, task: key, owner: "设计师",
                    ready: i === done, version: i < done ? 1 : undefined })),
            } } : { agents: [{ agentId, name: "品牌设计团队", kind: "team", enabled: true, builtin: true,
                description: "设计", teamMemberIds: ["od_copy"], toolMode: "edit", toolIds: [], skillIds: [] }] };
            return route.fulfill({ json: { code: 0, data } });
        });
        await page.goto(server.url.toString().replace("localhost", "127.0.0.1"));
        await page.getByRole("button", { name: "继续下一阶段" }).waitFor();
        expect(chats).toBe(0);
        await page.getByLabel("协作方式").selectOption("balanced");
        expect(chats).toBe(0);
        const pending = page.waitForRequest("**/assistant/chat");
        await page.getByRole("button", { name: "开始连续推进" }).click();
        expect((await pending).postDataJSON().designAction).toEqual({ kind: "advance", mode: "balanced", value: "", runId: "chain", revision: 1 });
        async function finish(id: string) {
            for (let n = 0; n < 200 && !stream; n++) await new Promise(resolve => setTimeout(resolve, 10));
            if (!stream) throw Error("missing stream");
            done++;
            const fresh = { ...turn(id), proposals: [], agentId, status: "done", sessionId: "s1" };
            turns.push(fresh);
            stream.enqueue(new TextEncoder().encode(JSON.stringify({ type: "turn_end", ...fresh }) + "\n"));
            stream.close();
            stream = null;
        }
        if (scenario === "offline") await page.evaluate(() => {
            window.dispatchEvent(new Event("offline"));
            window.dispatchEvent(new Event("online"));
        });
        if (scenario === "pause") await page.getByRole("button", { name: "停止后续推进" }).click();
        const follow = scenario === "gate" ? page.waitForRequest("**/assistant/chat") : undefined;
        await finish("step1");
        if (follow) {
            expect((await follow).postDataJSON().designAction).toEqual({ kind: "advance", mode: "balanced", value: "step1", runId: "chain", revision: 3 });
            await finish("step2");
            await page.getByText("请确认设计方向", { exact: true }).waitFor();
            expect(chats).toBe(2);
        } else {
            await page.getByRole("button", { name: "继续下一阶段" }).waitFor();
            expect(chats).toBe(1);
        }
    } finally { try { stream?.close(); } catch { /* 已关闭 */ } await page.close(); }
}, 30000);

test("默认 openDesign 助手从套餐对话切到 ModelScope 生图，不切换对话渠道", async () => {
    const page = await browser.newPage();
    page.setDefaultTimeout(6500);
    turns = [];
    try {
        const calls: string[] = [];
        await page.route("**/assistant/agents?*", route => route.fulfill({ json: { code: 0, data: { agents: [{
            agentId: "od_general", name: "openDesign", kind: "preset", enabled: true, builtin: true, description: "设计",
            teamMemberIds: [], toolMode: "edit", skillIds: [], toolIds: ["canvas.get"], modelKey: "",
            designInfo: { example: "海报", category: "通用", unavailable: [] },
        }] } } }));
        await page.route("**/assistant/codex/inventory", route => route.fulfill({ json: { code: 0, data: {
            connected: true, models: [{ model: "demo", efforts: [], imageInput: false }],
        } } }));
        await page.route("**/assistant/codex/chat", route => {
            const { agentId, selectedModel, sessionId } = route.request().postDataJSON();
            calls.push([agentId, selectedModel, sessionId].join(" "));
            const done = { ...turn("mock"), agentId, selectedModel, sessionId, proposals: [], reply: "城市图提示词" };
            turns.push(done);
            return route.fulfill({ body: JSON.stringify({ type: "turn_end", ...done }) + "\n" });
        });
        await page.route("**/mock-submit", route => {
            const { model, prompt } = route.request().postDataJSON();
            calls.push(model + " " + prompt);
            return route.fulfill({ json: {} });
        });
        await page.goto(server.url.toString().replace("localhost", "127.0.0.1") + "?mixed");
        await page.getByRole("button", { name: "选择助手" }).getByText("openDesign", { exact: true }).waitFor();
        await page.getByRole("combobox", { name: "助手模型" }).click();
        await page.locator(".ant-select-dropdown:visible .ant-select-item-option-content").filter({ hasText: "demo" }).click();
        await page.getByRole("textbox", { name: "给助手的消息" }).fill("写一段提示词");
        await page.getByRole("button", { name: "发送", exact: true }).click();
        await page.getByText("城市图提示词", { exact: true }).first().waitFor();
        await page.getByRole("button", { name: /^生\s*图$/ }).click();
        await page.getByRole("combobox", { name: "生图模型" }).click();
        await page.locator(".ant-select-dropdown:visible .ant-select-item-option-content").filter({ hasText: "paint" }).click();
        await page.getByRole("button", { name: "确认生成" }).click();
        await page.getByRole("region", { name: "生成图片" }).waitFor({ state: "hidden" });
        expect(calls).toEqual(["od_general codex:demo s1", "scope::paint 城市图提示词"]);
        expect(await page.locator(".canvas-assistant-model").innerText()).toContain("demo");
    } finally { await page.close(); }
}, 30000);

for (const scenario of ["creative", "manual", "stop", "stale", "quick", "quick-refs"]) test("从简报到一次生成确认 · " + scenario, async () => {
    const page = await browser.newPage({ viewport: { width: 420, height: 850 } });
    page.setDefaultTimeout(6500);
    const agentId = "od_team_brand";
    turns = [{ ...turn("old"), agentId, proposals: [] }];
    let step = 0;
    const stages = ["brief", "direction", "delivery"].map(key => ({ key, task: key, owner: "设计师", depends: [] }));
    try {
        await page.route("**/assistant/agents?*", route => {
            const data = new URL(route.request().url()).searchParams.has("designTeam") ? { run: !step ? null : {
                runId: "round1", revision: step * 2, state: step >= 3 ? "done" : "ready", canStartSequence: step < 3,
                continueFrom: step <= 3 ? { turnId: scenario === "stale" ? "different" : "round" + step, mode: "creative" } : null,
                stages: stages.map((s, i) => ({ ...s, ready: i === step, version: i < step ? 1 : undefined })),
            } } : { agents: [{ agentId, name: "品牌设计团队", kind: "team", enabled: true, builtin: true,
                description: "设计", teamMemberIds: ["od_copy"], toolMode: "edit", toolIds: ["canvas.generation.propose"], skillIds: [],
                designInfo: { example: "交付", plan: { version: "v1", stages, outputs: {} } } }] };
            return route.fulfill({ json: { code: 0, data } });
        });
        if (scenario === "quick-refs") {
            turns[0].userText = "@[node:red] @[node:blue] 上次参考";
            await page.route("**/assistant/codex/inventory", route => route.fulfill({ json: { code: 0, data: {
                connected: true, models: [{ model: "demo", efforts: [], imageInput: true }],
            } } }));
        }
        await page.goto(server.url.toString().replace("localhost", "127.0.0.1") + (scenario === "quick-refs" ? "?mixed#refs" : scenario === "quick" ? "?mixed" : ""));
        await page.getByText(/查看工作计划/).waitFor();
        if (scenario === "manual") {
            await page.getByText(/查看工作计划/).click();
            await page.getByRole("checkbox", { name: "按推荐方向自动推进" }).uncheck();
        }
        const input = page.getByRole("textbox", { name: "给助手的消息" });
        if (scenario === "quick-refs") {
            expect(await page.locator(".canvas-assistant-user img").count()).toBe(2);
            await page.locator(".canvas-assistant-user button").first().click();
            expect(await page.evaluate(() => (window as any).__located)).toEqual(["red"]);
            await input.fill("@[node:red] @[node:blue] 帮我生成两只鹦鹉打架的图片");
            await input.press("Enter");
            await page.getByRole("combobox", { name: "生图模型" }).click();
            await page.locator(".ant-select-dropdown:visible .ant-select-item-option-content").filter({ hasText: "Codex Image" }).click();
            await page.getByRole("button", { name: "目标画幅" }).click();
            await page.getByRole("combobox", { name: "目标比例" }).click();
            await page.getByText("16:9", { exact: true }).click();
            await page.getByLabel("生图提示词").click();
            const sent = page.waitForRequest("**/assistant/codex/image");
            await page.getByRole("button", { name: "确认生成" }).click();
            const body = (await sent).postDataJSON();
            expect(body.message).toContain("16:9");
            expect(body.message).toContain("参考图1 参考图2");
            expect(body.sources.length).toBe(2);
            expect(body.sources[0]).not.toEqual(body.sources[1]);
            expect(chats).toBe(0);
            return;
        }
        if (scenario === "quick") {
            await input.fill("帮我生成两只鹦鹉打架的图片");
            await input.press("Enter");
            const settings = page.getByRole("dialog", { name: "生成设置" });
            await settings.waitFor();
            expect(await settings.getByLabel("生图提示词").inputValue()).toContain("两只鹦鹉");
            await settings.getByRole("button", { name: /关\s*闭/ }).click();
            await settings.waitFor({ state: "hidden" });
            expect(chats).toBe(0);
            expect(await input.innerText()).toContain("两只鹦鹉");
            return;
        }
        await input.fill("设计一张海报和两张插画");
        let sent = page.waitForRequest("**/assistant/chat");
        await input.press("Enter");
        for (let i = 0; i < 4; i++) {
            const body = (await sent).postDataJSON();
            if (scenario === "manual") expect(body.designAction.mode).toBeUndefined();
            else expect(body.designAction).toMatchObject(i === 0 ? { kind: "start", mode: "creative" } :
                { kind: "advance", value: "round" + i, runId: "round1", revision: i * 2, mode: "creative" });
            if (scenario === "stop") await page.getByRole("button", { name: "停止后续推进" }).click();
            for (let n = 0; n < 200 && !stream; n++) await new Promise(resolve => setTimeout(resolve, 10));
            if (!stream) throw Error("missing stream");
            if (i < 3 && scenario === "creative") sent = page.waitForRequest("**/assistant/chat");
            step++;
            const fresh = { ...turn("round" + step), agentId, status: "done", sessionId: "s1",
                proposals: i === 3 ? [proposal("poster"), { ...proposal("art"), model: "插画模型",
                    targets: [{ nodeId: "art", title: "插画", modelKey: "channel::art", kind: "image", prompt: "晨光",
                        parameters: { count: "2" }, referenceNodeIds: [] }] }] : [] };
            turns.push(fresh);
            stream.enqueue(new TextEncoder().encode(JSON.stringify({ type: "turn_end", ...fresh }) + "\n"));
            stream.close();
            stream = null;
            if (scenario !== "creative") {
                await page.getByRole("button", { name: "继续下一阶段" }).waitFor();
                expect(chats).toBe(1);
                return;
            }
        }
        await dialog(page).waitFor();
        expect(chats).toBe(4);
        expect(await dialog(page).innerText()).toContain("3 张图片");
        expect(await dialog(page).innerText()).toContain("插画模型");
        expect(await page.evaluate(() => (window as any).__approvedProposals)).toBeUndefined();
        await dialog(page).getByRole("button", { name: "确认生成" }).click();
        await dialog(page).waitFor({ state: "hidden" });
        expect(await page.evaluate(() => (window as any).__approvedProposals)).toEqual(["poster", "art"]);
        await page.reload();
        await page.getByText("阶段草稿已汇总", { exact: true }).waitFor();
        expect(await dialog(page).count()).toBe(0);
        expect(chats).toBe(4);
    } finally { try { stream?.close(); } catch { /* 已关闭 */ } await page.close(); }
}, 30000);

test("空画布快捷入口直接填入所见内容，不自动发送", async () => {
    turns = [];
    const page = await browser.newPage();
    page.setDefaultTimeout(5000);
    try {
        await page.goto(server.url.toString().replace("localhost", "127.0.0.1"));
        const starters = page.locator(".canvas-assistant-starter");
        await starters.first().waitFor();
        expect(await starters.count()).toBe(3);
        const input = page.getByRole("textbox", { name: "给助手的消息" });
        for (const button of await starters.all()) {
            const text = await button.innerText();
            await button.click();
            expect((await input.innerText()).trim()).toBe(text.trim());
        }
        expect(chats).toBe(0);
    } finally { await page.close(); }
}, 15000);

for (const overlap of [true, false]) test("取消整张生成卡不提交或再弹出 · 节点重复 " + overlap, async () => {
    const page = await browser.newPage();
    page.setDefaultTimeout(5000);
    try {
        await page.goto(server.url.toString().replace("localhost", "127.0.0.1"));
        await page.getByRole("textbox", { name: "给助手的消息" }).fill("两张草稿");
        await page.getByRole("button", { name: "发送", exact: true }).click();
        for (let n = 0; n < 200 && !stream; n++) await new Promise(resolve => setTimeout(resolve, 10));
        if (!stream) throw Error("missing stream");
        const fresh = { ...turn("two"), proposals: [proposal("one"), { ...proposal("two"), nodeIds: [overlap ? "one" : "two"] }] };
        turns.push(fresh);
        stream.enqueue(new TextEncoder().encode(JSON.stringify({ type: "turn_end", ...fresh, sessionId: "s1" }) + "\n"));
        stream.close();
        stream = null;
        await dialog(page).waitFor();
        const submit = dialog(page).getByRole("button", { name: "确认生成" });
        if (overlap) {
            await dialog(page).getByText(/同一节点有多个方案/).waitFor();
            expect(await submit.isDisabled()).toBe(true);
        }
        await cancelButton(page).click();
        await dialog(page).waitFor({ state: "hidden" });
        expect(await page.evaluate(() => (window as any).__approvedProposals)).toBeUndefined();
        expect(await page.getByRole("button", { name: "生成", exact: true }).count()).toBe(3);
    } finally { await page.close(); }
}, 15000);

test("中文输入和打开引用菜单保留原编辑器与焦点", async () => {
    const page = await browser.newPage();
    try {
        await page.goto(server.url.toString().replace("localhost", "127.0.0.1"));
        const input = page.getByRole("textbox", { name: "给助手的消息" });
        await input.click();
        const original = await input.elementHandle();
        for (const part of ["帮我", "生成", "一张图片", " @"]) {
            await page.keyboard.insertText(part);
            await page.evaluate(() => new Promise<void>(resolve => requestAnimationFrame(() => resolve())));
            expect(await original!.evaluate(el => el.isConnected && document.activeElement === el)).toBe(true);
        }
        expect(await input.innerText()).toContain("帮我生成一张图片");
    } finally { await page.close(); }
}, 30000);
