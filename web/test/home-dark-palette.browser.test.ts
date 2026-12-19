import { afterAll, beforeAll, expect, test } from "bun:test";
import { existsSync } from "node:fs";
import { chromium, type Browser, type Page } from "playwright";
import { readAppGlobalsSource, readAppWorkspaceProductSource } from "./helpers/app-styles";

const globalsCss = readAppGlobalsSource();
const workspaceCss = readAppWorkspaceProductSource();
const homeCss = await Bun.file(new URL("../src/pages/home/home-dashboard.css", import.meta.url)).text();

let browser: Browser;
let page: Page;

beforeAll(async () => {
    const executablePath = [process.env.CHROME_PATH, "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"].find((path): path is string => Boolean(path && existsSync(path)));
    browser = await chromium.launch({ headless: true, executablePath });
    page = await browser.newPage();
}, 30_000);

afterAll(async () => {
    await browser?.close();
}, 30_000);

async function readPalette({ dark, home, width = 1440 }: { dark: boolean; home: boolean; width?: number }) {
    await page.setViewportSize({ width, height: 900 });
    await page.setContent(`
        <html class="${dark ? "dark" : ""}"><head><style>${globalsCss}\n${workspaceCss}\n${homeCss}</style></head>
        <body><div class="app-user-workspace app-product-workspace ${home ? "app-home-route" : ""}">
            <div class="app-workspace-shell">
                <aside class="app-workspace-sidebar"><div class="app-workspace-sidebar-nav"></div><div class="app-workspace-sidebar-footer"></div></aside>
                <div class="app-workspace-stage"><main class="opendesign-home">
                    <div class="opendesign-home-hero"></div><div class="opendesign-capability-icon"></div><div class="opendesign-recent-card"></div>
                    <div class="project-library-card"></div><div class="libtv-create-project-card"></div><div class="libtv-folder-card-cover"></div>
                    <div class="assets-library-page"><div class="canvas-library-frame"></div><div class="workspace-expandable-search-input"></div></div>
                    <div class="settings-page"><div class="settings-library-frame"><div class="settings-channel"></div></div></div>
                </main></div>
            </div>
        </div></body></html>
    `);
    return page.evaluate(() => {
        const background = (selector: string) => getComputedStyle(document.querySelector(selector)!).backgroundColor;
        return {
            stage: background(".app-workspace-stage"),
            sidebar: background(".app-workspace-sidebar"),
            sidebarNav: background(".app-workspace-sidebar-nav"),
            sidebarFooter: background(".app-workspace-sidebar-footer"),
            hero: background(".opendesign-home-hero"),
            capability: background(".opendesign-capability-icon"),
            recent: background(".opendesign-recent-card"),
            projectCard: background(".project-library-card"),
            projectCreateCard: background(".libtv-create-project-card"),
            assetFrame: background(".assets-library-page .canvas-library-frame"),
            modelFrame: background(".settings-library-frame"),
            modelChannel: background(".settings-channel"),
        };
    });
}

test("dark workspace keeps home, projects, assets and model settings on one near-black palette", async () => {
    const expected = {
        stage: "rgb(16, 16, 16)",
        sidebar: "rgb(22, 22, 22)",
        sidebarNav: "rgb(22, 22, 22)",
        sidebarFooter: "rgb(22, 22, 22)",
        hero: "rgb(32, 32, 32)",
        capability: "rgb(32, 32, 32)",
        recent: "rgb(22, 22, 22)",
        projectCard: "rgb(23, 23, 23)",
        projectCreateCard: "rgb(32, 32, 32)",
        assetFrame: "rgb(22, 22, 22)",
        modelFrame: "rgb(22, 22, 22)",
        modelChannel: "rgb(22, 22, 22)",
    };
    for (const width of [1440, 840]) {
        expect(await readPalette({ dark: true, home: true, width })).toEqual(expected);
        expect(await readPalette({ dark: true, home: false, width })).toEqual(expected);
    }
    const lightHome = await readPalette({ dark: false, home: true });
    expect(lightHome.stage).toBe("rgb(248, 248, 250)");
});

test("light workspace gives the active nav pill and primary actions a soft, distinct fill", async () => {
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.setContent(`
        <html><head><style>${globalsCss}\n${workspaceCss}</style></head>
        <body><div class="app-user-workspace app-product-workspace">
            <aside class="app-workspace-sidebar"><div class="app-workspace-sidebar-nav">
                <a class="app-workspace-nav-link is-active"><span class="app-workspace-nav-active-pill"></span><span class="app-workspace-nav-title">首页</span></a>
                <a class="app-workspace-nav-link" data-nav-id="new"><span class="app-workspace-nav-title">新建项目</span></a>
            </div></aside>
            <button class="ant-btn ant-btn-primary"><span>新建助手</span></button>
        </div></body></html>
    `);
    const colors = await page.evaluate(() => {
        const style = (selector: string) => getComputedStyle(document.querySelector(selector)!);
        const channelValues = (value: string) => value.match(/\d+/g)!.slice(0, 3).map(Number);
        return {
            sidebar: channelValues(style(".app-workspace-sidebar").backgroundColor),
            activePill: channelValues(style(".app-workspace-nav-active-pill").backgroundColor),
            activeLink: channelValues(style(".app-workspace-nav-link.is-active").backgroundColor),
            newProject: channelValues(style('[data-nav-id="new"]').backgroundColor),
            newProjectText: channelValues(style('[data-nav-id="new"]').color),
            primaryButton: channelValues(style(".ant-btn-primary").backgroundColor),
            primaryButtonText: channelValues(style(".ant-btn-primary").color),
        };
    });
    const rgb = (value: number[]) => `rgb(${value.join(", ")})`;
    expect(rgb(colors.activePill)).not.toBe(rgb(colors.sidebar));
    expect(colors.activeLink.slice(3)).toEqual([]);
    expect(colors.activeLink.join(",")).toBe("0,0,0");
    expect(colors.newProject).toEqual(colors.activePill);
    expect(colors.primaryButton).toEqual(colors.activePill);
    // 浅色主题的主操作是柔和的浅灰底 + 深色文字，不再使用近黑底白字。
    expect(Math.min(...colors.newProject)).toBeGreaterThan(200);
    expect(Math.max(...colors.newProjectText)).toBeLessThan(80);
    expect(colors.primaryButtonText).toEqual(colors.newProjectText);
});

test("dark project folder and asset search do not keep the brighter gray fills", async () => {
    await readPalette({ dark: true, home: false });
    const colors = await page.evaluate(() => ({
        folder: getComputedStyle(document.querySelector(".libtv-folder-card-cover")!).backgroundImage,
        search: getComputedStyle(document.querySelector(".workspace-expandable-search-input")!).backgroundColor,
    }));
    const folderTop = colors.folder.match(/rgb\((\d+),\s*(\d+),\s*(\d+)\)/);
    expect(folderTop).not.toBeNull();
    expect(Number(folderTop![1])).toBeLessThanOrEqual(48);
    expect(colors.search).toBe("rgb(32, 32, 32)");
});
