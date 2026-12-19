/**
 * 启动状态机（等价 cmd/desktop/boot_state.go）。DesktopStartupState 10 字段与
 * 8 类失败 reason 的中文文案逐字冻结——前端 workspace-startup-error.tsx 直接展示。
 */
import type { DesktopStartupPhase, DesktopStartupState } from "./contracts.js";

export const PHASE_DETAIL: Record<DesktopStartupPhase, string> = {
  lock: "正在检查工作区目录与实例锁",
  storage: "正在准备存储目录",
  database: "正在打开本地工作区数据库",
  migrate: "正在升级本地工作区结构",
  listen: "正在启动本地服务",
  ready: "本地工作区已就绪",
};

export function classifyBootFailure(phase: string, error: string): { reason: string; message: string } {
  const lower = (error || "").toLowerCase();
  if (lower.includes("另一实例使用")) {
    return { reason: "workspace_locked", message: "当前数据目录正被另一个 openDesign 窗口占用，请先关闭其他窗口或结束残留进程后重试。" };
  }
  if (lower.includes("permission denied") || lower.includes("access is denied") || lower.includes("拒绝访问")) {
    return { reason: "data_dir_permission_denied", message: "当前数据目录没有读写权限，请检查目录权限或系统受控文件夹访问设置。" };
  }
  if (lower.includes("no space left") || lower.includes("not enough space") || lower.includes("磁盘空间不足")) {
    return { reason: "disk_full", message: "当前数据目录所在磁盘空间不足，请清理磁盘空间后重试。" };
  }
  switch (phase) {
    case "listen":
      return { reason: "loopback_listen_failed", message: "无法在本机启动本地服务监听（127.0.0.1），请检查防火墙或安全软件拦截设置。" };
    case "migrate":
      return { reason: "database_migrate_failed", message: "本地工作区数据库升级失败，原有数据已保留；请导出诊断包以便定位问题。" };
    case "database":
      return { reason: "database_open_failed", message: "无法打开本地工作区数据库，请确认数据目录所在磁盘已连接且可正常读写。" };
    case "lock":
    case "storage":
      return { reason: "data_dir_inaccessible", message: "无法访问本地数据目录，请检查存储盘符连接状态及目录读写权限。" };
    default:
      return { reason: "service_init_failed", message: "本地工作区服务初始化失败，请导出诊断包或打开数据目录查看日志。" };
  }
}

export class BootState {
  private current: DesktopStartupState = { state: "idle" };

  snapshot(): DesktopStartupState {
    return { ...this.current };
  }

  begin(dataDir: string): DesktopStartupState {
    this.current = { state: "starting", phase: "lock", detail: PHASE_DETAIL.lock, dataDir };
    return this.snapshot();
  }

  advance(phase: DesktopStartupPhase): DesktopStartupState {
    this.current = { ...this.current, state: "starting", phase, detail: PHASE_DETAIL[phase] };
    return this.snapshot();
  }

  ready(baseURL: string, launchToken: string, uiBootstrapToken: string, instanceNonce = ""): DesktopStartupState {
    this.current = {
      state: "ready", phase: "ready", detail: PHASE_DETAIL.ready, dataDir: this.current.dataDir,
      baseURL, launchToken, ...(uiBootstrapToken ? { uiBootstrapToken } : {}),
      ...(instanceNonce ? { instanceNonce } : {}),
    };
    return this.snapshot();
  }

  fail(phase: DesktopStartupPhase, error: string, diagnosticPath?: string): DesktopStartupState {
    const { reason, message } = classifyBootFailure(phase, error);
    this.current = {
      state: "failed", phase, dataDir: this.current.dataDir, reason, error: message,
      ...(diagnosticPath ? { diagnosticPath } : {}),
    };
    return this.snapshot();
  }

  reset(): DesktopStartupState {
    this.current = { state: "idle" };
    return this.snapshot();
  }
}

/** 未就绪时资产入口返回的 503 信封（app.go:372-399，逐字冻结）。 */
export function notReadyEnvelope(state: DesktopStartupState): { status: number; body: unknown } {
  if (state.state === "starting") {
    return {
      status: 503,
      body: { code: 503, data: null, msg: "本地工作区正在启动", reason: "workspace_starting",
              details: { phase: state.phase ?? "", detail: state.detail ?? "" } },
    };
  }
  return {
    status: 503,
    body: { code: 503, data: null, msg: state.error || "本地工作区启动失败",
            reason: state.reason || "workspace_start_failed", details: { phase: state.phase ?? "" } },
  };
}

export const UNTRUSTED_ORIGIN_BODY = {
  code: 403, data: null, msg: "不受信任的页面来源无法访问本地接口", reason: "untrusted_origin",
};
