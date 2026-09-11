@echo off
chcp 65001 > nul

rem 切换到当前脚本所在的目录
cd /d "%~dp0"

rem 检查 uv 是否安装
where uv >nul 2>nul
if %errorlevel% NEQ 0 (
    echo [ERROR] 未检测到 uv，请先安装：pip install uv
    pause
    exit /b
)

rem 使用 PowerShell 隐藏窗口运行 uv（无 DOS 窗口）
powershell -WindowStyle Hidden -Command "uv run main.py"