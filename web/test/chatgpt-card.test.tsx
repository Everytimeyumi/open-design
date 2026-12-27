import { expect, test } from "bun:test";
import { renderToStaticMarkup } from "react-dom/server";
import { ChatGPTCard } from "../src/pages/settings/chatgpt-card";

test("Web 模型配置可发现 ChatGPT，检查状态时不允许提交", () => {
    const html = renderToStaticMarkup(<ChatGPTCard />);
    expect(html).toContain("ChatGPT 登录");
    expect(html).toContain("未启用会员推理和生图");
    expect(html).toContain("disabled");
});
