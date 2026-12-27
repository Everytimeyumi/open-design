/**
 * preload：把 35 个桥方法以**同名同形**暴露到 window.opendesign.main.DesktopApp。
 *
 * 前端统一走 getDesktopAppBinding() 访问器，绑定路径改名只需同步类型声明。
 * 字节参数一律 base64 字符串。
 * 错误必须以 reject 传递——前端多处 try/catch 依赖它。
 */
import { contextBridge, ipcRenderer } from "electron";

import type { DesktopAppBinding } from "../src/contracts.js";

function invoke<T>(method: string, ...args: unknown[]): Promise<T> {
  return ipcRenderer.invoke("desktop-bridge", method, ...args) as Promise<T>;
}

const binding: DesktopAppBinding = {
  ConsumeSkillLink: () => invoke<string>("ConsumeSkillLink"),
  OpenSkillMarketURL: (url) => invoke<void>("OpenSkillMarketURL", url),
  OpenModelScopeURL: (url) => invoke<void>("OpenModelScopeURL", url),
  DepthComponentStatus: (refresh) => invoke("DepthComponentStatus", refresh),
  DownloadDepthComponents: () => invoke("DownloadDepthComponents"),
  PauseDepthComponentDownload: () => invoke("PauseDepthComponentDownload"),
  ReferenceStorageSettings: () => invoke("ReferenceStorageSettings"),
  SaveReferenceStorage: (config) => invoke("SaveReferenceStorage", config),
  UploadReferenceMedia: (ids) => invoke("UploadReferenceMedia", ids),
  ReferenceUploadStatus: () => invoke("ReferenceUploadStatus"),
  TestReferenceStorage: () => invoke("TestReferenceStorage"),
  StorageSettings: () => invoke("StorageSettings"),
  ChooseStorageDirectory: () => invoke<string>("ChooseStorageDirectory"),
  MigrateStorage: (target) => invoke("MigrateStorage", target),
  StorageMigrationStatus: () => invoke("StorageMigrationStatus"),
  CleanupPreviousStorage: () => invoke("CleanupPreviousStorage"),
  StartupState: () => invoke("StartupState"),
  RetryStartup: () => invoke("RetryStartup"),
  RuntimeConfig: () => invoke("RuntimeConfig"),
  ExportStartupDiagnostics: (clientPayload) => invoke<string>("ExportStartupDiagnostics", clientPayload),
  SaveDiagnosticBundle: (fileName, data) => invoke<string>("SaveDiagnosticBundle", fileName, data),
  RevealDiagnosticBundle: () => invoke("RevealDiagnosticBundle"),
  RevealAgentMemory: (path) => invoke<void>("RevealAgentMemory", path),
  ChooseAssistantWorkspaceDirectory: () => invoke<string>("ChooseAssistantWorkspaceDirectory"),
  SaveEagleMedia: (fileName, baseURL, itemID) => invoke<boolean>("SaveEagleMedia", fileName, baseURL, itemID),
  SaveOwnedMedia: (fileName, resourceID) => invoke<boolean>("SaveOwnedMedia", fileName, resourceID),
  SaveOwnedArtifact: (fileName, data) => invoke<boolean>("SaveOwnedArtifact", fileName, data),
  SaveOwnedArchive: (fileName, entries) => invoke<boolean>("SaveOwnedArchive", fileName, entries),
  UpdateStatus: () => invoke("UpdateStatus"),
  OpenUpdateLogDirectory: () => invoke("OpenUpdateLogDirectory"),
  CheckForUpdate: () => invoke("CheckForUpdate"),
  DownloadUpdate: () => invoke("DownloadUpdate"),
  CancelUpdate: () => invoke("CancelUpdate"),
  InstallUpdate: () => invoke("InstallUpdate"),
  ConfirmUpdateStartup: () => invoke("ConfirmUpdateStartup"),
  OpenOpenDesignX: () => invoke("OpenOpenDesignX"),
  OpenOpenDesignWebsite: () => invoke("OpenOpenDesignWebsite"),
  OpenOpenDesignGitHub: () => invoke("OpenOpenDesignGitHub"),
};

contextBridge.exposeInMainWorld("opendesign", { main: { DesktopApp: binding } });
