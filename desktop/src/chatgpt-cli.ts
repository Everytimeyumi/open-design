import { browse } from "./chatgpt-browser";
import { signIn } from "./chatgpt-profile";

async function main() {
  const [command,profile = "default",...extra] = process.argv.slice(2);
  if (command !== "login" || extra.length || !/^[a-z0-9_-]{1,32}$/.test(profile)) {
    console.log("bun run chatgpt login [本地账号别名]\n仅验证身份，未启用会员推理和生图。");
    if (command && command !== "--help") process.exitCode = 2;
    return;
  }
  const cancel = new AbortController();
  const stop = () => cancel.abort();
  process.once("SIGINT",stop);
  const timeout = setTimeout(stop,180000);
  try {
    console.log("Continue with ChatGPT — 请在系统浏览器授权。三分钟内有效，Ctrl+C 取消。");
    const session = await signIn(profile,cancel.signal,browse);
    console.log("身份已验证。未启用会员推理或生图。会话到期或按 Ctrl+C 后退出。");
    clearTimeout(timeout);
    await new Promise<void>(resolve => {
      const expiry = setTimeout(resolve,Math.max(0,session.expiresAt-Date.now()));
      cancel.signal.addEventListener("abort",() => { clearTimeout(expiry); resolve(); },{once:true});
    });
  } finally {
    clearTimeout(timeout);
    process.off("SIGINT",stop);
  }
}

// 网络错误可能携带回调或服务响应，禁止原样打印。
main().catch(() => {
  console.error("登录取消、超时或验证失败。请确认浏览器可用，切换账号请使用新别名。");
  process.exitCode = 1;
});
