import { describe, expect, test } from "bun:test";

import { generatedImageDataUrl } from "@/lib/canvas/canvas-generated-image";

describe("generatedImageDataUrl", () => {
    test("后端直接回 dataUrl 时原样返回", async () => {
        const url = await generatedImageDataUrl({ dataUrl: "data:image/png;base64,AAAA" });
        expect(url).toBe("data:image/png;base64,AAAA");
    });

    test("资源化结果只带 storageKey 时仍能取到图片", async () => {
        // 后端资源化后 result_json 只带 resourceId，dataUrl 是空串；
        // 旧实现直接抛「后端任务没有返回图片」，导致转角度/局部重绘/表情编辑全部失败。
        let requestedKey = "";
        const url = await generatedImageDataUrl(
            { dataUrl: "", storageKey: "resource:9768e5047db4371a25209b469616a08a", width: 1024, height: 1024 },
            { resolve: async (storageKey) => { requestedKey = storageKey; return "data:image/png;base64,BBBB"; } },
        );
        expect(requestedKey).toBe("resource:9768e5047db4371a25209b469616a08a");
        expect(url).toBe("data:image/png;base64,BBBB");
    });

    test("既没有 dataUrl 也没有 storageKey 时才报「没有返回图片」", async () => {
        await expect(generatedImageDataUrl({ dataUrl: "" })).rejects.toThrow("后端任务没有返回图片");
    });

    test("storageKey 取不到内容时报错而不是静默返回空串", async () => {
        await expect(
            generatedImageDataUrl(
                { dataUrl: "", storageKey: "resource:missing" },
                { resolve: async () => "" },
            ),
        ).rejects.toThrow("后端任务没有返回图片");
    });
});
