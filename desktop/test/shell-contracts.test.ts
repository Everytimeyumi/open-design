/**
 * 壳冻结合同对拍：技能链接白名单 / argv 守卫 / 来源信任 / boot 8 类 reason /
 * keyed 单实例锁 / sidecar 握手与凭据剥离。全部纯逻辑，不需要 GUI 或 sidecar。
 */
import { describe, expect, test } from "bun:test";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

import { BootState, classifyBootFailure, notReadyEnvelope, UNTRUSTED_ORIGIN_BODY } from "../src/boot-state.js";
import { GUARD_MESSAGE, validateDesktopArgs } from "../src/command-guard.js";
import { RUNTIME_CONFIG_BASE_URL, TIMING } from "../src/contracts.js";
import { isAllowedDesktopOrigin, isTrustedDesktopAssetAPIRequest, shouldInjectUIBootstrapToken } from "../src/origin-guard.js";
import { buildSidecarEnv, instanceProof, isReadyProof, randomNonce, stripInheritedKey } from "../src/sidecar-handshake.js";
import { extractProgressLines } from "../src/sidecar.js";
import { acquireInstanceLock, instanceId, LOCK_MESSAGE, lockPath } from "../src/single-instance.js";
import { parseSkillLink, skillLinkRoute, skillLinksFromArgv, isAllowedSkillMarketURL } from "../src/skill-link.js";
import { isAllowedModelScopeURL, MODELSCOPE_PATHS } from "../src/modelscope-link.js";

describe("技能链接", () => {
  test("合法链接解析并投递冻结路由", () => {
    const link = parseSkillLink("opendesign://skills/install?id=director&version=v3");
    expect(link).toEqual({ skillId: "director", releaseId: "v3" });
    expect(skillLinkRoute(link!)).toBe("/skills?skillId=director&releaseId=v3");
  });

  test("白名单逐项拒绝", () => {
    const bad = [
      "", "x".repeat(1025),
      "https://skills/install?id=a&version=b",
      "opendesign://other/install?id=a&version=b",
      "opendesign://skills/other?id=a&version=b",
      "opendesign://user@skills/install?id=a&version=b",
      "opendesign://skills/install?id=a&version=b#frag",
      "opendesign://skills/install?id=a",
      "opendesign://skills/install?id=a&id=b&version=c",
      "opendesign://skills/install?id=&version=b",
      "opendesign://skills/install?id=-bad&version=b",
      "opendesign://skills/install?id=" + "a".repeat(129) + "&version=b",
    ];
    for (const raw of bad) expect(parseSkillLink(raw)).toBeNull();
  });

  test("argv 只挑合法链接", () => {
    const argv = ["--data-dir", "/tmp/ws", "opendesign://skills/install?id=a&version=b", "opendesign://skills/install?id=bad"];
    expect(skillLinksFromArgv(argv)).toEqual([{ skillId: "a", releaseId: "b" }]);
  });

  test("技能市场外链仅允许回环调试源", () => {
    expect(isAllowedSkillMarketURL("https://skills.example/skills")).toBe(false);
    expect(isAllowedSkillMarketURL("http://127.0.0.1:3000/skills")).toBe(true);
    expect(isAllowedSkillMarketURL("http://localhost/skills")).toBe(true);
    // Go 要求 path.Clean(path)==path，故尾斜杠的 /skills/ 同样被拒。
    expect(isAllowedSkillMarketURL("http://localhost/skills/")).toBe(false);
    expect(isAllowedSkillMarketURL("https://evil.example/skills")).toBe(false);
    expect(isAllowedSkillMarketURL("https://skills.example/settings")).toBe(false);
    expect(isAllowedSkillMarketURL("https://skills.example/skills/../settings")).toBe(false);
    expect(isAllowedSkillMarketURL("https://user@skills.example/skills")).toBe(false);
    expect(isAllowedSkillMarketURL("https://skills.example/skills#x")).toBe(false);
    expect(isAllowedSkillMarketURL("file:///skills")).toBe(false);
    expect(isAllowedSkillMarketURL("x".repeat(2049))).toBe(false);
  });
});

