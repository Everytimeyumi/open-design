import { app, Menu, MenuItem, shell } from "electron";
import { signIn } from "./chatgpt-profile";
import { accountSession } from "./chatgpt-session";

/** 只允许用户在原生菜单发起登录，不向渲染进程暴露授权链接或凭据。 */
export function installChatGPTMenu() {
  const menu = Menu.getApplicationMenu() ?? new Menu();
  if (menu.getMenuItemById("od-chatgpt")) return;
  const account = accountSession(
    signal => signIn("default", signal, url => shell.openExternal(url)),
    () => {
      const state = account.status();
      status.label = state;
      cancel.visible = state === "等待浏览器授权";
      logout.visible = state === "身份已验证";
      login.visible = !cancel.visible && !logout.visible;
      Menu.setApplicationMenu(menu);
    },
  );
  const status = new MenuItem({ label: account.status(), enabled: false });
  const login = new MenuItem({ label: "Continue with ChatGPT", click: () => void account.start() });
  const cancel = new MenuItem({ label: "取消登录", visible: false, click: () => account.reset() });
  const logout = new MenuItem({ label: "退出本次登录", visible: false, click: () => account.reset() });
  const submenu = new Menu();
  for (const item of [status, login, cancel, logout]) submenu.append(item);
  submenu.append(new MenuItem({ label: "仅验证身份 · 会员推理和生图未启用", enabled: false }));
  menu.append(new MenuItem({ id: "od-chatgpt", label: "ChatGPT", submenu }));
  Menu.setApplicationMenu(menu);
  app.once("will-quit", () => account.reset());
}
