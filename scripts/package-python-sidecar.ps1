#Requires -Version 5.1
<#
.SYNOPSIS
  Python sidecar 打包（Windows 原生版，对应 scripts/package-python-sidecar.sh）。

.DESCRIPTION
  用 uv 把 backend-py 打成随桌面版分发的 Python 运行时，输出到 build\python-runtime。
  同时复制 plugin-packages：后端 plugins/catalog.py 按 _repo_root()/plugin-packages
  查找内置与官方插件清单，缺了它 /api/plugins/catalog 会返回空列表。

.PARAMETER OutDir
  输出目录，默认 <仓库根>\build\python-runtime。
#>
param(
    [string]$OutDir = ""
)

$ErrorActionPreference = "Stop"

$RootDir = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$PyDir = Join-Path $RootDir "backend-py"
if (-not $OutDir) { $OutDir = Join-Path $RootDir "build\python-runtime" }
$TargetPython = if ($env:PYTHON_VERSION) { $env:PYTHON_VERSION } else { "3.12" }
$Target = if ($env:OPENDESIGN_DIST_PLATFORM) { $env:OPENDESIGN_DIST_PLATFORM } else { "windows-amd64" }

if ($Target -ne "windows-amd64") {
    Write-Error "Unsupported Python sidecar target: $Target (Windows native build only supports windows-amd64)" -ErrorAction Continue
    exit 2
}
if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Write-Error "uv is required to package the Python sidecar" -ErrorAction Continue
    exit 1
}

$TargetTriple = "x86_64-pc-windows-msvc"
$Stage = Join-Path ([System.IO.Path]::GetTempPath()) ("opendesign-python-runtime." + [Guid]::NewGuid().ToString("N"))

function Invoke-Checked {
    param(
        [string]$Command,
        [string[]]$CommandArgs
    )
    & $Command @CommandArgs
    if ($LASTEXITCODE -ne 0) {
        throw "$Command $($CommandArgs -join ' ') failed with exit code $LASTEXITCODE"
    }
}

function Remove-Bytecode {
    param([string]$Root)
    if (-not (Test-Path $Root)) { return }
    Get-ChildItem -Path $Root -Recurse -Directory -Filter "__pycache__" -ErrorAction SilentlyContinue |
        Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
    Get-ChildItem -Path $Root -Recurse -File -Filter "*.pyc" -ErrorAction SilentlyContinue |
        Remove-Item -Force -ErrorAction SilentlyContinue
}

function Assert-FirstFile {
    param([string]$Path, [string]$Filter, [string]$Message)
    $found = Get-ChildItem -Path $Path -Filter $Filter -File -ErrorAction SilentlyContinue | Select-Object -First 1
    if (-not $found) { throw $Message }
    return $found
}

New-Item -ItemType Directory -Path $Stage -Force | Out-Null

