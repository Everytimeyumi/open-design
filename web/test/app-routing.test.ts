import { describe, expect, test } from "bun:test";

import {
    appHref,
    appPathname,
    appPathnameFrom,
    appSearch,
    rewrittenNativeHashHref,
    usesNativeHashRouting,
    workspaceRouterHistoryKind,
    type AppRoutingRuntime,
} from "@/lib/app-routing";

function browser(pathname = "/canvas/abc", search = ""): AppRoutingRuntime {
    return {
        location: {
            protocol: "https:",
            hostname: "app.example",
            pathname,
            search,
            hash: "",
            href: `https://app.example${pathname}${search}`,
            origin: "https://app.example",
        },
    };
}

function nativeShell(hash = "#/canvas/abc", search = ""): AppRoutingRuntime {
    return {
        location: {
            protocol: "opendesign:",
            hostname: "app",
            host: "app",
            pathname: "/",
            search,
            hash,
            href: `opendesign://app/${hash}`,
            origin: "opendesign://app",
        },
    };
}

function nativeBinding(pathname = "/", hash = ""): AppRoutingRuntime {
    return {
        location: {
            protocol: "http:",
            hostname: "127.0.0.1",
            pathname,
            search: "",
            hash,
            href: `http://127.0.0.1:3000${pathname}${hash}`,
            origin: "http://127.0.0.1:3000",
        },
        desktopApp: { StartupState: () => Promise.resolve({ state: "ready" }) },
    };
}

describe("native hash routing detection", () => {
    test("browser keeps history routing", () => {
        expect(usesNativeHashRouting(browser())).toBe(false);
        expect(workspaceRouterHistoryKind(browser())).toBe("browser");
    });

    test("opendesign: protocol and DesktopApp binding use hash routing", () => {
        expect(workspaceRouterHistoryKind(nativeShell())).toBe("hash");
        expect(workspaceRouterHistoryKind(nativeBinding())).toBe("hash");
    });
});

describe("route URL contract", () => {
    test("embedded routes retain the temporary basename in URLs and expose app-relative paths", () => {
        const runtime = { ...browser("/opendesign/app/session-1/canvas/abc", "?view=grid"), basePath: "/opendesign/app/session-1" };
        expect(workspaceRouterHistoryKind(runtime)).toBe("browser");
        expect(appPathname(runtime)).toBe("/canvas/abc");
        expect(appSearch(runtime)).toBe("?view=grid");
        expect(appHref("/settings?section=channels", runtime)).toBe("https://app.example/opendesign/app/session-1/settings?section=channels");
        expect(appPathnameFrom("https://app.example/opendesign/app/session-1/canvas/abc", runtime)).toBe("/canvas/abc");
        expect(appPathnameFrom("/canvas/abc", runtime)).toBe("/canvas/abc");
        expect(appPathname({ ...runtime, location: { ...runtime.location, pathname: runtime.basePath } })).toBe("/");
        expect(appPathname({ ...runtime, location: { ...runtime.location, pathname: `${runtime.basePath}-other/canvas/abc` } })).toBe(`${runtime.basePath}-other/canvas/abc`);
    });

    test("browser canvas href stays on the document path", () => {
        const href = appHref("/canvas/abc", browser("/"));
        const url = new URL(href);
        expect(url.pathname).toBe("/canvas/abc");
        expect(url.hash).toBe("");
        expect(appPathname(browser("/canvas/abc"))).toBe("/canvas/abc");
    });

    test("native canvas href reloads index.html, not the deep path", () => {
        const mac = appHref("/canvas/abc", nativeShell("#"));
        expect(mac).toBe("opendesign://app/#/canvas/abc");
        const macUrl = new URL(mac);
        expect(macUrl.pathname === "/" || macUrl.pathname === "").toBe(true);
        expect(macUrl.hash).toBe("#/canvas/abc");

        const win = new URL(appHref("/canvas/abc", nativeShell("#")));
        expect(win.protocol).toBe("opendesign:"); expect(win.host).toBe("app");
        expect(win.pathname).toBe("/");
        expect(win.hash).toBe("#/canvas/abc");
        expect(appPathname(nativeShell("#/canvas/abc"))).toBe("/canvas/abc");
        expect(appPathname(nativeShell("#/canvas/abc?note=1"))).toBe("/canvas/abc");
        expect(appSearch(nativeShell("#/canvas/abc?note=1"))).toBe("?note=1");
    });

    test("leftover native path URLs rewrite to hash before the router starts", () => {
        const leftover = nativeBinding("/canvas/abc");
        expect(rewrittenNativeHashHref(leftover)).toBe("http://127.0.0.1:3000/#/canvas/abc");
        expect(rewrittenNativeHashHref(nativeBinding("/api/health"))).toBeUndefined();
        expect(rewrittenNativeHashHref(nativeBinding("/assets/index.js"))).toBeUndefined();
        expect(rewrittenNativeHashHref(browser("/canvas/abc"))).toBeUndefined();
    });

    test("API and media URLs stay on the document origin path", () => {
        const nativeHref = appHref("/canvas/abc", nativeShell("#"));
        const api = new URL("/api/resources/res-1/file", nativeHref);
        expect(api.pathname).toBe("/api/resources/res-1/file");
        expect(api.hash).toBe("");
        expect(api.protocol).toBe("opendesign:"); expect(api.host).toBe("app");
        const browserMedia = new URL("/api/resources/res-1/file", appHref("/canvas/abc", browser("/")));
        expect(browserMedia.pathname).toBe("/api/resources/res-1/file");
        expect(browserMedia.hash).toBe("");
    });

    test("diagnostics and preload read the hash route on native", () => {
        expect(appPathnameFrom(undefined, nativeShell("#/canvas/abc"))).toBe("/canvas/abc");
        expect(appPathnameFrom("opendesign://app/#/canvas/abc", nativeShell("#/canvas/abc"))).toBe("/canvas/abc");
        expect(appPathnameFrom("/canvas/abc", browser("/canvas/abc"))).toBe("/canvas/abc");
        expect(appPathnameFrom("https://app.example/canvas/abc", browser("/canvas/abc"))).toBe("/canvas/abc");
        expect(appHref("/settings?section=channels", nativeShell("#"))).toBe("opendesign://app/#/settings?section=channels");
        expect(new URL(appHref("/settings?section=channels", browser("/"))).pathname).toBe("/settings");
    });
});
