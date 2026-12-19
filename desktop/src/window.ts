/**
 * 窗口 chrome（合同面 10，等价 cmd/desktop/main.go:107-148）。
 * 色值/尺寸/标题逐字冻结；源无 MinWidth/MinHeight/Frameless/Zoom/DevTools 开关，不得自行添加。
 * Windows 深色标题栏用 titleBarOverlay 同色值；StartHidden + 首帧后按工作区钳制居中再 show。
 */
import type { BrowserWindowConstructorOptions, Rectangle } from "electron";

export const WINDOW_TITLE = "openDesign";
export const WINDOW_WIDTH = 1440;
export const WINDOW_HEIGHT = 960;
export const WINDOW_BACKGROUND = "#0D0F12";

export const WINDOWS_TITLEBAR = {
  color: "#0D0F12",
  symbolColor: "#F4F4F5",
  height: 32,
} as const;

export const WINDOWS_TITLEBAR_INACTIVE_SYMBOL = "#A1A1AA";
export const WINDOWS_BORDER = "#27272A";

export function windowOptions(preloadPath: string, platform: NodeJS.Platform): BrowserWindowConstructorOptions {
  const options: BrowserWindowConstructorOptions = {
    title: WINDOW_TITLE,
    width: WINDOW_WIDTH,
    height: WINDOW_HEIGHT,
    backgroundColor: WINDOW_BACKGROUND,
    show: false,
    webPreferences: {
      preload: preloadPath,
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: false,
      spellcheck: false,
    },
  };
  if (platform === "win32") {
    options.titleBarStyle = "hidden";
    options.titleBarOverlay = WINDOWS_TITLEBAR;
  }
  return options;
}

/** 等价 fitRectToWorkArea：按工作区钳制并居中（Per-Monitor DPI 由 Electron 处理）。 */
export function fitToWorkArea(workArea: Rectangle, width = WINDOW_WIDTH, height = WINDOW_HEIGHT): Rectangle {
  const w = Math.min(width, workArea.width);
  const h = Math.min(height, workArea.height);
  return {
    width: w,
    height: h,
    x: workArea.x + Math.max(0, Math.floor((workArea.width - w) / 2)),
    y: workArea.y + Math.max(0, Math.floor((workArea.height - h) / 2)),
  };
}

/** 壳页面用 opendesign://app/ 加载（自定义 privileged scheme），渲染进程 origin 为 opendesign://app。 */
export const SHELL_URL = "opendesign://app/";

export const PRIVILEGED_SCHEMES = [
  {
    scheme: "opendesign",
    privileges: { standard: true, secure: true, supportFetchAPI: true, corsEnabled: true, stream: true },
  },
] as const;
