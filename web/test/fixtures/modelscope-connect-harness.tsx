import { createRoot } from "react-dom/client";
import { App, ConfigProvider } from "antd";
import { getAntThemeConfig } from "../../src/lib/app-theme";
import { ChannelSettingsPane } from "../../src/pages/settings/channel-settings-pane";
import { ModelServiceEditor } from "../../src/pages/settings/model-service-editor";
import { createModelChannel, useConfigStore, type ModelChannel } from "../../src/stores/use-config-store";

const params = new URLSearchParams(location.search);
const scenario = params.get("scenario") || "new";
const dark = params.get("theme") === "dark";

function initialChannel(): ModelChannel | undefined {
    if (scenario === "edit-connected") {
        return createModelChannel({
            id: "ms-chan",
            name: "魔搭 · mock_user",
            baseUrl: "https://api-inference.modelscope.cn/v1",
            apiKey: "ms-test-token-1234567890",
            accountName: "mock_user",
            accountAvatarUrl: "",
            accountStatus: "connected",
            models: [],
        });
    }
    if (scenario === "edit-broken-avatar") {
        return createModelChannel({
            id: "ms-chan",
            name: "魔搭 · mock_user",
            baseUrl: "https://api-inference.modelscope.cn/v1",
            apiKey: "ms-test-token-1234567890",
            accountName: "mock_user",
            accountAvatarUrl: "https://invalid.invalid/a.png",
            accountStatus: "connected",
            models: [],
        });
    }
    if (scenario === "pane-expired") {
        return createModelChannel({
            id: "ms-chan",
            name: "魔搭 · mock_user",
            baseUrl: "https://api-inference.modelscope.cn/v1",
            apiKey: "",
            hasApiKey: true,
            accountName: "mock_user",
            accountAvatarUrl: "https://invalid.invalid/a.png",
            accountStatus: "expired",
            models: ["Qwen/Qwen3.5-35B-A3B"],
            modelProfiles: [{ model: "Qwen/Qwen3.5-35B-A3B", capability: "text", protocol: "chat-completion" }],
        });
    }
    return undefined;
}

const channel = initialChannel();
if (scenario === "pane-expired" && channel) {
    const current = useConfigStore.getState().config;
    useConfigStore.setState({ config: { ...current, channels: [channel] } });
}

const saved: Array<{ name: string; accountName?: string; accountStatus?: string }> = [];
(globalThis as unknown as { __saved: typeof saved }).__saved = saved;

function Harness() {
    if (scenario === "pane-expired") return <ChannelSettingsPane />;
    return (
        <ModelServiceEditor
            initial={channel}
            onClose={() => {}}
            onSave={async (next) => {
                saved.push({ name: next.name, accountName: next.accountName, accountStatus: next.accountStatus });
            }}
        />
    );
}

createRoot(document.getElementById("root")!).render(
    <ConfigProvider theme={getAntThemeConfig(dark)}>
        <App>
            <Harness />
        </App>
    </ConfigProvider>,
);
