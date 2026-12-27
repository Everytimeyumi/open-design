/** 桌面端仅展示当前身份状态。退出或取消会使在途回调失效。 */
export function accountSession(
  authorize: (signal: AbortSignal) => Promise<{expiresAt: number}>,
  changed: () => void,
) {
  let attempt: AbortController | undefined;
  let timer: ReturnType<typeof setTimeout> | undefined;
  let state = "未登录";
  function reset(next = "未登录") {
    clearTimeout(timer);
    attempt?.abort();
    attempt = undefined;
    state = next;
    changed();
  }
  function expireAt(end: number) {
    const remaining = end - Date.now();
    if (remaining <= 0) return reset("已过期");
    timer = setTimeout(() => expireAt(end), Math.min(remaining, 2147483647));
  }
  async function start() {
    if (attempt || state === "身份已验证") return;
    const current = new AbortController();
    attempt = current;
    state = "等待浏览器授权";
    timer = setTimeout(() => reset("登录超时"), 180000);
    changed();
    try {
      const {expiresAt} = await authorize(current.signal);
      if (current !== attempt) return;
      clearTimeout(timer);
      attempt = undefined;
      state = "身份已验证";
      expireAt(expiresAt);
      changed();
    } catch {
      if (attempt === current) reset("登录失败");
    }
  }
  return { start, reset, status: () => state };
}
