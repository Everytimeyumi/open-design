import { spawn } from "node:child_process";
// 固定命令和独立参数，不把授权 URL 交给命令解释器。
export function browse(url: string): Promise<void> {
  const [command,...args] = process.platform === "win32"
    ? ["rundll32.exe","url.dll,FileProtocolHandler"]
    : [process.platform === "darwin" ? "/usr/bin/open" : "xdg-open"];
  return new Promise((resolve,reject) => {
    const child = spawn(command,[...args,url],{stdio:"ignore",shell:false});
    child.once("error",reject);
    child.once("exit",code => code === 0 ? resolve() : reject(new Error("浏览器启动失败")));
  });
}

