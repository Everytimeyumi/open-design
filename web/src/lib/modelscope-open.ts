import { modelscopeLinkUrl, type ModelScopeLinkKind } from "@/lib/modelscope-connect";
import { getDesktopAppBinding } from "@/services/desktop-runtime";

const ALLOWED_LINK_KINDS: ReadonlySet<string> = new Set(["token", "account", "binding-doc"]);

/** 打开魔搭官方页面：桌面壳走受限桥方法，浏览器形态回落 window.open。 */
export async function openModelscopeLink(kind: ModelScopeLinkKind): Promise<void> {
    if (!ALLOWED_LINK_KINDS.has(kind)) return;
    const url = modelscopeLinkUrl(kind);
    const binding = getDesktopAppBinding();
    if (binding?.OpenModelScopeURL) {
        await binding.OpenModelScopeURL(url);
        return;
    }
    window.open(url, "_blank", "noopener,noreferrer");
}
