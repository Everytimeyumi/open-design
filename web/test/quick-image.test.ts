import { expect, test } from "bun:test";
import { quickImage } from "../src/pages/canvas/quick-image";
import { defaultTarget, targetPrompt } from "../src/components/image-target";

const refs = ["a", "b"].map(id => ({ id, nodeId: id, label: id, active: false, title: "生成结果", storageKey: id, kind: "image" as const }));
test("同名参考图保留顺序并去除选区重复", () => {
    const result = quickImage("@[node:b] @[node:a] 帮我生成两只鹦鹉打架的图片", refs, ["a"]);
    expect(result?.images.map(i => i.storageKey)).toEqual(["b", "a"]);
    expect(result?.prompt).toBe("参考图1 参考图2 帮我生成两只鹦鹉打架的图片");
    expect(quickImage("画一张图", [], [])?.images).toEqual([]);
});
test("批量、复杂和失效引用留给助手", () => {
    for (const text of ["生成两张图片", "生成一张图的提示词", "生成一组分镜图片", "@[node:x] 画一张图", "如何生成图片？"])
        expect(quickImage(text, refs, [])).toBeUndefined();
    expect(quickImage("画一张图", refs, ["x"])).toBeUndefined();
});
test("自动不改写，宽高和比例按目标传入", () => {
    expect(targetPrompt("画", defaultTarget)).toBe("画");
    expect(targetPrompt("画", { ...defaultTarget, ratio: "自定义" })).toContain("1920×1080");
    expect(targetPrompt("画", { ...defaultTarget, ratio: "9:16" })).toContain("9:16");
});