describe("魔搭外链白名单", () => {
  test("仅放行两条主域的三个固定页面", () => {
    for (const host of ["www.modelscope.cn", "modelscope.cn"]) {
      expect(isAllowedModelScopeURL(`https://${host}/my/myaccesstoken`)).toBe(true);
      expect(isAllowedModelScopeURL(`https://${host}/my/settings/account`)).toBe(true);
      expect(isAllowedModelScopeURL(`https://${host}/docs/accounts/aliyun-binding-and-authorization`)).toBe(true);
    }
    expect(MODELSCOPE_PATHS.size).toBe(3);
  });

  test("逐项拒绝非法或越界链接", () => {
    const bad = [
      "",
      "x".repeat(2049),
      "http://www.modelscope.cn/my/myaccesstoken",
      "https://evil.example/my/myaccesstoken",
      "https://www.modelscope.cn.evil.com/my/myaccesstoken",
      "https://sub.modelscope.cn/my/myaccesstoken",
      "https://user@www.modelscope.cn/my/myaccesstoken",
      "https://www.modelscope.cn/my/myaccesstoken/",
      "https://www.modelscope.cn/my/../my/myaccesstoken",
      "https://www.modelscope.cn/my/settings",
      "https://www.modelscope.cn/my/myaccesstoken?redirect=1",
      "https://www.modelscope.cn/my/myaccesstoken#frag",
      "https://www.modelscope.cn/my\\myaccesstoken",
      "file:///my/myaccesstoken",
    ];
    for (const raw of bad) expect(isAllowedModelScopeURL(raw)).toBe(false);
  });
});

describe("argv 守卫", () => {
  test("CLI 子命令一律拒绝并指向 opendesign", () => {
    for (const arg of ["mcp", "ops", "canvas", "asset", "task", "client", "help", "--help", "-h", "--version", "--json", "-json"]) {
      const result = validateDesktopArgs([arg]);
      expect(result.ok).toBe(false);
      expect(result.message).toBe(GUARD_MESSAGE);
    }
  });

  test("放行 --data-dir 与 macOS 旗标值对", () => {
    const result = validateDesktopArgs(["--data-dir", "/tmp/ws", "--user-data-dir=/tmp/ws/electron-profile", "-NSDocumentRevisionsDebugMode", "YES", "-AppleLanguages", "(en)"]);
    expect(result.ok).toBe(true);
    expect(result.dataDir).toBe("/tmp/ws");
  });

  test("--data-dir 必须绝对且非根", () => {
    expect(validateDesktopArgs(["--data-dir", "relative"]).ok).toBe(false);
    expect(validateDesktopArgs(["--data-dir", "/"]).ok).toBe(false);
    expect(validateDesktopArgs(["--data-dir"]).ok).toBe(false);
    expect(validateDesktopArgs(["--data-dir=/tmp/ws"]).dataDir).toBe("/tmp/ws");
  });

  test("attach-only 不能单独出现", () => {
    expect(validateDesktopArgs(["--harness-attach-only"]).ok).toBe(false);
    expect(validateDesktopArgs(["--harness-runtime", "--harness-attach-only"]).ok).toBe(true);
  });
});

describe("桌面发布资源合同", () => {
  test("Electron 打包清单包含 Web 资源与 Python sidecar runtime", () => {
    const manifest = JSON.parse(fs.readFileSync(path.join(import.meta.dir, "../package.json"), "utf8"));
    const resources = manifest.build.extraResources as Array<{ from: string; to: string }>;
    expect(resources.some((entry) => entry.to === "python-runtime")).toBe(true);
    expect(resources.some((entry) => entry.to === "web")).toBe(true);
    expect(manifest.scripts.build).toContain("prepare:resources");
    expect(manifest.scripts.dist).toContain("bun run build");
  });
});

