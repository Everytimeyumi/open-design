/**
 * 资产反代与存储解析回归。
 * 纯逻辑，不需要 Electron；重点验双 token 注入、别名重写、runtime-config 抹 token、
 * 以及 (dataDir, storageRoot) 二元组与品牌迁移判定。
 */
import { describe, expect, test } from "bun:test";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

import {
  buildUpstreamRequest, classifyAssetPath, filterResponseHeaders, isTrustedAssetRequest,
  rewriteAlias, runtimeConfigPayload,
} from "../src/asset-proxy.js";
import { fitToWorkArea, SHELL_URL, WINDOW_BACKGROUND, WINDOW_HEIGHT, WINDOW_WIDTH } from "../src/window.js";
import { explicitDataDir, LEGACY_BRAND, resolveDesktop, resolvePointer } from "../src/storage.js";

const PROXY_HEADERS = {
  "X-Desktop-Token": "launch-token",
  "X-Opendesign-Instance-Nonce": "nonce-value",
  "X-Opendesign-UI-Bootstrap": "ui-token",
};

describe("资产入口分流与别名", () => {
  test("路径分流", () => {
    expect(classifyAssetPath("/__desktop/runtime-config")).toBe("runtime-config");
    expect(classifyAssetPath("/api/projects")).toBe("api");
    expect(classifyAssetPath("/api")).toBe("api");
    expect(classifyAssetPath("/resources/abc/file")).toBe("api");
    expect(classifyAssetPath("/static/app.js")).toBe("static");
    expect(classifyAssetPath("/")).toBe("static");
  });

  test("legacy /resources/* 别名冻结", () => {
    expect(rewriteAlias("/resources")).toBe("/api/resources");
    expect(rewriteAlias("/resources/abc/file")).toBe("/api/resources/abc/file");
    expect(rewriteAlias("/api/projects")).toBe("/api/projects");
  });
});

describe("反代头注入", () => {
  const base = {
    endpoint: "http://127.0.0.1:18081",
    pathname: "/api/projects",
    search: "?page=1",
    method: "GET",
    headers: { origin: "opendesign://app", "sec-fetch-site": "same-origin", host: "app", connection: "keep-alive" },
  };

  test("注入 desktop token 与 nonce，去掉逐跳头", () => {
    const upstream = buildUpstreamRequest(base, PROXY_HEADERS);
    expect(upstream.url).toBe("http://127.0.0.1:18081/api/projects?page=1");
    expect(upstream.headers["X-Desktop-Token"]).toBe("launch-token");
    expect(upstream.headers["X-Opendesign-Instance-Nonce"]).toBe("nonce-value");
    expect(upstream.headers["X-Opendesign-UI-Bootstrap"]).toBe("ui-token");
    expect(upstream.headers.host).toBeUndefined();
    expect(upstream.headers.connection).toBeUndefined();
    expect(upstream.headers.origin).toBe("opendesign://app");
  });

  test("无可信来源时不注入 UI bootstrap", () => {
    // Go 判据是「Origin 被允许 或 Sec-Fetch-Site 同源」，两者都不成立才不注入。
    const upstream = buildUpstreamRequest({
      ...base, headers: { "sec-fetch-site": "cross-site" },
    }, PROXY_HEADERS);
    expect(upstream.headers["X-Opendesign-UI-Bootstrap"]).toBeUndefined();
    expect(upstream.headers["X-Desktop-Token"]).toBe("launch-token");
    // 且这种请求在信任门就被拒，根本到不了注入。
    expect(isTrustedAssetRequest({ "sec-fetch-site": "cross-site" })).toBe(false);
  });

  test("合法 Origin 即便 cross-site 也注入（与 Go 判据一致）", () => {
    const upstream = buildUpstreamRequest({
      ...base, headers: { origin: "opendesign://app", "sec-fetch-site": "cross-site" },
    }, PROXY_HEADERS);
    expect(upstream.headers["X-Opendesign-UI-Bootstrap"]).toBe("ui-token");
  });

  test("原头已有 UI bootstrap 时不覆盖", () => {
    const upstream = buildUpstreamRequest({
      ...base, headers: { ...base.headers, "x-opendesign-ui-bootstrap": "caller-token" },
    }, PROXY_HEADERS);
    expect(upstream.headers["x-opendesign-ui-bootstrap"]).toBe("caller-token");
  });

  test("页面自带 token/nonce 时按 Header.Set 覆盖，不产生大小写重复头", () => {
    // 同源回退下页面 fetch 包装会自带 X-Desktop-Token；若与注入的 "X-Desktop-Token"
    // 共存两个键，Node fetch 会合并成「a, a」，sidecar 的 compare_digest 必然失败。
    const upstream = buildUpstreamRequest({
      ...base,
      headers: {
        ...base.headers, "x-desktop-token": "page-token", "x-opendesign-instance-nonce": "page-nonce",
        "x-opendesign-ui-bootstrap": "caller-token",
      },
    }, PROXY_HEADERS);
    const tokenKeys = Object.keys(upstream.headers).filter((k) => k.toLowerCase() === "x-desktop-token");
    const nonceKeys = Object.keys(upstream.headers).filter((k) => k.toLowerCase() === "x-opendesign-instance-nonce");
    const uiKeys = Object.keys(upstream.headers).filter((k) => k.toLowerCase() === "x-opendesign-ui-bootstrap");
    expect(tokenKeys).toEqual(["X-Desktop-Token"]);
    expect(nonceKeys).toEqual(["X-Opendesign-Instance-Nonce"]);
    expect(uiKeys).toHaveLength(1);
    expect(upstream.headers["X-Desktop-Token"]).toBe("launch-token");
    expect(upstream.headers["X-Opendesign-Instance-Nonce"]).toBe("nonce-value");
    expect(upstream.headers["x-opendesign-ui-bootstrap"]).toBe("caller-token");
  });

  test("别名走反代时同样重写", () => {
    const upstream = buildUpstreamRequest({ ...base, pathname: "/resources/r1/file" }, PROXY_HEADERS);
    expect(upstream.url).toBe("http://127.0.0.1:18081/api/resources/r1/file?page=1");
  });

  test("GET 不带 body，POST 带 body", () => {
    expect(buildUpstreamRequest(base, PROXY_HEADERS).body).toBeUndefined();
    const post = buildUpstreamRequest({
      ...base, method: "POST", body: new Uint8Array([1, 2, 3]),
    }, PROXY_HEADERS);
    expect(post.body).toEqual(new Uint8Array([1, 2, 3]));
  });

  test("来源不可信时拒绝", () => {
    expect(isTrustedAssetRequest({ origin: "https://evil.example" })).toBe(false);
    expect(isTrustedAssetRequest({ "sec-fetch-site": "cross-site" })).toBe(false);
    expect(isTrustedAssetRequest({ origin: "opendesign://app" })).toBe(true);
  });
});

