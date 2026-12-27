/**
 * 壳↔前端冻结合同镜像。真源是 web/src/services/desktop-runtime.ts:27-102（前端零改动，
 * 这里只复刻形状，不得"改进"）。绑定路径 window.opendesign.main.DesktopApp 与 35 个方法名必须逐字一致，
 * 字节参数一律 base64 字符串，上限 32MB。
 */
export const BINDING_PATH = ["opendesign", "main", "DesktopApp"] as const;

export const MAX_OWNED_ARTIFACT_BYTES = 32 << 20;

export interface DesktopRuntimeConfig {
  baseURL: string;
  launchToken: string;
  uiBootstrapToken?: string;
  /** 当前 sidecar 实例的传输 nonce；仅经受信任的主进程桥/资产入口交给壳页面。 */
  instanceNonce?: string;
}

export type DesktopStartupPhase = "lock" | "storage" | "database" | "migrate" | "listen" | "ready";

/** boot_state.go:17-28：state 无 omitempty，其余 9 个字段 omitempty。 */
export interface DesktopStartupState {
  state: "idle" | "starting" | "ready" | "failed";
  phase?: DesktopStartupPhase;
  detail?: string;
  dataDir?: string;
  reason?: string;
  error?: string;
  diagnosticPath?: string;
  baseURL?: string;
  launchToken?: string;
  uiBootstrapToken?: string;
  instanceNonce?: string;
}

export interface DesktopStorageUsage {
  dataDir: string;
  usedBytes: number;
  freeBytes: number;
  previousDir?: string;
  previousBytes?: number;
}

export interface DesktopMigrationProgress {
  phase: "preparing" | "transferring" | "processing" | "done";
  detail: string;
  loadedBytes: number;
  totalBytes: number;
  completedFiles: number;
  totalFiles: number;
}

export interface DepthComponentState {
  status: "not_installed" | "downloading" | "installing" | "ready" | "paused" | "error" | "unsupported";
  variant: string;
  dataDir: string;
  downloadBytes: number;
  requiredBytes: number;
  freeBytes: number;
  downloadedBytes: number;
  error?: string;
}

export interface ReferenceStorageConfig {
  enabled: boolean;
  endpoint: string;
  bucket: string;
  region: string;
  accessKeyId: string;
  publicBaseURL: string;
  hasSecret: boolean;
}

export interface ReferenceUploadStatus {
  label: string;
  phase: "preparing" | "transferring" | "processing";
  loadedBytes: number;
  totalBytes: number;
  bytesPerSecond: number;
  startedAt: number;
  updatedAt: number;
}

export const DESKTOP_UPDATE_STATUSES = [
  "disabled", "idle", "checking", "available", "downloading", "ready", "installing", "error",
] as const;

export interface DesktopUpdateState {
  phase?: "downloading" | "verifying" | "extracting" | "preparing" | "restarting";
  completedFiles?: number;
  totalFiles?: number;
  installPrepared?: boolean;
  status: (typeof DESKTOP_UPDATE_STATUSES)[number];
  currentVersion: string;
  latestVersion: string;
  releaseNotes: string;
  downloadedBytes: number;
  totalBytes: number;
  bytesPerSecond: number;
  reconnecting: boolean;
  error: string;
}

export interface ArchiveEntry {
  name: string;
  resourceId?: string;
  data?: string;
}

/** 34 个桥方法，全部可选（前端逐个判存在性后降级）。 */
export interface DesktopAppBinding {
  ConsumeSkillLink?: () => Promise<string>;
  OpenSkillMarketURL?: (url: string) => Promise<void>;
  OpenModelScopeURL?: (url: string) => Promise<void>;
  DepthComponentStatus?: (refresh: boolean) => Promise<DepthComponentState>;
  DownloadDepthComponents?: () => Promise<DepthComponentState>;
  PauseDepthComponentDownload?: () => Promise<DepthComponentState>;
  ReferenceStorageSettings?: () => Promise<ReferenceStorageConfig>;
  SaveReferenceStorage?: (config: ReferenceStorageConfig & { secretAccessKey: string }) => Promise<ReferenceStorageConfig>;
  UploadReferenceMedia?: (ids: string[]) => Promise<Record<string, string>>;
  ReferenceUploadStatus?: () => Promise<ReferenceUploadStatus>;
  TestReferenceStorage?: () => Promise<void>;
  StorageSettings?: () => Promise<DesktopStorageUsage>;
  ChooseStorageDirectory?: () => Promise<string>;
  MigrateStorage?: (target: string) => Promise<DesktopStorageUsage>;
  StorageMigrationStatus?: () => Promise<DesktopMigrationProgress>;
  CleanupPreviousStorage?: () => Promise<DesktopStorageUsage>;
  StartupState?: () => Promise<DesktopStartupState>;
  RetryStartup?: () => Promise<DesktopStartupState>;
  RuntimeConfig?: () => Promise<DesktopRuntimeConfig>;
  ExportStartupDiagnostics?: (clientPayload: string) => Promise<string>;
  SaveDiagnosticBundle?: (fileName: string, data: string) => Promise<string>;
  RevealDiagnosticBundle?: () => Promise<void>;
  RevealAgentMemory?: (path: string) => Promise<void>;
  ChooseAssistantWorkspaceDirectory?: () => Promise<string>;
  SaveEagleMedia?: (fileName: string, baseURL: string, itemID: string) => Promise<boolean>;
  SaveOwnedMedia?: (fileName: string, resourceID: string) => Promise<boolean>;
  SaveOwnedArtifact?: (fileName: string, data: string) => Promise<boolean>;
  SaveOwnedArchive?: (fileName: string, entries: ArchiveEntry[]) => Promise<boolean>;
  UpdateStatus?: () => Promise<DesktopUpdateState>;
  OpenUpdateLogDirectory?: () => Promise<void>;
  CheckForUpdate?: () => Promise<DesktopUpdateState>;
  DownloadUpdate?: () => Promise<DesktopUpdateState>;
  CancelUpdate?: () => Promise<{ cancelled: boolean }>;
  InstallUpdate?: () => Promise<void>;
  ConfirmUpdateStartup?: () => Promise<void>;
  OpenOpenDesignX?: () => Promise<void>;
  OpenOpenDesignWebsite?: () => Promise<void>;
  OpenOpenDesignGitHub?: () => Promise<void>;
}

/** 前端 isDesktopRuntimeConfig 的硬正则：sidecar 必须绑回环 TCP，不能 unix socket。 */
export const RUNTIME_CONFIG_BASE_URL = /^http:\/\/127\.0\.0\.1:\d+\/api$/u;

export const TIMING = {
  pollIntervalMs: 150,
  maxWaitMs: 90_000,
  loopbackProbeTimeoutMs: 1_500,
  loopbackRetryDelaysMs: [120, 250],
  upgradeProbeIntervalMs: 15_000,
  updatePollMs: 400,
  updateCheckMs: 3_600_000,
  skillLinkPollMs: 1_000,
  sidecarReadyTimeoutMs: 20_000,
  // 首次品牌迁移在 bind 之前，可远超 20s：就绪判定按「静默时长」计，另设硬上限兜底。
  sidecarReadyCapMs: 43_200_000,
  sidecarStopGraceMs: 5_000,
  sidecarKillGraceMs: 3_000,
} as const;
