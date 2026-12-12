@echo off
chcp 65001 >nul
cd /d "%~dp0"
set "VENV=.venv"
if not exist "%VENV%\Scripts\python.exe" set "VENV=.venv-build"
if not exist "%VENV%\Scripts\python.exe" (
    echo 请按 README 创建 .venv 并安装依赖。
    exit /b 1
)
if not exist "ffmpeg\ffmpeg.exe" (
    "%VENV%\Scripts\python.exe" tools\prepare_ffmpeg.py
    if errorlevel 1 exit /b 1
)
rem 第一次运行源码版时先编译网盘引擎（需要 Go）
if not exist "pan\bin\pan-engine.exe" (
    pushd pan
    go build -tags nowebtorrent,purego_utp -trimpath -ldflags "-s -w" -o bin\pan-engine.exe .\cmd\pan-engine
    popd
)
start "" "%VENV%\Scripts\pythonw.exe" "main.py"
