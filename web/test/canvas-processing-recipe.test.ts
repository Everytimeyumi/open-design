import { describe, expect, test } from "bun:test";

import { canvasProcessingRecipe } from "@/lib/canvas/canvas-processing-recipe";
import { CanvasNodeType } from "@/types/canvas";

function upscaleNode(config: Record<string, unknown>) {
    return {
        id: "up-1",
        type: CanvasNodeType.Image,
        title: "超分",
        position: { x: 0, y: 0 },
        width: 320,
        height: 240,
        metadata: {
            status: "succeeded",
            workflowOperation: {
                id: "image.ai-upscale",
                version: 1,
                config,
                inputs: [{ nodeId: "src-1", port: "image" }, { nodeId: "up-1", port: "processor" }],
            },
        },
    } as never;
}

describe("画布超分配方", () => {
    test("超分模型用「渠道::模型」表达，不再产出 preset 与 channelId", () => {
        const recipe = canvasProcessingRecipe(upscaleNode({
            channelId: "fal-channel",
            model: "fal-ai/topaz/upscale/image",
            scale: 3,
        }));
        expect(recipe?.config).toEqual({
            modelOption: "fal-channel::fal-ai/topaz/upscale/image",
            scale: 3,
            outputFormat: "png",
        });
    });

    test("缺渠道或模型时不产出可选模型", () => {
        const recipe = canvasProcessingRecipe(upscaleNode({ scale: 2 }));
        expect(recipe?.config?.modelOption).toBe("");
    });

    test("视频超分默认输出格式为 mp4", () => {
        const node = upscaleNode({ channelId: "fal-channel", model: "fal-ai/topaz/upscale/video", scale: 2 });
        node.type = CanvasNodeType.Video;
        const recipe = canvasProcessingRecipe(node);
        expect(recipe?.config?.outputFormat).toBe("mp4");
    });
});
