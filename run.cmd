@echo off
chcp 65001 >nul

REM 切换到当前脚本所在的目录
cd /d "%~dp0"

REM 直接运行打包后的 exe（无需 uv，无 DOS 窗口）
if exist "dist\lol_accept.exe" (
    start "" "dist\lol_accept.exe"
) else (
    echo [INFO] 未找到打包后的 exe，使用 uv 运行源码
    if exist ".venv\Scripts\uv.exe" (
        ".venv\Scripts\uv.exe" run main.py
    ) else (
        uv run main.py
    )
)