try {
    $PythonInstallDir = Join-Path $Stage "python"
    Invoke-Checked "uv" @("python", "install", "--install-dir", $PythonInstallDir, $TargetPython)
    # uv 安装目录下同时存在真实版本目录、版本跳转链接与 .temp/.lock 等条目，直接定位 python.exe 所在的真实安装根目录。
    $PythonBin = Get-ChildItem -Path $PythonInstallDir -Recurse -Filter "python.exe" -File -ErrorAction SilentlyContinue | Select-Object -First 1
    if (-not $PythonBin) { throw "uv Python install did not provide python.exe" }
    $PythonRoot = $PythonBin.Directory

    $Requirements = Join-Path $Stage "requirements.txt"
    Invoke-Checked "uv" @("export", "--project", $PyDir, "--locked", "--no-dev", "--no-emit-project", "--format", "requirements-txt", "--output-file", $Requirements)

    $SitePackages = Join-Path $Stage "site-packages"
    Invoke-Checked "uv" @("pip", "install", "--python-platform", $TargetTriple, "--python-version", $TargetPython, "--target", $SitePackages, "--requirement", $Requirements)

    $WheelsDir = Join-Path $Stage "wheels"
    Invoke-Checked "uv" @("build", "--wheel", "--out-dir", $WheelsDir, $PyDir)
    $Wheel = Get-ChildItem -Path $WheelsDir -Filter "*.whl" -File | Select-Object -First 1
    if (-not $Wheel) { throw "uv build did not produce a wheel" }

    Invoke-Checked "uv" @("pip", "install", "--python-platform", $TargetTriple, "--python-version", $TargetPython, "--target", $SitePackages, "--no-deps", $Wheel.FullName)

    $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
    # sidecar 通过 PYTHONPATH 加载 site-packages，Python 不会处理其中的 .pth；
    # 用 sitecustomize 补一次 site.addsitedir，让 pywin32 等依赖注册额外路径与 DLL 目录。
    $siteCustomize = @'
"""Portable sidecar runtime: apply .pth files in this site-packages directory."""
import os
import site

site.addsitedir(os.path.dirname(os.path.abspath(__file__)))
'@
    $siteCustomize = $siteCustomize -replace "`r`n", "`n"
    [System.IO.File]::WriteAllText((Join-Path $SitePackages "sitecustomize.py"), $siteCustomize, $utf8NoBom)

    $env:PYTHONDONTWRITEBYTECODE = "1"
    $env:PYTHONPATH = $SitePackages
    Invoke-Checked $PythonBin.FullName @("-c", "import agentscope, fastapi, opendesign_backend; print('sidecar imports ok')")

    Remove-Bytecode $SitePackages

    $BackendPackage = Join-Path $SitePackages "opendesign_backend"
    Assert-FirstFile (Join-Path $BackendPackage "runtime") "schema_v*.sql" "Python wheel is missing runtime schema SQL assets" | Out-Null
    Assert-FirstFile (Join-Path $BackendPackage "runtime\presets") "*.json" "Python wheel is missing runtime preset assets" | Out-Null
    Assert-FirstFile (Join-Path $BackendPackage "domains\assets") "builtin_skills.json" "Python wheel is missing builtin skill seed assets" | Out-Null

    $AgentscopeLicense = Get-ChildItem -Path $SitePackages -Directory -Filter "agentscope-*.dist-info" -ErrorAction SilentlyContinue |
        ForEach-Object { Join-Path $_.FullName "licenses\LICENSE" } |
        Where-Object { Test-Path $_ } |
        Select-Object -First 1
    if (-not $AgentscopeLicense) { throw "Python sidecar is missing the AgentScope license text" }

    if (Test-Path $OutDir) { Remove-Item -Path $OutDir -Recurse -Force }
    $LibDir = Join-Path $OutDir "lib"
    New-Item -ItemType Directory -Path $LibDir -Force | Out-Null
    Copy-Item -Path $PythonRoot.FullName -Destination (Join-Path $OutDir "python") -Recurse -Force
    Copy-Item -Path $SitePackages -Destination (Join-Path $LibDir "site-packages") -Recurse -Force

    $PluginPackages = Join-Path $RootDir "plugin-packages"
    if (-not (Test-Path $PluginPackages)) { throw "plugin-packages directory is missing" }
    Copy-Item -Path $PluginPackages -Destination (Join-Path $OutDir "plugin-packages") -Recurse -Force

    Remove-Bytecode $OutDir

    $bashLauncher = @'
#!/usr/bin/env bash
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
export PYTHONDONTWRITEBYTECODE=1
export PYTHONPATH="$ROOT/python/lib/python3.12:$ROOT/python/lib/python3.12/lib-dynload:$ROOT/lib/site-packages${PYTHONPATH:+:$PYTHONPATH}"
PYTHON="$ROOT/python/bin/python3"
[[ -x "$PYTHON" ]] || PYTHON="$ROOT/python/bin/python"
exec "$PYTHON" "$@"
'@
    $bashLauncher = $bashLauncher -replace "`r`n", "`n"
    [System.IO.File]::WriteAllText((Join-Path $OutDir "sidecar-python"), $bashLauncher, $utf8NoBom)

    $cmdLauncher = "@echo off`r`nsetlocal`r`nset `"PYTHONDONTWRITEBYTECODE=1`"`r`nset `"ROOT=%~dp0`"`r`nset `"PYTHONPATH=%ROOT%python\Lib;%ROOT%python\DLLs;%ROOT%lib\site-packages;%PYTHONPATH%`"`r`n`"%ROOT%python\python.exe`" %*`r`n"
    [System.IO.File]::WriteAllText((Join-Path $OutDir "sidecar-python.cmd"), $cmdLauncher, $utf8NoBom)

    Write-Host "Packaged Python sidecar runtime at $OutDir"
}
finally {
    if (Test-Path $Stage) { Remove-Item -Path $Stage -Recurse -Force -ErrorAction SilentlyContinue }
}