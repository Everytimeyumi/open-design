import { describe, expect, test } from "bun:test";

import { emitAssistantConfirm, subscribeAssistantConfirm } from "@/pages/canvas/canvas-assistant-confirm";

/**
 * 写操作确认事件总线：按 canvasId 分桶，只向该画布的订阅者投递。
 *
 * 弹窗组件靠它接住流里的 `require_confirm`；若投递错画布，用户的「允许」会发给别的会话。
 */
describe("助手写操作确认总线", () => {
    test("订阅者收到本画布的确认请求", () => {
        const seen: string[] = [];
        const off = subscribeAssistantConfirm("canvas-a", (request) => seen.push(request.toolCalls[0].id));
        emitAssistantConfirm("canvas-a", { toolCalls: [{ id: "c1", name: "canvas.node.update" }] });
        off();
        expect(seen).toEqual(["c1"]);
    });

    test("别的画布不会收到", () => {
        const seen: string[] = [];
        const off = subscribeAssistantConfirm("canvas-a", (request) => seen.push(request.toolCalls[0].id));
        emitAssistantConfirm("canvas-b", { toolCalls: [{ id: "c2", name: "canvas.node.update" }] });
        off();
        expect(seen).toEqual([]);
    });

    test("退订后不再收到，且没有订阅者时投递不抛错", () => {
        const seen: string[] = [];
        const off = subscribeAssistantConfirm("canvas-a", (request) => seen.push(request.toolCalls[0].id));
        off();
        emitAssistantConfirm("canvas-a", { toolCalls: [{ id: "c3", name: "canvas.node.update" }] });
        expect(seen).toEqual([]);
        expect(() => emitAssistantConfirm("canvas-none", { toolCalls: [] })).not.toThrow();
    });
});
