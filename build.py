#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Nuitka 打包脚本 - 生成 dist/lol_accept.exe"""

import subprocess
import sys
import os
import shutil
import tempfile

from versionstamp import nuitka_args, remove_stamp, write_stamp

PROJECT_NAME = "lol_accept"
MAIN_SCRIPT = "main.py"
ICON_FILE = "res/zilean_transparent.ico"
OUTPUT_DIR = "dist"
# Nuitka 构建树必须放纯 ASCII 路径：链接参数过长时 scons 把参数写入 response
# 文件（固定 UTF-8 编码），而 link.exe 按系统 ANSI(GBK) 读取，含中文的项目路径
# （含其 8.3 短名）会被解码成乱码导致 LNK1104。编译阶段不受影响，因此只在
# 临时目录构建，成功后把 exe 拷回 OUTPUT_DIR。
BUILD_DIR = os.path.join(tempfile.gettempdir(), "lol_accept_build")
PYTHON = ".venv\\Scripts\\python.exe"

def main():
    print(f"[INFO] 正在使用 Nuitka 打包 {PROJECT_NAME}.exe ...")
    print(f"[INFO] 主脚本: {MAIN_SCRIPT}")
    print(f"[INFO] 图标文件: {ICON_FILE}")
    print(f"[INFO] 构建目录: {BUILD_DIR}")
    print(f"[INFO] 产物目录: {os.path.abspath(OUTPUT_DIR)}")
    print()

    if not os.path.exists(MAIN_SCRIPT):
        print(f"[ERROR] 找不到主脚本 {MAIN_SCRIPT}")
        return 1

    icon_arg = []
    if os.path.exists(ICON_FILE):
        icon_arg = [f"--windows-icon-from-ico={ICON_FILE}"]
    else:
        print(f"[WARN] 找不到图标文件 {ICON_FILE}，将使用默认图标")

    # 构建期铸版：生成 _build_version.py，Nuitka 通过 --include-module 编进 exe；
    # 构建结束必须清理，否则开发态会一直读到旧的 stamp（优先于 git）。
    info = write_stamp(".")
    print(f"[INFO] 版本: {info.display()} (来源: {info.source}, commit: {info.commit or '-'})")
    print(f"[INFO] 构建时间: {info.build_time}")
    print(f"[INFO] PE 版本: {info.windows_version()}")

    cmd = [
        PYTHON, "-m", "nuitka",
        "--standalone",
        "--onefile",
        "--windows-console-mode=disable",
        "--enable-plugin=tk-inter",
        *icon_arg,
        *nuitka_args(info,
                     product_name="LOL 自动接受匹配",
                     file_description="LOL 自动接受匹配"),
        f"--output-filename={PROJECT_NAME}.exe",
        f"--output-dir={BUILD_DIR}",
        "--assume-yes-for-downloads",
        "--remove-output",
        MAIN_SCRIPT,
    ]

    print(f"[CMD] {' '.join(cmd)}")
    print()

    try:
        result = subprocess.run(cmd)
    finally:
        remove_stamp(".")
    if result.returncode != 0:
        print(f"\n[ERROR] 打包失败，退出码: {result.returncode}")
        return result.returncode

    print()
    print("[SUCCESS] 打包完成，拷贝产物 ...")
    built_path = os.path.join(BUILD_DIR, f"{PROJECT_NAME}.exe")
    if not os.path.exists(built_path):
        print(f"[ERROR] 构建产物缺失: {built_path}")
        return 1
    output_path = os.path.join(OUTPUT_DIR, f"{PROJECT_NAME}.exe")
    os.makedirs(OUTPUT_DIR, exist_ok=True)
    try:
        shutil.copy2(built_path, output_path)
    except PermissionError:
        print(f"[ERROR] 无法写入 {output_path}（旧 exe 可能正在运行）")
        return 1
    print(f"[OUTPUT] {output_path}")

    if os.path.exists(output_path):
        size = os.path.getsize(output_path)
        print(f"[SIZE] {size} bytes ({size / 1024 / 1024:.2f} MB)")

    return 0

if __name__ == "__main__":
    sys.exit(main())