describe("来源信任", () => {
  test("opendesign://app 精确命中，无需额外 env", () => {
    expect(isAllowedDesktopOrigin("opendesign://app")).toBe(true);
    expect(isAllowedDesktopOrigin("opendesign://app.localhost")).toBe(false);
    expect(isAllowedDesktopOrigin("http://127.0.0.1:3000")).toBe(true);
    expect(isAllowedDesktopOrigin("opendesign://skills")).toBe(false);
    expect(isAllowedDesktopOrigin("https://evil.example")).toBe(false);
    expect(isAllowedDesktopOrigin("")).toBe(false);
    expect(isAllowedDesktopOrigin("opendesign://app/path")).toBe(false);
    expect(isAllowedDesktopOrigin("opendesign://app?q=1")).toBe(false);
  });

  test("OPENDESIGN_ALLOWED_ORIGINS 逗号分隔全等匹配", () => {
    expect(isAllowedDesktopOrigin("app://desktop.test", "app://desktop.test, https://x.test")).toBe(true);
    expect(isAllowedDesktopOrigin("app://other", "app://desktop.test")).toBe(false);
  });

  test("跨站 Sec-Fetch-Site 拒绝，同源放行", () => {
    expect(isTrustedDesktopAssetAPIRequest({ secFetchSite: "cross-site" })).toBe(false);
    expect(isTrustedDesktopAssetAPIRequest({ secFetchSite: "same-origin" })).toBe(true);
    expect(isTrustedDesktopAssetAPIRequest({ origin: "https://evil.example" })).toBe(false);
    expect(isTrustedDesktopAssetAPIRequest({ origin: "opendesign://app" })).toBe(true);
    expect(isTrustedDesktopAssetAPIRequest({})).toBe(true);
  });

  test("UI bootstrap 只注入可信同源", () => {
    expect(shouldInjectUIBootstrapToken({ origin: "opendesign://app" })).toBe(true);
    expect(shouldInjectUIBootstrapToken({ secFetchSite: "same-origin" })).toBe(true);
    expect(shouldInjectUIBootstrapToken({ secFetchSite: "cross-site", origin: "opendesign://app" })).toBe(true);
    expect(shouldInjectUIBootstrapToken({ secFetchSite: "none" })).toBe(false);
    expect(shouldInjectUIBootstrapToken({})).toBe(false);
  });
});

describe("boot 状态机", () => {
  test("8 类 reason 与逐字文案", () => {
    expect(classifyBootFailure("lock", "此数据目录正在被另一实例使用").reason).toBe("workspace_locked");
    expect(classifyBootFailure("database", "permission denied").reason).toBe("data_dir_permission_denied");
    expect(classifyBootFailure("storage", "拒绝访问").reason).toBe("data_dir_permission_denied");
    expect(classifyBootFailure("migrate", "no space left on device").reason).toBe("disk_full");
    expect(classifyBootFailure("listen", "boom").reason).toBe("loopback_listen_failed");
    expect(classifyBootFailure("migrate", "boom").reason).toBe("database_migrate_failed");
    expect(classifyBootFailure("database", "boom").reason).toBe("database_open_failed");
    expect(classifyBootFailure("lock", "boom").reason).toBe("data_dir_inaccessible");
    expect(classifyBootFailure("storage", "boom").reason).toBe("data_dir_inaccessible");
    expect(classifyBootFailure("services", "boom").reason).toBe("service_init_failed");
    expect(classifyBootFailure("listen", "磁盘空间不足").reason).toBe("disk_full");
  });

  test("错误文本优先于 phase", () => {
    expect(classifyBootFailure("listen", "另一实例使用").reason).toBe("workspace_locked");
  });

  test("阶段推进与 ready 字段", () => {
    const boot = new BootState();
    expect(boot.snapshot()).toEqual({ state: "idle" });
    boot.begin("/tmp/ws");
    expect(boot.advance("database").phase).toBe("database");
    const ready = boot.ready("http://127.0.0.1:18081/api", "launch", "ui", "nonce-1");
    expect(ready.state).toBe("ready");
    expect(ready.baseURL).toBe("http://127.0.0.1:18081/api");
    expect(ready.uiBootstrapToken).toBe("ui");
    expect(ready.instanceNonce).toBe("nonce-1");
    expect(RUNTIME_CONFIG_BASE_URL.test(ready.baseURL!)).toBe(true);
  });

  test("未就绪 503 信封形状冻结", () => {
    const boot = new BootState();
    boot.begin("/tmp/ws");
    const starting = notReadyEnvelope(boot.snapshot());
    expect(starting.status).toBe(503);
    expect(starting.body).toEqual({ code: 503, data: null, msg: "本地工作区正在启动", reason: "workspace_starting",
                                    details: { phase: "lock", detail: "正在检查工作区目录与实例锁" } });
    const failed = notReadyEnvelope(boot.fail("database", "boom"));
    expect((failed.body as { reason: string }).reason).toBe("database_open_failed");
    expect(UNTRUSTED_ORIGIN_BODY.reason).toBe("untrusted_origin");
  });

  test("时序常量冻结", () => {
    expect(TIMING.pollIntervalMs).toBe(150);
    expect(TIMING.maxWaitMs).toBe(90_000);
    expect(TIMING.loopbackRetryDelaysMs).toEqual([120, 250]);
    expect(TIMING.upgradeProbeIntervalMs).toBe(15_000);
    expect(TIMING.updatePollMs).toBe(400);
    expect(TIMING.sidecarReadyTimeoutMs).toBe(20_000);
  });
});

