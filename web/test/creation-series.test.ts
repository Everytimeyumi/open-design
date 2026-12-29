import { expect, test } from "bun:test";
import { consistency, selectReferences, seriesPrompt, submissionIds, type AssetChoice } from "@/lib/canvas/creation-series";
import { CODEX_REFERENCE_LIMIT, codexImageInputError } from "@/lib/creation-models";

const shot = { id: "1", name: "镜头一", prompt: "小猫在客厅里玩", links: ["11"], snapshot: "" };
const assets: AssetChoice[] = Array.from({ length: 12 }, (_, i) => ({
    id: String(i), name: i === 9 ? "客厅" : "备选" + i, role: i === 9 ? "场景" : "角色", shared: true, required: i === 10,
    image: { id: String(i), dataUrl: "", name: "demo", type: "image/png" }, version: "v1",
}));

test("十二选八优先必选、直接连线与场景，允许手调，九张必选阻止提交", () => {
    const auto = selectReferences(shot, assets, CODEX_REFERENCE_LIMIT, true);
    expect(auto.selected.map(a => a.id)).toEqual(["10", "11", "9", "0", "1", "2", "3", "4"]);
    expect(auto.omitted.length).toBe(4);
    const edited = selectReferences(shot, assets, 8, true, { "0": false, "8": true });
    expect(edited.selected.map(a => a.id)).toEqual(["10", "8", "11", "9", "1", "2", "3", "4"]);
    expect(seriesPrompt(shot, edited.selected, true, "")).toContain("参考图 4 · 场景 · 客厅");
    expect(selectReferences(shot, assets.map((a, i) => ({ ...a, required: i < 9 })), 8, true).blocked).toBe(true);
    expect(selectReferences(shot, assets, 0, true).blocked).toBe(true);
});

test("同一任务可切换固定和探索，品牌、商品和 UI 按任务判断", () => {
    for (const prompt of ["探索六个小猫形象", "品牌多方案", "不同角色"]) expect(consistency("智能判断", [{ ...shot, prompt }])).toBe(false);
    for (const prompt of ["同款商品不同地点", "主角连续动作", "UI 组件复用"]) expect(consistency("智能判断", [{ ...shot, name: "", prompt }])).toBe(true);
    expect(consistency("自由探索", [shot])).toBe(false);
    expect(selectReferences(shot, assets, 8, false).selected.map(a => a.id)).toEqual(["10", "11"]);
});

test("每批样片只计一次，保留补六张，重做追加八张", () => {
    const ids = assets.slice(0, 8).map(a => a.id);
    const picks = ["0", "3"];
    expect(submissionIds("sample", ids, picks)).toEqual(picks);
    expect(submissionIds("keep", ids, picks)).toEqual(["1","2","4","5","6","7"]);
    for (const mode of ["all", "redo"] as const) expect(submissionIds(mode, ids, picks)).toEqual(ids);
});

test("多图仅在可接收图片的执行模型启用", () => {
    const input = { textCount: 1, imageCount: 8, videoCount: 0, audioCount: 0, characterCount: 0 };
    expect(codexImageInputError(input, true, true, CODEX_REFERENCE_LIMIT)).toBe("");
    expect(codexImageInputError(input, true, false, CODEX_REFERENCE_LIMIT)).toBeTruthy();
    expect(codexImageInputError({ ...input, imageCount: 9 }, true, true, CODEX_REFERENCE_LIMIT)).toBeTruthy();
});
