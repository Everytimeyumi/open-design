import { expect, test } from "bun:test";
import { createHash, generateKeyPairSync, sign } from "node:crypto";
import { hostURI, login, type Registration } from "../src/chatgpt";

const fakeHost = "00000000-0000-4000-8000-000000000001";
test("主机 UUID 转换为授权 URI，拒绝损坏的标识", () => {
  expect(hostURI(fakeHost)).toBe("urn:uuid:" + fakeHost);
  expect(hostURI("urn:uuid:" + fakeHost)).toBe("urn:uuid:" + fakeHost);
  expect(() => hostURI("-".repeat(36))).toThrow();
});

const keys = generateKeyPairSync("rsa", { modulusLength: 2048 });
const encode = (value: unknown) => Buffer.from(JSON.stringify(value)).toString("base64url");
const hash = (s: string) => createHash("sha256").update(s).digest("base64url");

async function simulate(mode: string, previous?: Registration) {
  let params: URLSearchParams;
  const controller = new AbortController();
  return login(fakeHost, previous, controller.signal, async (url) => {
    params = new URL(url).searchParams;
    expect(params.get("ext_agent_host_id")).toBe("urn:uuid:" + fakeHost);
    expect(params.get("scope")).toBe("openid profile email");
    expect(params.has("agent_name_hint")).toBe(!previous);
    const cb = new URL(params.get("redirect_uri")!);
    expect(cb.hostname).toBe("127.0.0.1");
    if (mode === "abort") return controller.abort();
    cb.searchParams.set("state", "wrong");
    expect((await fetch(cb)).status).toBe(400);
    cb.searchParams.set("state", params.get("state")!);
    cb.searchParams.set("code", "dummy");
    if (!previous || mode === "client") cb.searchParams.set("client_id", mode === "client" ? "other" : "fake-client");
    if (mode === "deny") cb.searchParams.set("error", "access_denied");
    await fetch(cb);
  }, async (url, init) => {
    expect(init.redirect).toBe("error");
    if (url.endsWith("jwks.json")) return Response.json({ keys: [{ ...keys.publicKey.export({format:"jwk"}), kid:"test" }] });
    const body = new URLSearchParams(String(init.body));
    expect(hash(body.get("code_verifier")!)).toBe(params.get("code_challenge")!);
    expect(body.get("redirect_uri")).toBe(params.get("redirect_uri"));
    const claims = {
      iss:"https://auth.openai.com", sub: mode === "switch" ? "other" : "subject",
      aud:mode === "aud" ? "wrong" : "fake-client", nonce:mode === "nonce" ? "" : params.get("nonce"),
      exp: mode === "expired" ? 1 : Math.floor(Date.now()/1000)+600,
    };
    const data = encode({alg:"RS256",kid:"test"})+"."+encode(claims);
    const signature = sign("sha256",Buffer.from(data),keys.privateKey).toString("base64url");
    return Response.json({id_token:data+"."+(mode === "signature" ? "bad" : signature)});
  });
}

test("注册后复用，不保存身份令牌", async () => {
  const first = await simulate("ok");
  expect(Object.keys(first.registration).sort()).toEqual(["clientId","subjectHash"]);
  expect((await simulate("ok",first.registration)).registration).toEqual(first.registration);
  for (const mode of ["client","switch"]) await expect(simulate(mode, first.registration)).rejects.toThrow();
});
for (const mode of ["deny","abort","nonce","aud","expired","signature"]) {
  test("拒绝 " + mode, async () => { await expect(simulate(mode)).rejects.toThrow(); });
}

import { accountSession } from "../src/chatgpt-session";

test("桌面登录去重、取消后丢弃迟到结果并允许重试", async () => {
  let calls = 0;
  const account = accountSession(async () => {
    calls++;
    return { expiresAt: Date.now()+60000 };
  }, () => {});
  const pending = account.start();
  void account.start();
  expect(calls).toBe(1);
  account.reset();
  await pending;
  expect(account.status()).toBe("未登录");
  await account.start();
  expect(account.status()).toBe("身份已验证");
  account.reset();
  expect(account.status()).toBe("未登录");
});

test("桌面登录过期或失败不保留已登录状态", async () => {
  const account = accountSession(async () => ({ expiresAt: 1 }), () => {});
  await account.start();
  expect(account.status()).toBe("已过期");
  const failed = accountSession(async () => {throw new Error("模拟失败");}, () => {});
  await failed.start();
  expect(failed.status()).toBe("登录失败");
});
