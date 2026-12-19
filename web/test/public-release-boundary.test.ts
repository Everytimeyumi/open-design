import { afterEach, describe, expect, test } from "bun:test";
import { spawnSync } from "node:child_process";
import { copyFileSync, existsSync, mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";

const repoRoot = resolve(import.meta.dir, "../..");
const exportScript = join(repoRoot, "scripts/public-release-export.sh");
const auditScript = join(repoRoot, "scripts/public-release-audit.sh");
const docsAuditScript = join(repoRoot, "scripts/audit-public-docs.sh");
const workspaces: string[] = [];

function temporaryDirectory(prefix: string) {
    const directory = mkdtempSync(join(tmpdir(), prefix));
    workspaces.push(directory);
    return directory;
}

function fixtureFile(root: string, relativePath: string, contents = "fixture") {
    const target = join(root, relativePath);
    mkdirSync(dirname(target), { recursive: true });
    writeFileSync(target, contents);
}

function seedRequiredExportBaseline(source: string) {
    fixtureFile(source, "README.md", "# openDesign\n\nSee [docs](docs/index.md).\n");
    fixtureFile(source, "LICENSE", "MIT\n");
    fixtureFile(source, "NOTICE", "Third-party notices\n");
    fixtureFile(source, "VERSION", "v2.1.0\n");
    fixtureFile(source, "backend-py/pyproject.toml", '[project]\nname = "opendesign-backend"\n');
    fixtureFile(source, "web/package.json", '{"name":"opendesign"}\n');
    fixtureFile(source, "docs/index.md", "# Docs\n");
    mkdirSync(join(source, "scripts"), { recursive: true });
    copyFileSync(docsAuditScript, join(source, "scripts/audit-public-docs.sh"));
}

afterEach(() => {
    while (workspaces.length > 0) {
        rmSync(workspaces.pop()!, { recursive: true, force: true });
    }
});

describe("public release boundary", () => {
    test("exports source while excluding private state and generated artifacts", () => {
        const source = temporaryDirectory("opendesign-public-source-");
        const destinationParent = temporaryDirectory("opendesign-public-destination-");
        const destination = join(destinationParent, "snapshot");

        seedRequiredExportBaseline(source);
        fixtureFile(source, "web/src/main.tsx", "export {};\n");
        fixtureFile(source, "web/scripts/opendesign-local-network-audit.mjs", "export {};\n");
        fixtureFile(source, "web/scripts/private-audit.mjs", "export {};\n");
        fixtureFile(source, ".git/config");
        fixtureFile(source, ".worktrees/private/HEAD");
        fixtureFile(source, ".playwright-mcp/profile/Cookies");
        fixtureFile(source, "web/.playwright/profile/Cookies");
        fixtureFile(source, "artifacts/report.json");
        fixtureFile(source, "test-evidence/result.png");
        fixtureFile(source, "data/open_ai_canvas.db");
        fixtureFile(source, "backend-py/.venv/bin/opendesign-backend", "generated");
        fixtureFile(source, "backend-py/.pytest_cache/v/cache/lastfailed", "{}");
        fixtureFile(source, "backend-py/src/opendesign_backend/__pycache__/skills.cpython-312.pyc", "bytecode");
        fixtureFile(source, "backend-py/src/opendesign_backend/domains/skills.py", "export {};\n");
        fixtureFile(source, ".local/project-workbench-debug/open_ai_canvas.db", "sqlite");
        fixtureFile(source, "debug.log");
        fixtureFile(source, "release.dmg");
        fixtureFile(source, "plugin-packages/example.opendesign-plugin");
        fixtureFile(source, "docs/refactor/internal-notes.md", "# Internal\n");
        fixtureFile(source, "reviews/pr1.md", "# Review\n");

        const result = spawnSync("sh", [exportScript, source, destination], { encoding: "utf8" });

        expect(result.status).toBe(0);
        expect(existsSync(join(destination, "web/src/main.tsx"))).toBe(true);
        expect(existsSync(join(destination, "web/scripts/opendesign-local-network-audit.mjs"))).toBe(true);
        expect(existsSync(join(destination, "web/scripts/private-audit.mjs"))).toBe(false);
        expect(existsSync(join(destination, ".git"))).toBe(false);
        expect(existsSync(join(destination, ".worktrees"))).toBe(false);
        expect(existsSync(join(destination, ".playwright-mcp"))).toBe(false);
        expect(existsSync(join(destination, "web/.playwright"))).toBe(false);
        expect(existsSync(join(destination, "artifacts"))).toBe(false);
        expect(existsSync(join(destination, "test-evidence"))).toBe(false);
        expect(existsSync(join(destination, "data"))).toBe(false);
        expect(existsSync(join(destination, "backend-py/pyproject.toml"))).toBe(true);
        expect(existsSync(join(destination, "backend-py/src/opendesign_backend/domains/skills.py"))).toBe(true);
        expect(existsSync(join(destination, "backend-py/.venv"))).toBe(false);
        expect(existsSync(join(destination, "backend-py/.pytest_cache"))).toBe(false);
        expect(existsSync(join(destination, "backend-py/src/opendesign_backend/__pycache__"))).toBe(false);
        expect(existsSync(join(destination, ".local"))).toBe(false);
        expect(existsSync(join(destination, "debug.log"))).toBe(false);
        expect(existsSync(join(destination, "release.dmg"))).toBe(false);
        expect(existsSync(join(destination, "plugin-packages/example.opendesign-plugin"))).toBe(false);
        expect(existsSync(join(destination, "docs/refactor"))).toBe(false);
        expect(existsSync(join(destination, "reviews"))).toBe(false);
    });

    test("audit rejects a forbidden artifact and accepts the clean export", () => {
        const source = temporaryDirectory("opendesign-public-audit-source-");
        const destinationParent = temporaryDirectory("opendesign-public-audit-destination-");
        const destination = join(destinationParent, "snapshot");

        seedRequiredExportBaseline(source);

        expect(spawnSync("sh", [exportScript, source, destination]).status).toBe(0);
        fixtureFile(destination, ".git/config", `[core]\n\trepositoryformatversion = 0\n\tworktree = ${destination}\n`);
        expect(spawnSync("sh", [auditScript, destination]).status).toBe(0);

        fixtureFile(destination, "data/private.db");
        const rejected = spawnSync("sh", [auditScript, destination], { encoding: "utf8" });
        expect(rejected.error).toBeUndefined();
        expect(rejected.signal).toBeNull();
        expect(rejected.status).not.toBe(0);
        expect(`${rejected.stdout}${rejected.stderr}`).toContain("data/private.db");

        const leakedDocsSource = temporaryDirectory("opendesign-public-leaked-docs-source-");
        const leakedDocsDest = join(temporaryDirectory("opendesign-public-leaked-docs-dest-"), "snapshot");
        seedRequiredExportBaseline(leakedDocsSource);
        fixtureFile(leakedDocsSource, "docs/index.md", `# Docs\n\nsess_${"12345678"}\n`);
        const leakedExport = spawnSync("sh", [exportScript, leakedDocsSource, leakedDocsDest], {
            encoding: "utf8",
        });
        expect(leakedExport.status).not.toBe(0);
        expect(`${leakedExport.stdout}${leakedExport.stderr}`).toContain(
            "forbidden internal patterns in public documentation",
        );
    });

    test("export refuses to merge into an existing destination", () => {
        const source = temporaryDirectory("opendesign-public-existing-source-");
        const destination = temporaryDirectory("opendesign-public-existing-destination-");
        fixtureFile(source, "README.md", "# openDesign\n");

        const result = spawnSync("sh", [exportScript, source, destination], { encoding: "utf8" });

        expect(result.error).toBeUndefined();
        expect(result.signal).toBeNull();
        expect(result.status).not.toBe(0);
        expect(`${result.stdout}${result.stderr}`).toContain("destination already exists");
    });
});
