import { chromium } from "playwright";

const runtime = {
    baseURL: "http://127.0.0.1:49321/api",
    launchToken: "repro-launch-token-123",
    uiBootstrapToken: "repro-ui-bootstrap",
    instanceNonce: "repro-nonce-123",
};
const browser = await chromium.launch({
    executablePath: "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    headless: true,
    args: ["--disable-web-security"],
});
const context = await browser.newContext({ viewport: { width: 1600, height: 1000 } });
await context.addInitScript((cfg) => {
    const state = { state: "ready", phase: "ready", detail: "repro", ...cfg };
    window.opendesign = { main: { DesktopApp: {
        StartupState: async () => state,
        RetryStartup: async () => state,
        RuntimeConfig: async () => cfg,
    } } };
}, runtime);
const page = await context.newPage();
page.on("console", (msg) => console.log(`[console:${msg.type()}]`, msg.text().slice(0, 2000)));
page.on("pageerror", (err) => console.log("[pageerror]", err.message, (err.stack || "").slice(0, 1500)));
page.on("requestfailed", (req) => console.log("[reqfailed]", req.method(), req.url(), req.failure()?.errorText));
page.on("response", (res) => { if (res.status() >= 400) console.log("[http]", res.status(), res.request().method(), res.url()); });
await page.goto("http://127.0.0.1:5199/canvas/zc9i9f1hlT-2rNgtdtLj7", { waitUntil: "domcontentloaded" });
try {
    await page.getByText("猫咪短片").first().waitFor({ timeout: 25000 });
    console.log("[ok] canvas loaded with proposal");
} catch (e) {
    console.log("[warn] proposal not found", e.message);
}
await page.screenshot({ path: "/tmp/od-repro-before.png" });
console.log("[buttons]", await page.getByRole("button").allTextContents());
const gen = page.getByRole("button", { name: /^生\s*成$/ }).first();
try {
    await gen.click({ timeout: 5000 });
    console.log("[ok] clicked card 生成");
} catch (e) { console.log("[warn] click 生成 failed", e.message); }
try {
    const dialog = page.getByRole("dialog", { name: "确认生成" });
    await dialog.waitFor({ timeout: 5000 });
    console.log("[ok] approval dialog visible");
    await dialog.getByRole("button", { name: /^确认生成$/ }).click();
    console.log("[ok] clicked 确认生成");
} catch (e) { console.log("[warn] dialog failed", e.message); }
await page.waitForTimeout(4000);
await page.screenshot({ path: "/tmp/od-repro-after.png" });
const status = await page.locator('[role="status"]').allTextContents();
console.log("[status texts]", status);
await browser.close();
