import { createHash, createPublicKey, randomBytes, verify, type JsonWebKey } from "node:crypto";
import { createServer } from "node:http";
import { once } from "node:events";

const issuer = "https://auth.openai.com";
const resource = "https://api.openai.com/v1";
const dynamic = "dynamic_agent_client";
const random = () => randomBytes(32).toString("base64url");
const hash = (s: string) => createHash("sha256").update(s).digest("base64url");
export type Registration = { clientId: string; subjectHash: string };
type Request = (url: string, init: RequestInit) => Promise<Response>;

function check(value: unknown): asserts value {
  if (!value) throw new Error("授权校验失败");
}

// 只信任固定发行方的公钥，不使用令牌中指定的密钥地址。
function identity(token: string, keys: JsonWebKey[], clientId: string, nonce: string) {
  const parts = token.split(".");
  check(parts.length === 3);
  const [header, payload, signature] = parts;
  const decode = (s: string) => JSON.parse(Buffer.from(s, "base64url").toString());
  const { alg, kid } = decode(header);
  check(alg === "RS256" && typeof kid === "string" && kid);
  const jwk = keys.find(k => k.kid === kid && k.kty === "RSA" &&
    (!k.use || k.use === "sig") && (!k.alg || k.alg === alg));
  check(jwk);
  check(verify("RSA-SHA256", Buffer.from(header + "." + payload),
    createPublicKey({key:jwk, format:"jwk"}), Buffer.from(signature,"base64url")));
  const { iss, aud, azp, exp, sub, nonce: returned, nbf, iat } = decode(payload);
  const now = Date.now()/1000;
  check(iss === issuer && returned === nonce && typeof sub === "string" && sub);
  check(aud === clientId || (Array.isArray(aud) && aud.length === 1 && aud[0] === clientId));
  check(azp === undefined || azp === clientId);
  check(Number.isSafeInteger(exp) && exp > now);
  for (const time of [nbf, iat]) check(time === undefined || (Number.isSafeInteger(time) && time <= now + 30));
  return { registration: { clientId, subjectHash: hash(sub) }, expiresAt: exp * 1000 };
}

/** 兼容早期保存的裸 UUID，向授权服务始终发送 UUIDv4 URI。 */
export function hostURI(host: string) {
  const uuid = host.replace(/^urn:uuid:/, "");
  check(/^[a-f0-9]{8}-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}$/.test(uuid));
  return "urn:uuid:" + uuid;
}

/** 仅请求身份，单次监听器在取消或收到合法 state 后关闭。原始令牌不离开本函数。 */
export async function login(host: string, previous: Registration | undefined, signal: AbortSignal,
  open: (url: string) => Promise<void>, request: Request = fetch) {
  signal.throwIfAborted();
  const state = random(), nonce = random(), verifier = random();
  const server = createServer();
  try {
    server.listen(0,"127.0.0.1");
    await once(server,"listening",{signal});
    const addr = server.address();
    check(addr && typeof addr !== "string");
    const callback = new URL("http://127.0.0.1:" + addr.port + "/auth/callback");
    const params = new URLSearchParams({
      client_id: previous?.clientId ?? dynamic, ext_agent_host_id: hostURI(host),
      response_type:"code", redirect_uri:callback.href, scope:"openid profile email",
      resource, state, nonce, code_challenge_method:"S256", code_challenge:hash(verifier),
    });
    if (!previous) params.set("agent_name_hint","openDesign");
    const result = await new Promise<URLSearchParams>((resolve,reject) => {
      let used = false;
      signal.addEventListener("abort", () => reject(new Error("取消")), {once:true});
      server.on("request",(req,res) => {
        res.setHeader("Cache-Control","no-store");
        res.setHeader("Referrer-Policy","no-referrer");
        res.setHeader("Connection","close");
        let url: URL;
        try { url = new URL(req.url ?? "",callback); }
        catch { res.writeHead(400).end(); return; }
        if (used || req.method !== "GET" || req.headers.host !== callback.host ||
            url?.origin !== callback.origin || url.pathname !== callback.pathname ||
            url.searchParams.get("state") !== state || url.searchParams.getAll("state").length !== 1) {
          res.writeHead(400).end();
          return;
        }
        used = true;
        res.end("Return to openDesign to check sign-in status.");
        resolve(url.searchParams);
      });
      open(issuer + "/api/accounts/authorize?" + params).catch(reject);
    });
    check(!result.has("error") && result.getAll("code").length === 1 && result.getAll("client_id").length <= 1);
    const clientId = result.get("client_id") ?? previous?.clientId;
    const code = result.get("code");
    check(code && clientId && clientId !== dynamic && (!previous || clientId === previous.clientId));
    const json = async (path: string, init: RequestInit = {}) => {
      const response = await request(issuer + path, {...init, signal, redirect:"error"});
      check(response.ok);
      return await response.json();
    };
    const tokens = await json("/api/accounts/oauth/token", {method:"POST", body:new URLSearchParams({
      grant_type:"authorization_code", client_id:clientId, code, code_verifier:verifier,
      redirect_uri:callback.href, resource,
    })});
    const {keys} = await json("/.well-known/jwks.json");
    const session = identity(tokens.id_token,keys,clientId,nonce);
    check(!previous || previous.subjectHash === session.registration.subjectHash);
    signal.throwIfAborted();
    return session;
  } finally {
    server.close();
    server.closeAllConnections();
  }
}
