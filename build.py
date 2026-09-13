#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Nuitka 打包脚本 - 生成 dist/lol_accept.exe"""

import subprocess
import sys
import os

PROJECT_NAME = "lol_accept"
MAIN_SCRIPT = "main.py"
ICON_FILE = "res/zilean_transparent.ico"
OUTPUT_DIR = "dist"
PYTHON = ".venv\\Scripts\\python.exe"

def main():
    print(f"[INFO] 正在使用 Nuitka 打包 {PROJECT_NAME}.exe ...")
    print(f"[INFO] 主脚本: {MAIN_SCRIPT}")
    print(f"[INFO] 图标文件: {ICON_FILE}")
    print(f"[INFO] 输出目录: {OUTPUT_DIR}")
    print()

    if not os.path.exists(MAIN_SCRIPT):
        print(f"[ERROR] 找不到主脚本 {MAIN_SCRIPT}")
        return 1

    icon_arg = []
    if os.path.exists(ICON_FILE):
        icon_arg = [f"--windows-icon-from-ico={ICON_FILE}"]
    else:
        print(f"[WARN] 找不到图标文件 {ICON_FILE}，将使用默认图标")

    cmd = [
        PYTHON, "-m", "nuitka",
        "--standalone",
        "--onefile",
        "--windows-console-mode=disable",
        "--enable-plugin=tk-inter",
        *icon_arg,
        f"--output-filename={PROJECT_NAME}.exe",
        f"--output-dir={OUTPUT_DIR}",
        "--assume-yes-for-downloads",
        "--remove-output",
        MAIN_SCRIPT,
    ]

    print(f"[CMD] {' '.join(cmd)}")
    print()

    result = subprocess.run(cmd)
    if result.returncode != 0:
        print(f"\n[ERROR] 打包失败，退出码: {result.returncode}")
        return result.returncode

    print()
    print("[SUCCESS] 打包完成！")
    output_path = os.path.join(OUTPUT_DIR, f"{PROJECT_NAME}.exe")
    print(f"[OUTPUT] {output_path}")

    if os.path.exists(output_path):
        size = os.path.getsize(output_path)
        print(f"[SIZE] {size} bytes ({size / 1024 / 1024:.2f} MB)")

    return 0

if __name__ == "__main__":
    sys.exit(main())