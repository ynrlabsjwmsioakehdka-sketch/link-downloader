@echo off
chcp 65001 >nul
cd /d "%~dp0"
set "VENV=.venv"
if not exist "%VENV%\Scripts\python.exe" set "VENV=.venv-build"
if not exist "%VENV%\Scripts\python.exe" (
    echo 请按 README 创建 .venv 并安装依赖。
    exit /b 1
)
echo 正在校验并暂存解析内核...
"%VENV%\Scripts\python.exe" -m app.core_update
if errorlevel 1 exit /b 1
pause