describe("keyed 单实例锁", () => {
  test("同目录互斥、异目录并存、释放后可再取", () => {
    const root = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), "od-lock-")));
    const a = path.join(root, "a");
    const b = path.join(root, "b");
    fs.mkdirSync(a);
    fs.mkdirSync(b);
    const first = acquireInstanceLock(a);
    expect(first.id).toBe(instanceId(fs.realpathSync(a)));
    expect(first.path).toBe(lockPath(a));
    expect(path.dirname(first.path)).toBe(root);
    expect(() => acquireInstanceLock(a)).toThrow(LOCK_MESSAGE);
    const other = acquireInstanceLock(b);
    other.release();
    first.release();
    const again = acquireInstanceLock(a);
    again.release();
    fs.rmSync(root, { recursive: true, force: true });
  });

  test("残留锁（持有进程已死）被回收", () => {
    const root = fs.mkdtempSync(path.join(os.tmpdir(), "od-stale-"));
    const ws = path.join(root, "ws");
    fs.mkdirSync(ws);
    const file = lockPath(ws);
    fs.writeFileSync(file, "999999999");
    const lock = acquireInstanceLock(ws);
    expect(fs.readFileSync(file, "utf8")).toBe(String(process.pid));
    lock.release();
    expect(fs.existsSync(file)).toBe(false);
    fs.rmSync(root, { recursive: true, force: true });
  });
});

