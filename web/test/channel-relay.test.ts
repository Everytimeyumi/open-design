import { afterEach, expect, test } from "bun:test";

import { channelRequest } from "../src/services/api/custom-channel-relay";
import { MANAGED_OPENDESIGN_CREDENTIAL_REF } from "../src/stores/use-config-store";

const originalWindow = globalThis.window;

afterEach(() => {
    if (originalWindow) globalThis.window = originalWindow;
    else Reflect.deleteProperty(globalThis, "window");
});

function stubLocation(location: { protocol: string; hostname?: string }) {
    const shellWindow = new EventTarget();
    Object.defineProperty(shellWindow, "location", {
        configurable: true,
        value: { hostname: "", ...location },
    });
    globalThis.window = shellWindow as Window & typeof globalThis;
}

const ordinaryChannel = {
    baseUrl: "https://api.example.com",
    apiKey: "user-key",
    apiFormat: "openai" as const,
    headers: [{ name: "X-Test", value: "desktop" }],
};

const managedEnterprise = {
    baseUrl: "https://example.test",
    apiKey: "",
    apiFormat: "openai" as const,
    credentialRef: MANAGED_OPENDESIGN_CREDENTIAL_REF,
};

function expectBackendRelay(request: ReturnType<typeof channelRequest>, upstreamUrl: string, baseUrl: string) {
    expect(request.url).toBe("/api/ai/custom");
    expect(request.credentials).toBe("include");
    expect(request.headers["x-canvas-upstream-url"]).toBe(upstreamUrl);
    expect(request.headers["x-canvas-upstream-base-url"]).toBe(new URL(baseUrl).toString());
}

test("Desktop shell ordinary custom channels call the configured upstream directly", () => {
    stubLocation({ protocol: "opendesign:" });
    const request = channelRequest(ordinaryChannel, "https://api.example.com/v1/models", { Accept: "application/json" });
    expect(request.url).toBe("https://api.example.com/v1/models");
    expect(request.credentials).toBe("omit");
    expect(request.headers.authorization).toBe("Bearer user-key");
    expect(request.headers["x-test"]).toBe("desktop");
    expect(request.headers["x-canvas-upstream-url"]).toBeUndefined();
});

test("Desktop shell managed enterprise is backend-relayed without a WebView secret", () => {
    stubLocation({ protocol: "opendesign:" });
    const request = channelRequest(managedEnterprise, "https://example.test/v1/models");
    expectBackendRelay(request, "https://example.test/v1/models", "https://example.test");
    expect(request.headers.authorization).toBe("Bearer");
});

test("Desktop shell custom channel on example.test without credentialRef is not misidentified as managed", () => {
    stubLocation({ protocol: "opendesign:" });
    const request = channelRequest({ baseUrl: "https://example.test", apiKey: "user-key", apiFormat: "openai" }, "https://example.test/v1/models");
    expect(request.url).toBe("https://example.test/v1/models");
    expect(request.credentials).toBe("omit");
    expect(request.headers.authorization).toBe("Bearer user-key");
});

test("Browser-hosted ordinary custom channels are backend-relayed for CORS", () => {
    stubLocation({ protocol: "http:", hostname: "app" });
    const request = channelRequest(ordinaryChannel, "https://api.example.com/v1/models", { Accept: "application/json" });
    expectBackendRelay(request, "https://api.example.com/v1/models", "https://api.example.com");
    expect(request.headers.authorization).toBe("Bearer user-key");
    expect(request.headers["x-test"]).toBeUndefined();
    expect(request.headers["x-canvas-upstream-headers"]).toBeTruthy();
});

test("Browser-hosted managed enterprise is backend-relayed without a WebView secret", () => {
    stubLocation({ protocol: "http:", hostname: "app" });
    const request = channelRequest(managedEnterprise, "https://example.test/v1/models");
    expectBackendRelay(request, "https://example.test/v1/models", "https://example.test");
    expect(request.headers.authorization).toBe("Bearer");
});

test("lookalike enterprise hosts are not treated as the managed origin", () => {
    stubLocation({ protocol: "opendesign:" });
    const request = channelRequest(
        {
            baseUrl: "https://example.test.attacker.example",
            apiKey: "user-key",
            apiFormat: "openai",
        },
        "https://example.test.attacker.example/v1/models",
    );
    expect(request.url).toBe("https://example.test.attacker.example/v1/models");
    expect(request.credentials).toBe("omit");
    expect(request.headers["x-canvas-upstream-url"]).toBeUndefined();
    expect(request.headers.authorization).toBe("Bearer user-key");
});
