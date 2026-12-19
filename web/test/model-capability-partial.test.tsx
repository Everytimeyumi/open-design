import { describe, expect, test } from "bun:test";
import { renderToStaticMarkup } from "react-dom/server";
import { ModelCapabilityEditor } from "../src/components/model-capability-editor";
import {
    defaultImageCapabilityConfig,
    modelCapabilityConfigFor,
    normalizeModelCapabilityConfig,
    type ModelCapabilityConfig,
} from "../src/lib/model-capabilities";

// 只覆盖 references 的部分配置样例（数值为构造值，用来验证「缺的字段按协议默认补齐、
// 已声明的字段保留」，不代表线上预置的取值）。
const MODELSCOPE_IMAGE_PARTIAL = {
    version: 1,
    image: {
        references: { promptMaxChars: 8000, maxImages: 0, maxImageBytes: 0 },
    },
} as unknown as ModelCapabilityConfig;

describe("部分图片能力配置", () => {
    test("缺少 size/quality 时按协议默认值补齐并保留预设 references", () => {
        const defaults = defaultImageCapabilityConfig("modelscope-image", "MiniMax/MiniMax-H3-Image");
        const normalized = normalizeModelCapabilityConfig(MODELSCOPE_IMAGE_PARTIAL, defaults);
        expect(normalized.image?.size.values).toEqual(defaults.size.values);
        expect(normalized.image?.size.default).toBe(defaults.size.default);
        expect(normalized.image?.quality.values).toEqual(defaults.quality.values);
        expect(normalized.image?.quality.default).toBe(defaults.quality.default);
        expect(normalized.image?.references.promptMaxChars).toBe(8000);
        expect(normalized.image?.references.maxImages).toBe(0);
        expect(normalized.image?.maxOutputs).toBe(defaults.maxOutputs);
    });

    test("能力编辑器渲染部分配置不再崩溃", () => {
        const all = renderToStaticMarkup(
            <ModelCapabilityEditor capability="image" model="MiniMax/MiniMax-H3-Image" protocol="modelscope-image" value={MODELSCOPE_IMAGE_PARTIAL} />,
        );
        expect(all).toContain("admin-capability-editor");
        const references = renderToStaticMarkup(
            <ModelCapabilityEditor capability="image" section="references" model="MiniMax/MiniMax-H3-Image" protocol="modelscope-image" value={MODELSCOPE_IMAGE_PARTIAL} />,
        );
        expect(references).toContain("最大参考图");
        expect(references).toContain("提示词最大字符数");
    });

    test("运行时解析渠道配置时补齐预设缺失字段", () => {
        const resolved = modelCapabilityConfigFor(
            {
                channels: [
                    {
                        id: "modelscope",
                        models: ["MiniMax/MiniMax-H3-Image"],
                        baseUrl: "https://api-inference.modelscope.cn/v1",
                        interfaceType: "modelscope-image",
                        modelProfiles: [
                            {
                                model: "MiniMax/MiniMax-H3-Image",
                                capability: "image",
                                protocol: "modelscope-image",
                                capabilityConfig: MODELSCOPE_IMAGE_PARTIAL,
                            },
                        ],
                    },
                ],
            },
            "modelscope::MiniMax/MiniMax-H3-Image",
        );
        expect(resolved.image?.size.values.length).toBeGreaterThan(0);
        // ModelScope 图片接口没有质量档（实测上游只吃 model/prompt/size/negative_prompt/seed/
        // steps/guidance/image_url/loras），所以补齐结果必须是「跟随协议默认 = 不支持」，
        // 而不是给一个选了也不生效的质量列表。
        expect(resolved.image?.quality.supported).toBe(false);
        expect(resolved.image?.quality.values).toEqual([]);
        expect(resolved.image?.references.promptMaxChars).toBe(8000);
    });
});
