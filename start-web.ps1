#Requires -Version 5.1
# 一键启动 Web 开发环境（Windows PowerShell）：启动 Python 后端 + Vite 前端，并自动配置好本机联调环境变量。
# 等价于: bun scripts/dev-web-start.mjs
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
if (-not (Get-Command bun -ErrorAction SilentlyContinue)) {
    Write-Error "未找到 bun，请先安装 Bun：https://bun.sh"
    exit 1
}
& bun (Join-Path $PSScriptRoot "scripts\dev-web-start.mjs") @args
exit $LASTEXITCODE