import { describe, expect, test } from "bun:test";

import { contextUsagePercent, formatContextTokens } from "@/pages/canvas/canvas-assistant-context-usage";

/**
 * 上下文用量入口的 token 文案与窗口占用百分比：
 * 小于 1000 原样显示，千位以上用 k；窗口未声明时不给百分比。
 */
describe("上下文用量 token 文案", () => {
    test("空值与非正数显示 0", () => {
        expect(formatContextTokens(0)).toBe("0");
        expect(formatContextTokens(-5)).toBe("0");
        expect(formatContextTokens(Number.NaN)).toBe("0");
    });

    test("小于 1000 时按整数显示", () => {
        expect(formatContextTokens(512)).toBe("512");
    });

    test("千位以上用 k，十万以上不显示小数", () => {
        expect(formatContextTokens(1500)).toBe("1.5k");
        expect(formatContextTokens(12345)).toBe("12.3k");
        expect(formatContextTokens(128000)).toBe("128k");
    });
});

describe("上下文窗口占用百分比", () => {
    test("按已用 / 窗口计算，保留一位小数", () => {
        expect(contextUsagePercent(22000, 100000)).toBe(22);
        expect(contextUsagePercent(1234, 100000)).toBe(1.2);
    });

    test("窗口未声明或已用为 0 时不伪造百分比", () => {
        expect(contextUsagePercent(3928, 0)).toBe(0);
        expect(contextUsagePercent(0, 128000)).toBe(0);
        expect(contextUsagePercent(Number.NaN, 128000)).toBe(0);
    });

    test("超出窗口时封顶 100", () => {
        expect(contextUsagePercent(200000, 128000)).toBe(100);
    });
});
