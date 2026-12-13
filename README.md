# LOL 自动接受匹配工具

这是一个使用 Python 编写的英雄联盟 (League of Legends) 自动接受对局工具。它通过与本地客户端 API 交互，自动检测并接受匹配，让你不再错过任何一场游戏。

## ✨ 功能

- **自动检测**: 自动检测并连接到正在运行的英雄联盟客户端。
- **自动接受**: 当匹配准备就绪时，自动接受对局。
- **实时事件驱动**: 通过 WebSocket 订阅客户端事件，匹配出现即刻响应，不再依赖秒级轮询。
- **可配置延迟**: 可以自定义检测到匹配后的接受延迟时间（秒）。
- **图形用户界面 (GUI)**: 拥有简单直观的图形界面，方便操作。
- **状态显示**: 实时显示当前客户端的游戏状态（如：大厅中、匹配中、等待接受等）。
- **对局记录查重**: 通过官方战绩服务（League Edge）获取逐局完整名单，统计与你同场玩家（含队友与对手）的重复出现情况，重复玩家高亮显示，可分析最近最多 50 局。最后一次成功查询的结果会自动缓存，游戏未开启时也能打开窗口浏览。
- **运行日志**: 提供详细的运行日志，方便追踪程序行为和排查问题。
- **启停开关**: 可以随时通过界面上的开关来启用或禁用自动接受功能。

## 📋 要求

- **操作系统**: Windows
- **Python**: 3.9+
- **依赖管理**: 推荐使用 `uv` (自动管理虚拟环境和依赖)
- **运行时依赖**: `psutil`、`websocket-client` (由 uv 自动安装)

## 🚀 如何使用

### 方式一：使用 uv（推荐，自动管理依赖）
```bash
# 仅需执行一次：安装 uv（如果未安装）
# pip install uv

# 直接运行（自动创建虚拟环境、安装依赖、运行程序）
uv run main.py
```

### 方式二：传统 pip 方式
1.  **确保 Python 3.9+ 环境已安装**。
2.  **创建虚拟环境并安装依赖**:
    ```bash
    python -m venv .venv
    .venv\Scripts\activate
    pip install psutil
    ```
3.  **运行程序**:
    -   双击运行 `main.py`，或在终端执行 `python main.py`
4.  **启动英雄联盟客户端**: 确保你的英雄联盟客户端正在运行并已登录。
5.  **开始使用**:
    -   程序启动后会自动开始检测客户端并监听匹配。
    -   你可以在 "接受延迟设置" 中修改延迟时间。
    -   你可以通过 "自动接受控制" 下的开关来随时暂停或恢复功能。
    -   点击 "对局记录查重" 按钮可打开独立窗口，分析近期对局中重复遇到的玩家。

## 🖼️ 界面截图

![image](images/screenshot.png)  

## 🙏 致敬

本项目基于吾爱破解论坛原作者的作品改进：
- 原帖地址：https://www.52pojie.cn/thread-2053819-1-1.html
- 感谢原作者分享源码与思路

## 🔢 版本号

窗口标题会显示当前版本，例如 `LOL 自动接受匹配 v0.1.0-3-gabc1234`：

- **开发态**：实时读取 `git describe --tags --dirty --always`。正好在 tag 上显示 `v0.1.0`；tag 后有提交显示 `v0.1.0-3-gabc1234`；工作区有改动追加 `-dirty`。
- **打包后**：`build.py` 在构建前把版本写死到 `_build_version.py` 并编进 exe（构建结束自动删除），目标机无需 git 和源码仓库；exe"属性 → 详细信息"里同时写入 FileVersion / ProductVersion（如 `0.1.0.0`）。
- 版本号以 git tag 为准，发版时打一个 `v0.1.1` 形式的 tag 即可。没有 git 时依次回退到 `pyproject.toml` 的 `version`、`VERSION` 文件、`dev`。

版本号功能由独立库 `E:/_PythonProg/versionstamp` 提供（纯标准库，Python 3.9+）。本仓库通过 `pyproject.toml` 的 `[tool.uv.sources]` 以本地路径依赖它，首次构建前需确保该目录存在并执行 `uv sync`；日后库发布到 GitHub 后可把路径依赖换成 git URL。

## 📦 打包为单文件 EXE（Nuitka）

推荐使用 **Nuitka** 打包，生成的 EXE 体积小、启动快、杀毒软件误报极低。

### 安装 Nuitka
```bash
uv pip install nuitka
```

### 打包命令
```bash
# 推荐：项目自带脚本，自动铸版并写入 exe 版本资源
uv run python build.py

# 或双击 _build.cmd（内部同样调用 build.py）
```

`build.py` 会自动在 Nuitka 命令中追加版本参数（无需手写）：

| 参数 | 作用 |
|------|------|
| `--windows-file-version=0.1.0.0` | exe 属性里的文件版本 |
| `--windows-product-version=0.1.0.0` | exe 属性里的产品版本 |
| `--include-module=_build_version` | 把构建期版本模块编进 exe |
| `--windows-product-name=...` | 产品名称（"LOL 自动接受匹配"） |
| `--windows-file-description=...` | 文件描述（"LOL 自动接受匹配"） |

> 直接手写 `python -m nuitka ...` 也能出包，但不会铸版：目标机没有 git/源码时会显示 `vdev`，exe 属性里也没有版本号，因此不推荐。

### 参数说明（build.py 使用的固定参数）
| 参数 | 作用 |
|------|------|
| `--standalone` | 独立模式，包含所有依赖 |
| `--onefile` | 打包为单个 EXE 文件 |
| `--windows-console-mode=disable` | 隐藏控制台窗口（GUI程序必加） |
| `--enable-plugin=tk-inter` | 正确打包 tkinter/Tcl/Tk |
| `--windows-icon-from-ico=...` | 设置 EXE 图标（窗口图标另由代码 `root.iconbitmap()` 设置） |
| `--include-module=_build_version` | 编入 versionstamp 生成的版本模块 |
| `--assume-yes-for-downloads` | 自动下载依赖工具（如 Dependency Walker） |

### 输出
- `dist/lol_accept.exe` —— 约 8 MB，单文件无依赖，可直接分发
- 首次打包会自动下载依赖工具，耗时较长；后续利用缓存极快

### 图标制作（可选）
或使用项目自带的 `res/zilean_transparent.ico`（已去除背景的时光老头头像）。

## ⚠️ 免责声明

-   本工具仅供学习和便利之用。
-   使用第三方工具与游戏客户端交互可能违反游戏的用户协议。请自行承担使用风险。
-   开发者不对因使用本工具而导致的任何账户问题负责。

## 📄 许可证

本项目基于 [MIT License](LICENSE) 开源发布。
