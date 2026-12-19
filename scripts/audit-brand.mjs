#!/usr/bin/env node
import fs from "node:fs";
import path from "node:path";
import { pathToFileURL } from "node:url";
import { execFileSync } from "node:child_process";

const root = path.resolve(import.meta.dirname, "..");
const forbiddenBrand = /\b[bB][eE][eE][fF](?:\s*(?:[tT][vV]|[aA][pP][iI]|[nN][oO][oO][dD][eE]))?\b/i;
const forbiddenFilename = /\b[bB][eE][eE][fF](?:\s*(?:[tT][vV]|[aA][pP][iI]|[nN][oO][oO][dD][eE]))?(?:\b|[-_.])/i;
const placeholderHost = /\b(?:owner-provided|placeholder|example\.(?:com|org|net))\b/i;
const retiredAppearanceAsset = /(?:^|["'(])\/logo\.svg(?:["')?#]|$)/;
const retiredDefaultAssetFile = /(^|\/)logo\.svg$/i;
const retiredHostedMedia = /boss-shjd\.biliapi\.net|i0\.hdslb\.com/i;
const binaryExtensions = new Set([".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".icns", ".woff", ".woff2", ".ttf", ".otf", ".mp3", ".mp4", ".wav", ".zip", ".gz", ".tgz", ".dmg", ".exe", ".dll", ".so", ".dylib", ".node", ".pyc"]);
export function auditPaths(root, files) {
  const failures = [];
  for (const file of files) {
    const absolute = path.join(root, file);
    let stat;
    try {
      stat = fs.lstatSync(absolute);
    } catch {
      continue;
    }
    if (forbiddenFilename.test(file)) add(failures, file, 0, "forbidden legacy brand in path");
    if (retiredDefaultAssetFile.test(file)) add(failures, file, 0, "retired default logo asset file");
    if (!stat.isFile() || stat.isSymbolicLink() || binaryExtensions.has(path.extname(file).toLowerCase())) continue;
    let source;
    try {
      source = fs.readFileSync(absolute, "utf8");
    } catch {
      continue;
    }
    if (source.includes("\0")) continue;
    const lines = source.split(/\r?\n/);
    lines.forEach((line, index) => {
      if (forbiddenBrand.test(line)) add(failures, file, index + 1, "forbidden legacy brand text");
      if (retiredAppearanceAsset.test(line)) add(failures, file, index + 1, "retired default logo asset reference");
      if (retiredHostedMedia.test(line)) add(failures, file, index + 1, "retired hosted media address");
      if (file.startsWith(".github/workflows/") && placeholderHost.test(line)) add(failures, file, index + 1, "placeholder external identity in workflow");
    });
    if (file.endsWith(".svg")) {
      for (const match of source.matchAll(/(?:href|xlink:href)=["']([^"']+)["']/gi)) {
        if (forbiddenFilename.test(match[1])) add(failures, file, 0, `forbidden legacy brand asset reference: ${match[1]}`);
      }
    }
  }
  for (const file of [".github/workflows/release-desktop.yml", ".github/workflows/desktop-installers.yml"]) {
    if (!files.includes(file)) {
      add(failures, file, 0, "missing Electron release workflow");
      continue;
    }
    const source = fs.readFileSync(path.join(root, file), "utf8");
    if (!source.includes("electron-builder")) add(failures, file, 0, "formal workflow must use electron-builder");
    if (!source.includes("bun run build")) add(failures, file, 0, "formal workflow must prepare Web/Python/Electron resources");
    if (/\bwails\b/i.test(source)) add(failures, file, 0, "formal workflow must not use Wails payloads");
    if (/contents\/MacOS\/OpenDesign|OpenDesign\.exe|OpenDesign-linux/i.test(source)) add(failures, file, 0, "formal workflow uses retired executable layout");
  }
  return failures;
}

function add(failures, file, line, message) {
  failures.push(`${file}${line ? `:${line}` : ""}: ${message}`);
}

function main() {
  const files = execFileSync("git", ["ls-files", "-z", "--cached", "--others", "--exclude-standard"], { cwd: root, encoding: "utf8" })
    .split("\0")
    .filter(Boolean)
    .filter((file) => !file.startsWith(".git/"));
  const failures = auditPaths(root, files);
  if (failures.length) {
    console.error(`brand audit failed (${failures.length} findings):\n${failures.join("\n")}`);
    process.exit(1);
  }
  console.log(`brand audit passed (${files.length} first-party paths)`);
}

if (process.argv[1] && import.meta.url === pathToFileURL(path.resolve(process.argv[1])).href) main();