describe("runtime-config 与响应头", () => {
  test("跨站读取抹掉 UIBootstrapToken", () => {
    const state = { state: "ready", baseURL: "http://127.0.0.1:18081/api", launchToken: "l", uiBootstrapToken: "ui" };
    const stripped = runtimeConfigPayload(state, { "sec-fetch-site": "cross-site" });
    expect(stripped.uiBootstrapToken).toBeUndefined();
    expect(stripped.launchToken).toBe("l");
    const kept = runtimeConfigPayload(state, { "sec-fetch-site": "same-origin" });
    expect(kept.uiBootstrapToken).toBe("ui");
  });

  test("响应头保留 Range/ETag/SSE 相关，去掉逐跳头", () => {
    const headers = new Headers({
      "content-type": "text/event-stream", "content-range": "bytes 0-1/2",
      "accept-ranges": "bytes", etag: '"x"', "transfer-encoding": "chunked", connection: "keep-alive",
    });
    const filtered = filterResponseHeaders(headers);
    expect(filtered["content-type"]).toBe("text/event-stream");
    expect(filtered["content-range"]).toBe("bytes 0-1/2");
    expect(filtered.etag).toBe('"x"');
    expect(filtered["transfer-encoding"]).toBeUndefined();
    expect(filtered.connection).toBeUndefined();
  });
});

describe("窗口 chrome", () => {
  test("尺寸/背景/加载 URL 冻结", () => {
    expect(WINDOW_WIDTH).toBe(1440);
    expect(WINDOW_HEIGHT).toBe(960);
    expect(WINDOW_BACKGROUND).toBe("#0D0F12");
    expect(SHELL_URL).toBe("opendesign://app/");
  });

  test("工作区钳制并居中", () => {
    const rect = fitToWorkArea({ x: 0, y: 0, width: 1200, height: 800 });
    expect(rect).toEqual({ width: 1200, height: 800, x: 0, y: 0 });
    const big = fitToWorkArea({ x: 100, y: 50, width: 2000, height: 1500 });
    expect(big).toEqual({ width: 1440, height: 960, x: 380, y: 320 });
  });
});

describe("存储解析", () => {
  test("显式目录 storageRoot 为空（拒绝迁移）", () => {
    const root = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), "od-storage-")));
    const ws = path.join(root, "ws");
    fs.mkdirSync(ws);
    expect(explicitDataDir(["--data-dir", ws])).toBe(ws);
    expect(resolveDesktop(["--data-dir", ws])).toEqual({ dataDir: ws, storageRoot: "" });
    fs.rmSync(root, { recursive: true, force: true });
  });

  test("显式目录允许尚未创建（与 Go Clean 语义一致）", () => {
    const root = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), "od-storage-")));
    const fresh = path.join(root, "fresh");
    expect(fs.existsSync(fresh)).toBe(false);
    expect(explicitDataDir([`--data-dir=${fresh}`])).toBe(fresh);
    expect(resolveDesktop(["--data-dir", fresh])).toEqual({ dataDir: fresh, storageRoot: "" });
    fs.rmSync(root, { recursive: true, force: true });
  });

  test("指针文件解析与 BOM 容忍", () => {
    const root = fs.mkdtempSync(path.join(os.tmpdir(), "od-pointer-"));
    const target = path.join(root, "real-ws");
    fs.mkdirSync(target);
    fs.writeFileSync(path.join(root, "storage-location.json"),
      "\uFEFF" + JSON.stringify({ dataDir: target }));
    expect(resolvePointer(root)).toBe(target);
    fs.rmSync(root, { recursive: true, force: true });
  });

  test("指针指向不存在的盘报错而非静默建空目录", () => {
    const root = fs.mkdtempSync(path.join(os.tmpdir(), "od-missing-"));
    fs.writeFileSync(path.join(root, "storage-location.json"),
      JSON.stringify({ dataDir: path.join(root, "gone") }));
    expect(() => resolvePointer(root)).toThrow("存储目录无法访问");
    fs.rmSync(root, { recursive: true, force: true });
  });

  test("品牌根为 openDesign，旧根为 OpenDesign", () => {
    expect(path.basename(resolveDesktop([]).storageRoot || "openDesign")).toBe("openDesign");
    expect(LEGACY_BRAND).toBe("OpenDesign");
  });
});
