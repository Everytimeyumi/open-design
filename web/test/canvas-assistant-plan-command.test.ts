import { describe, expect, test } from "bun:test";

import { parsePlanCommand } from "@/pages/canvas/canvas-assistant-plan-command";

/**
 * `/plan` 命令只对这一条消息生效：发送时剥掉前缀，下一条消息回到普通模式。
 */
describe("计划模式命令", () => {
    test("命令开头且后面有内容：进入计划模式并剥掉前缀", () => {
        expect(parsePlanCommand("/plan 拆分三个镜头")).toEqual({ planMode: true, message: "拆分三个镜头" });
        expect(parsePlanCommand("  /plan\t整理画布")).toEqual({ planMode: true, message: "整理画布" });
    });

    test("只写命令：进入计划模式但没有可发送的内容", () => {
        expect(parsePlanCommand("/plan")).toEqual({ planMode: true, message: "" });
        expect(parsePlanCommand("/plan   ")).toEqual({ planMode: true, message: "" });
    });

    test("命令必须独占一个词：/planning 仍是普通文字", () => {
        expect(parsePlanCommand("/planning 拆分镜头")).toEqual({ planMode: false, message: "/planning 拆分镜头" });
    });

    test("命令不在开头或没有命令：原样发送", () => {
        expect(parsePlanCommand("先 /plan 一下")).toEqual({ planMode: false, message: "先 /plan 一下" });
        expect(parsePlanCommand("整理画布")).toEqual({ planMode: false, message: "整理画布" });
        expect(parsePlanCommand("")).toEqual({ planMode: false, message: "" });
    });
});
