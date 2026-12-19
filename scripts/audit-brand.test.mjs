import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { auditPaths } from "./audit-brand.mjs";

const legacy = ["B" + "eef" + "TV", "B" + "eef" + "API"].join("|");

function fixture(files) {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "opendesign-brand-audit-"));
  for (const [name, content] of Object.entries(files)) {
    const target = path.join(root, name);
    fs.mkdirSync(path.dirname(target), { recursive: true });
    fs.writeFileSync(target, content);
  }
  return root;
}

const workflows = {
  ".github/workflows/release-desktop.yml": "run: bun run build && bunx electron-builder --arm64\n",
  ".github/workflows/desktop-installers.yml": "run: bun run build && bunx electron-builder --x64\n",
};

test("accepts openDesign content and unrelated hexadecimal substrings", () => {
  const root = fixture({
    ...workflows,
    "README.md": "openDesign / opendesign; deadbeef; cbbeef3e1\n",
    "web/public/opendesign-mark-v1.svg": '<svg><image href="/opendesign-mark-v1.png"/></svg>',
  });
  assert.deepEqual(auditPaths(root, Object.keys(workflows).concat(["README.md", "web/public/opendesign-mark-v1.svg"])), []);
});

test("rejects legacy text, filenames, and SVG references", () => {
  const root = fixture({
    ...workflows,
    "README.md": `https://${legacy.split("|")[0].toLowerCase()}.app\n`,
    [`assets/${legacy.split("|")[1]}.svg`]: "<svg/>",
    "web/public/mark.svg": `<svg><image href="/${legacy.split("|")[0]}-logo.png"/></svg>`,
  });
  const failures = auditPaths(root, Object.keys({
    ...workflows,
    "README.md": "",
    [`assets/${legacy.split("|")[1]}.svg`]: "",
    "web/public/mark.svg": "",
  }));
  assert.equal(failures.length, 4);
  assert.match(failures.join("\n"), /forbidden legacy brand/);
});

test("rejects retired default logo assets and hosted media", () => {
  const root = fixture({
    ...workflows,
    "backend-py/src/opendesign_backend/domains/appearance.py": `DefaultLogoURL = "${"/logo" + ".svg"}"\nDefaultVideoURL = "https://${["boss-shjd", "biliapi", "net"].join(".")}/video.mp4"\n`,
  });
  const failures = auditPaths(root, Object.keys({
    ...workflows,
    "backend-py/src/opendesign_backend/domains/appearance.py": "",
  }));
  assert.equal(failures.length, 2);
  assert.match(failures.join("\n"), /retired default logo asset reference/);
  assert.match(failures.join("\n"), /retired hosted media address/);
});

test("rejects a retired default logo file even when unreferenced", () => {
  const retired = "web/public/" + ["log", "o"].join("") + ".svg";
  const root = fixture({ ...workflows, [retired]: "<svg/>" });
  const failures = auditPaths(root, Object.keys({ ...workflows, [retired]: "" }));
  assert.equal(failures.length, 1);
  assert.match(failures.join("\n"), /retired default logo asset file/);
});

test("rejects placeholders and non-Electron formal release contracts", () => {
  const root = fixture({
    ".github/workflows/release-desktop.yml": "run: wails build\nurl: https://OWNER-PROVIDED.invalid/releases\n",
    ".github/workflows/desktop-installers.yml": "run: electron-builder\n",
  });
  const failures = auditPaths(root, [".github/workflows/release-desktop.yml", ".github/workflows/desktop-installers.yml"]);
  assert.ok(failures.some((line) => line.includes("placeholder external identity")));
  assert.ok(failures.some((line) => line.includes("must prepare Web/Python/Electron resources")));
  assert.ok(failures.some((line) => line.includes("must not use Wails")));
});
