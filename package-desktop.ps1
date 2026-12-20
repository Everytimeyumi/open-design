#Requires -Version 5.1
# 一键打包桌面端（Windows PowerShell）：Web 构建 + Python sidecar + Electron 编译 + NSIS 安装包。
# 用法: .\package-desktop.ps1 [--installer | --dir]
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
if (-not (Get-Command bun -ErrorAction SilentlyContinue)) {
    Write-Error "未找到 bun，请先安装 Bun：https://bun.sh"
    exit 1
}
& bun (Join-Path $PSScriptRoot "scripts\package-desktop.mjs") @args
exit $LASTEXITCODE