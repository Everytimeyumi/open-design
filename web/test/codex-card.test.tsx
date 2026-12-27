import { expect, test } from "bun:test";
import { renderToStaticMarkup } from "react-dom/server";
import { CodexCard, isCodexHost, updateChallenge } from "../src/pages/settings/codex-card";

test("桌面和本机 Web 可显示登录入口，局域网与外部地址不可见", () => {
    for (const url of ["opendesign://app/", "http://localhost", "http://127.0.0.1:13091", "http://[::1]"]) {
        expect(isCodexHost(new URL(url))).toBe(true);
    }
    for (const url of ["opendesign://other", "http://localhost.invalid", "http://192.0.2.1", "file:///"]) {
        expect(isCodexHost(new URL(url))).toBe(false);
    }
});

test("双端 Codex 未检查完不能发起授权", () => {
    const html = renderToStaticMarkup(<CodexCard />);
    expect(html).toContain("Codex");
    expect(html).toContain("设备码登录");
    expect(html).toContain("disabled");
    expect(html).not.toContain("Continue with ChatGPT");
});

test("仅发起端显示一次性代码，状态轮询不覆盖，终止后清空", () => {
    expect(updateChallenge("", "start", { state: "pending", userCode: "FAKE-TEST" })).toBe("FAKE-TEST");
    expect(updateChallenge("", "status", { state: "pending", userCode: "FAKE-TEST" })).toBe("");
    expect(updateChallenge("FAKE-TEST", "status", { state: "pending" })).toBe("FAKE-TEST");
    for (const state of ["disconnected", "connected", "expired", "busy", "failed"] as const) {
        expect(updateChallenge("FAKE-TEST", "status", { state })).toBe("");
    }
});
