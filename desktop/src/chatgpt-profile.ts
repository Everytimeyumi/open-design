import { randomUUID } from "node:crypto";
import { existsSync, mkdirSync, readFileSync, renameSync, writeFileSync } from "node:fs";
import { homedir } from "node:os";
import { join } from "node:path";
import { hostURI, login, type Registration } from "./chatgpt";

function save(file: string, value: object) {
  const temp = file + "." + randomUUID();
  writeFileSync(temp,JSON.stringify(value),{flag:"wx",mode:0o600});
  renameSync(temp,file);
}

/** CLI 与桌面共享注册标识，仅在身份验证成功后写入，不持久化令牌。 */
export async function signIn(profile: string, signal: AbortSignal, open: (url: string) => Promise<void>) {
  if (!/^[a-z0-9_-]{1,32}$/.test(profile)) throw new Error("账号别名无效");
  const dir = join(homedir(),".config","opendesign","chatgpt");
  mkdirSync(dir,{recursive:true,mode:0o700});
  const hostFile = join(dir,"host");
  if (!existsSync(hostFile)) writeFileSync(hostFile,hostURI(randomUUID()),{mode:0o600,flag:"wx"});
  const host = readFileSync(hostFile,"utf8");
  const file = join(dir,"profile-"+profile+".json");
  const previous: Registration | undefined = existsSync(file) ? JSON.parse(readFileSync(file,"utf8")) : undefined;
  if (existsSync(file) &&
      (!previous?.clientId || typeof previous.clientId !== "string" || !previous.subjectHash)) {
    throw new Error("注册记录无效");
  }
  const session = await login(host,previous,signal,open);
  signal.throwIfAborted();
  if (!previous) save(file,session.registration);
  return session;
}