describe("sidecar 握手", () => {
  test("nonce 与 proof 形状", () => {
    const nonce = randomNonce();
    expect(nonce).toHaveLength(32);
    expect(instanceProof(nonce)).toHaveLength(16);
    expect(instanceProof(nonce)).not.toBe(nonce);
    expect(instanceProof("")).toBe("");
  });

  test("就绪判定必须 ok 且 proof 相符", () => {
    const nonce = randomNonce();
    expect(isReadyProof({ ok: true, instance: instanceProof(nonce) }, nonce)).toBe(true);
    expect(isReadyProof({ ok: true, instance: "wrong" }, nonce)).toBe(false);
    expect(isReadyProof({ ok: false, instance: instanceProof(nonce) }, nonce)).toBe(false);
    expect(isReadyProof({}, nonce)).toBe(false);
  });

  test("第三方密钥与非可调 OPENDESIGN_AGENT_* 被剥离", () => {
    for (const name of ["OPENAI_API_KEY", "ANTHROPIC_API_KEY", "AWS_SECRET_ACCESS_KEY",
      "MODELSCOPE_API_TOKEN", "OPENDESIGN_AGENT_API_KEY", "OPENDESIGN_AGENT_BASE_URL",
      "OPENDESIGN_OWNER_TOKEN", "OPENDESIGN_AGENT_HOST_URL", "OPENDESIGN_OPS_URL"]) {
      expect(stripInheritedKey(name)).toBe(true);
    }
    for (const name of ["OPENDESIGN_AGENT_MAX_REQUESTS_PER_TURN", "OPENDESIGN_AGENT_MAX_TOOL_STEPS_PER_TURN",
      "OPENDESIGN_AGENT_TOTAL_REQUEST_BUDGET", "OPENDESIGN_AGENT_CONTEXT_WINDOW", "PATH", "HOME"]) {
      expect(stripInheritedKey(name)).toBe(false);
    }
  });

  test("注入的 env 用冻结名且端口不进 argv", () => {
    const nonce = randomNonce();
    const env = buildSidecarEnv({
      dataDir: "/tmp/ws", storageRoot: "", port: 18081, listenFd: 3, launchToken: "launch", uiBootstrapToken: "ui",
      nonce, opsUrl: "http://127.0.0.1:18081/api", hostToken: "host", version: "9.9.9",
    }, { PATH: "/usr/bin", OPENAI_API_KEY: "leak", OPENDESIGN_AGENT_API_KEY: "leak", OPENDESIGN_AGENT_MAX_REQUESTS_PER_TURN: "7" });
    expect(env.OPENAI_API_KEY).toBeUndefined();
    expect(env.OPENDESIGN_AGENT_API_KEY).toBeUndefined();
    expect(env.OPENDESIGN_AGENT_MAX_REQUESTS_PER_TURN).toBe("7");
    expect(env.OPENDESIGN_AGENT_LISTEN_FD).toBe("3");
    expect(env.OPENDESIGN_AGENT_PORT).toBe("18081");
    expect(env.OPENDESIGN_AGENT_INSTANCE_NONCE).toBe(nonce);
    expect(env.OPENDESIGN_AGENT_LIFETIME_STDIN).toBe("1");
    expect(env.CANVAS_DESKTOP_LAUNCH_TOKEN).toBe("launch");
    expect(env.CANVAS_DESKTOP_BACKEND_ADDR).toBe("127.0.0.1:18081");
    expect(env.OPENDESIGN_OWNER_TOKEN).toBe("");
    expect(env.CANVAS_DESKTOP_STORAGE_ROOT).toBeUndefined();
    expect(env.OPENDESIGN_AGENT_HOST_URL).toBe("");
    expect(env.PYTHONDONTWRITEBYTECODE).toBe("1");
    expect(env.PATH).toBe("/usr/bin");
  });
});

describe("迁移进度行解析", () => {
  const input = {
    dataDir: "/tmp/ws", storageRoot: "/tmp/ws", port: 18081, listenFd: 3,
    launchToken: "launch", uiBootstrapToken: "", nonce: "n",
    opsUrl: "http://127.0.0.1:18081/api", hostToken: "", version: "9.9.9",
  };
  test("默认根模式的 storageRoot 会下发给 sidecar", () => {
    expect(buildSidecarEnv(input).CANVAS_DESKTOP_STORAGE_ROOT).toBe("/tmp/ws");
    expect(buildSidecarEnv({ ...input, storageRoot: "" }).CANVAS_DESKTOP_STORAGE_ROOT).toBeUndefined();
  });

  test("只认带 phase 的 JSON 行，跨块的半行留到下次", () => {
    const first = extractProgressLines("", 'INFO: Started server process\n{"phase":"migrating","loadedBytes":10}\n{"pha');
    expect(first.events).toEqual([{ phase: "migrating", loadedBytes: 10 }]);
    const second = extractProgressLines(first.rest, 'se":"done"}\n');
    expect(second.events).toEqual([{ phase: "done" }]);
    expect(second.rest).toBe("");
    expect(extractProgressLines("", "not json at all").events).toEqual([]);
  });
});
