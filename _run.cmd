@echo off

REM 切换到当前脚本所在的目录
cd /d "%~dp0"

REM 直接以最新源代码运行（不使用 dist 下打包的 exe，便于验证最新程序改动）
if exist ".venv\Scripts\uv.exe" (
    ".venv\Scripts\uv.exe" run main.py
) else (
    uv run main.py
)
