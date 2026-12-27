import { test, expect } from "bun:test";
import { allowed } from "../chatgpt-web";
test("本地身份操作拒绝跨源、转发、远程和 GET", () => {
    const headers = { host: "localhost:3000", origin: "http://localhost:3000", "x-od-login": "1" };
    expect(allowed("POST","127.0.0.1",3000,headers)).toBe(true);
    expect(allowed("GET","127.0.0.1",3000,headers)).toBe(false);
    expect(allowed("POST","192.168.1.9",3000,headers)).toBe(false);
    for (const patch of [{origin:"http://localhost:3001"}, {host:"other:3000"}, {"x-forwarded-for":"1"}, {"x-od-login":""}]) {
        expect(allowed("POST","::1",3000,{...headers,...patch})).toBe(false);
    }
});
