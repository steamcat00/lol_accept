@echo off
chcp 65001 > nul

:: ============================================================================
:: 1. 检查并请求管理员权限
:: ============================================================================
fsutil dirty query %systemdrive% >nul
if %errorlevel% NEQ 0 (
    echo [INFO] 当前非管理员权限，正在请求管理员权限...
    powershell.exe -Command "Start-Process -FilePath '%0' -Verb RunAs"
    exit /b
)
echo [SUCCESS] 已获取管理员权限。
echo.


:: ============================================================================
:: 2. 执行主要任务 (从这里开始是您之前的脚本逻辑)
:: ============================================================================
rem 设置窗口标题
title Run Python Script as Admin

rem --- 切换到当前脚本所在的目录 ---
rem %~dp0 会获取批处理文件所在的完整路径
cd /d "%~dp0"
echo 当前目录已切换至：%cd%
echo.

rem --- 激活Python虚拟环境 ---
echo 正在激活 Python 虚拟环境...
rem 检查虚拟环境激活脚本是否存在
if not exist ".venv\scripts\activate.bat" (
    echo [ERROR] 找不到虚拟环境激活文件 .venv\scripts\activate.bat
    echo 请确认您已在项目根目录下创建了名为 .venv 的虚拟环境。
    echo.
    pause
    exit /b
)
rem 使用 call 命令执行，这样在 activate.bat 执行完毕后会返回到这个脚本继续执行
call .venv\scripts\activate.bat
echo 虚拟环境已激活。
echo.

rem --- 运行Python主程序 ---
echo 正在运行 main.py ...
rem 检查 main.py 是否存在
if not exist "main.py" (
    echo [ERROR] 找不到主程序文件 main.py
    echo.
    pause
    exit /b
)
start "" pythonw main.py
