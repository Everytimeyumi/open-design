/**
 * sidecar 握手与凭据卫生（等价 assistantruntime/{instance,env,process}.go）。
 *
 * 端口经 env 传递、**从不经 argv**；父进程预监听后把 fd 交给子进程（Node 的 stdio[3]
 * 天然映射到 fd 3，等价 Go 的 ExtraFiles[0]）。nonce 只进 env，proof 才进 health。
 * 第三方模型密钥一律剥离，避免壳的环境把凭据泄进 sidecar 日志。
 */
import { createHash, randomBytes } from "node:crypto";

export const INSTANCE_HEADER = "X-Opendesign-Instance-Nonce";

const TUNABLE_AGENT_ENV = new Set([
  "OPENDESIGN_AGENT_MAX_TOKENS", "OPENDESIGN_AGENT_CONTEXT_WINDOW", "OPENDESIGN_AGENT_TURN_TIMEOUT_MS",
  "OPENDESIGN_AGENT_MAX_REQUESTS_PER_TURN", "OPENDESIGN_AGENT_MAX_TOOL_STEPS_PER_TURN",
  "OPENDESIGN_AGENT_TOTAL_REQUEST_BUDGET", "OPENDESIGN_AGENT_ALLOWED_ORIGIN", "OPENDESIGN_AGENT_READ_ONLY",
  "OPENDESIGN_AGENT_MAX_REQUESTS", "OPENDESIGN_AGENT_THINKING",
]);

const THIRD_PARTY_KEY = /(^|_)(OPENAI|ANTHROPIC|GEMINI|GOOGLE|AWS|AZURE|COHERE|MISTRAL|DEEPSEEK|MOONSHOT|DASHSCOPE|MODELSCOPE)(_|$)/i;

export function randomNonce(): string {
  return randomBytes(16).toString("hex");
}

export function instanceProof(nonce: string): string {
  if (!nonce) return "";
  return createHash("sha256").update(nonce).digest("hex").slice(0, 16);
}

/** 等价 env.go:77-101 stripInheritedKey：只保留可调参数，其余 OPENDESIGN_AGENT_* 与第三方密钥剥离。 */
export function stripInheritedKey(name: string): boolean {
  const upper = name.toUpperCase();
  if (upper === "OPENDESIGN_OWNER_TOKEN" || upper === "OPENDESIGN_OPS_URL"
    || upper === "OPENDESIGN_OPS_PIPE" || upper === "OPENDESIGN_AGENT_HOST_URL") return true;
  if (upper.startsWith("OPENDESIGN_AGENT_")) return !TUNABLE_AGENT_ENV.has(upper);
  return THIRD_PARTY_KEY.test(upper) && /(KEY|TOKEN|SECRET|CREDENTIAL)/i.test(upper);
}

export interface HandshakeInput {
  dataDir: string;
  /** 默认根模式才非空：壳把「可迁移的默认根」交给 Python 判定，显式 --data-dir 时为空。 */
  storageRoot: string;
  port: number;
  listenFd: number;
  launchToken: string;
  uiBootstrapToken: string;
  nonce: string;
  opsUrl: string;
  hostToken: string;
  version: string;
}

export function buildSidecarEnv(input: HandshakeInput, base: NodeJS.ProcessEnv = process.env): Record<string, string> {
  const env: Record<string, string> = {};
  for (const [name, value] of Object.entries(base)) {
    if (value === undefined || stripInheritedKey(name)) continue;
    env[name] = value;
  }
  env.CANVAS_PROFILE = "desktop";
  env.PYTHONDONTWRITEBYTECODE = "1";
  env.CANVAS_BACKEND_DATA_DIR = input.dataDir;
  env.CANVAS_DESKTOP_DATA_DIR = input.dataDir;
  if (input.storageRoot) env.CANVAS_DESKTOP_STORAGE_ROOT = input.storageRoot;
  else delete env.CANVAS_DESKTOP_STORAGE_ROOT;
  env.CANVAS_DESKTOP_BACKEND_ADDR = `127.0.0.1:${input.port}`;
  env.CANVAS_DESKTOP_LAUNCH_TOKEN = input.launchToken;
  env.CANVAS_DESKTOP_UI_BOOTSTRAP_TOKEN = input.uiBootstrapToken;
  env.CANVAS_BUILD_VERSION = input.version;
  env.OPENDESIGN_AGENT_DATA_DIR = input.dataDir;
  env.OPENDESIGN_AGENT_PORT = String(input.port);
  env.OPENDESIGN_AGENT_LISTEN_FD = String(input.listenFd);
  env.OPENDESIGN_AGENT_INSTANCE_NONCE = input.nonce;
  env.OPENDESIGN_AGENT_LIFETIME_STDIN = "1";
  env.OPENDESIGN_AGENT_HOST_TOKEN = input.hostToken;
  env.OPENDESIGN_AGENT_DESKTOP_TOKEN = input.launchToken;
  env.OPENDESIGN_OPS_URL = input.opsUrl;
  env.OPENDESIGN_AGENT_HOST_URL = "";
  env.OPENDESIGN_OWNER_TOKEN = "";
  return env;
}

/** 父进程判定子进程就绪：health.ok 且 instance == proof（缺一不可暴露 Endpoint）。 */
export function isReadyProof(health: { ok?: boolean; instance?: string }, nonce: string): boolean {
  return Boolean(health?.ok) && health?.instance === instanceProof(nonce);
}
