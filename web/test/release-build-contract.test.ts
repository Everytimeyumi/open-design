import { describe, expect, test } from "bun:test";
import { existsSync, readFileSync } from "node:fs";
import { resolve } from "node:path";
import { runIsolatedPool } from "../scripts/run-test-suite.mjs";

const root = resolve(import.meta.dir, "../..");

describe("desktop release build contract", () => {
    test("runs the Python backend suites in CI", () => {
        const workflow = readFileSync(resolve(root, ".github/workflows/quality.yml"), "utf8");
        const install = workflow.indexOf("uv sync --frozen");
        const pytest = workflow.indexOf("uv run pytest tests/ -q");

        expect(install).toBeGreaterThan(-1);
        expect(pytest).toBeGreaterThan(install);
        expect(workflow).toContain("cache-dependency-glob: backend-py/uv.lock");
        expect(workflow).toContain("uv run lint-imports");
        expect(workflow).not.toMatch(/go test|setup-go|agent-host/);
    });

    test("keeps public container builds independent from removed payment artifacts", () => {
        const dockerfile = readFileSync(resolve(root, "backend-py/Dockerfile"), "utf8");
        const packageJson = JSON.parse(readFileSync(resolve(root, "web/package.json"), "utf8")) as {
            scripts?: Record<string, string>;
        };

        expect(dockerfile).toContain("uv sync --frozen");
        expect(dockerfile).toContain("/api/health/ready");
        expect(dockerfile).not.toContain("payment-package");
        expect(dockerfile).not.toContain("verify-payment-packages.sh");
        expect(dockerfile).not.toContain("migrate-schema");
        expect(dockerfile).not.toContain("migrate-sqlite-postgres");
        expect(packageJson.scripts?.test).toContain("scripts/run-test-suite.mjs");
        const testRunner = readFileSync(resolve(root, "web/scripts/run-test-suite.mjs"), "utf8");
        expect(testRunner).toContain('source.includes("globalThis")');
        expect(testRunner).toContain("for (const file of isolated) run([file])");
    });

    test("runs isolated files one per invocation with bounded concurrency and stops scheduling after failure", async () => {
        const seen: string[] = [];
        let active = 0;
        let maxActive = 0;
        const okCode = await runIsolatedPool(["a.test.ts", "b.test.ts", "c.test.ts", "d.test.ts"], 2, async (file) => {
            active++;
            maxActive = Math.max(maxActive, active);
            seen.push(file);
            await new Promise((r) => setTimeout(r, 5));
            active--;
            return 0;
        });
        expect(okCode).toBe(0);
        expect(seen.sort()).toEqual(["a.test.ts", "b.test.ts", "c.test.ts", "d.test.ts"]);
        expect(maxActive).toBeLessThanOrEqual(2);

        const afterFail: string[] = [];
        const failCode = await runIsolatedPool(["1.test.ts", "2.test.ts", "3.test.ts"], 1, async (file) => {
            afterFail.push(file);
            return file === "1.test.ts" ? 7 : 0;
        });
        expect(failCode).toBe(7);
        expect(afterFail).toEqual(["1.test.ts"]);
    });

    test("keeps published deployment aligned with binaries present in public source", () => {
        const workflow = readFileSync(resolve(root, ".github/workflows/publish-images.yml"), "utf8");
        expect(workflow).not.toContain("cmd/host-updater");
        expect(workflow).not.toContain("opendesign-host-updater");
        expect(workflow).not.toContain("docker-compose.deploy.yml");

        for (const name of ["docker-compose.server.yml", "docker-compose.deploy.yml"]) {
            expect(existsSync(resolve(root, name))).toBe(false);
        }

        for (const name of ["docker-compose.yml", "docker-compose.local.yml", "docker-compose.dev.yml"]) {
            const compose = readFileSync(resolve(root, name), "utf8");
            expect(compose).toContain("CANVAS_BACKEND_DATA_DIR");
            expect(compose).not.toMatch(/postgres|REDIS_URL/i);
        }
    });

    test("keeps the Electron package version and resource layout aligned with VERSION", () => {
        const version = readFileSync(resolve(root, "VERSION"), "utf8").trim();
        const pkg = JSON.parse(readFileSync(resolve(root, "desktop/package.json"), "utf8")) as {
            version?: string;
            build?: {
                productName?: string;
                artifactName?: string;
                extraResources?: { from: string; to: string }[];
                mac?: { icon?: string };
                win?: { icon?: string };
                linux?: { icon?: string };
            };
        };
        const build = pkg.build ?? {};

        expect(version).toMatch(/^v\d+\.\d+\.\d+/);
        expect(pkg.version).toBe(version.slice(1));
        expect(build.productName).toBe("openDesign");
        expect(build.artifactName).toBe("openDesign-${version}-${arch}.${ext}");
        expect(build.extraResources).toEqual([
            { from: "../build/python-runtime", to: "python-runtime" },
            { from: "../web/dist", to: "web" },
        ]);
        expect(build.mac?.icon).toBe("build-resources/icon-v1.icns");
        expect(build.win?.icon).toBe("build-resources/icon-v1.ico");
        expect(build.linux?.icon).toBe("build-resources/icon-v1.png");

        for (const workflow of [".github/workflows/release-desktop.yml", ".github/workflows/desktop-installers.yml"]) {
            const text = readFileSync(resolve(root, workflow), "utf8");
            expect(text).toContain("bun run build && bunx electron-builder");
            expect(text).not.toMatch(/wails|WebView2|OpenDesign\.app/);
        }
    });

    test("keeps every source file required by the local release gate", () => {
        const gate = readFileSync(resolve(root, "scripts/verify-opendesign-local-release.sh"), "utf8");
        const exporter = readFileSync(resolve(root, "scripts/public-release-export.sh"), "utf8");

        expect(gate).toContain("web/scripts/opendesign-local-network-audit.mjs");
        expect(existsSync(resolve(root, "web/scripts/opendesign-local-network-audit.mjs"))).toBe(true);
        expect(exporter).toContain("--include='web/scripts/opendesign-local-network-audit.mjs'");
    });
});
