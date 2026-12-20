@echo off
chcp 65001 >nul
cd /d "%~dp0"
where bun >nul 2>nul || (echo 未找到 bun，请先安装 Bun：https://bun.sh ^& pause ^& exit /b 1)
bun "%~dp0scripts\package-desktop.mjs" %*
if errorlevel 1 pause
