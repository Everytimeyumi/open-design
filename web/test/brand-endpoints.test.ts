import { expect, test } from "bun:test";
import { isOpenDesignEndpoint } from "../src/lib/opendesign-video-contracts";
import { brandStudioLabel, DEFAULT_PUBLIC_APPEARANCE, normalizePublicAppearance } from "../src/stores/use-appearance-store";
import { channelRequest } from "../src/services/api/custom-channel-relay";

test("default public appearance uses openDesign branding and bundled assets", () => {
    const appearance = normalizePublicAppearance();
    expect(appearance.brandName).toBe("openDesign");
    expect(appearance.brandSlug).toBe("opendesign");
    expect(appearance.logoUrl).toBe("/opendesign-logo-v1.svg");
    expect(appearance.darkLogoUrl).toBe("/opendesign-logo-dark-v1.svg");
    expect(appearance.authVideoUrl).toBe("");
    expect(appearance.authVideoPosterUrl).toBe("");
    expect(appearance.seoTitle).toBe("openDesign");
    expect(brandStudioLabel(appearance)).toBe("openDesign Studio");
    expect(DEFAULT_PUBLIC_APPEARANCE.footerCopyright).toContain("openDesign");
});

test("configured openDesign media origin keeps strict endpoint recognition and relay credentials", () => {
    const baseUrl = "https://example.test";
    const origin = "https://example.test";
    expect(isOpenDesignEndpoint(baseUrl + "/v1", origin)).toBe(true);
    const request = channelRequest({baseUrl, apiKey: "", apiFormat: "openai", credentialRef: "opendesign"}, baseUrl + "/v1/models");
    expect(request.url).toContain("/ai/custom");
    expect(JSON.stringify(request)).not.toContain("Bearer ");
    for (const invalidUrl of ["https://legacy-enterprise.example.com", "http://example.test", "https://example.test:444", "https://example.test.evil.test", "https://user@example.test", "https://evil.test/example.test"]) {
        expect(isOpenDesignEndpoint(invalidUrl, origin)).toBe(false);
    }
});

test("openDesign media contracts stay disabled until a real HTTPS origin is configured", () => {
    const previousOrigin = import.meta.env.VITE_OPENDESIGN_MEDIA_ORIGIN;
    try {
        delete import.meta.env.VITE_OPENDESIGN_MEDIA_ORIGIN;
        expect(isOpenDesignEndpoint("https://example.test")).toBe(false);
        expect(isOpenDesignEndpoint("https://example.test", "")).toBe(false);
        expect(isOpenDesignEndpoint("https://example.test", "http://example.test")).toBe(false);
        expect(isOpenDesignEndpoint("https://example.test", "https://user@example.test")).toBe(false);
    } finally {
        if (previousOrigin === undefined) delete import.meta.env.VITE_OPENDESIGN_MEDIA_ORIGIN;
        else import.meta.env.VITE_OPENDESIGN_MEDIA_ORIGIN = previousOrigin;
    }
});
