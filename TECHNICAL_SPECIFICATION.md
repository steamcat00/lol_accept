# 技术规格说明书：LOL 自动接受匹配工具

本文档详细阐述了 "LOL 自动接受匹配工具" 的技术实现、程序流程和核心技术。

## 1. 概述

该工具是一个基于 Python 的桌面应用程序，旨在自动接受《英雄联盟》的游戏对局。它通过与游戏客户端在本地暴露的 LCU API (League Client Update API) 进行通信，实现对游戏状态的监控和自动化操作。

## 2. 系统架构

程序采用单体架构，主要由以下几个模块构成：

1.  **图形用户界面 (GUI)**: 基于 `tkinter` 构建，负责用户交互、状态显示和参数配置。
2.  **客户端信息获取模块**: 通过 `psutil` 遍历系统进程，定位 `LeagueClientUx.exe` 并从其命令行参数中解析 LCU API 的通信端口 (`--app-port`) 和授权令牌 (`--remoting-auth-token`)。
3.  **LCU API 交互模块**: 负责构建 HTTPS 请求，与 LCU API 进行安全通信（统一的 `lcu_request` 封装），以获取游戏状态并发送“接受对局”指令。
4.  **WebSocket 事件监听模块**: 一个独立的后台线程，与客户端建立 WebSocket (WAMP) 连接，订阅 `OnJsonApiEvent` 事件，实时接收游戏阶段与匹配确认状态的变化，并在检测到对局时调度接受逻辑。
5.  **断线重连机制**: WebSocket 断开后，监听线程自动重新获取客户端凭据并重建连接；连接建立后主动查询一次当前状态完成同步。
6.  **对局记录查重模块**: 从主窗口按钮弹出的独立窗口，通过 League Edge 战绩服务获取逐局完整名单，统计近期同场玩家（含队友与对手）的重复出现情况，以表格高亮展示。

## 3. 核心技术栈

-   **GUI 框架**: `tkinter` (Python 标准库)
    -   用于构建整个应用程序的窗口、按钮、标签、文本框等图形界面元素。
    -   使用 `ttk` 模块来提供更现代的外观和样式。
-   **进程管理**: `psutil` (第三方依赖)
    -   用于跨平台遍历系统进程，定位 `LeagueClientUx.exe` 进程。
    -   从进程的命令行参数 (`cmdline`) 中提取端口和令牌，无需调用外部 `WMIC` 命令，更高效且无需管理员权限。
-   **文本处理**: `re` (正则表达式)
    -   用于从命令行参数字符串中精确提取 `--app-port` (端口) 和 `--remoting-auth-token` (令牌) 的值。
-   **HTTP 通信**: `urllib.request` 模块 (标准库)
    -   用于向 LCU API 发送 HTTPS 请求。LCU API 是一个 RESTful API。
    -   所有请求统一通过 `lcu_request(port, token, method, path)` 封装发送，返回 `(HTTP状态码, 解析后的JSON)`。
-   **WebSocket 通信**: `websocket-client` (第三方依赖)
    -   LCU 在同一端口同一 Token 上开放了 WebSocket (WAMP 协议) 端点 `wss://127.0.0.1:{port}/`。
    -   连接建立后发送 WAMP 订阅指令 `[5, "OnJsonApiEvent"]`，即可实时接收所有 LCU 接口的事件推送（消息格式为 `[0, "OnJsonApiEvent", {"uri": ..., "eventType": ..., "data": ...}]`），彻底替代秒级轮询。
    -   使用 `WebSocketApp.run_forever()` 维持连接，并启用心跳（10 秒间隔 ping、5 秒超时）以尽快感知死连接。
-   **League Edge 战绩服务**: `edge_request()` 封装 (标准库 `urllib`)
    -   腾讯超级服的逐局完整名单不在 LCU 接口内，需通过客户端配置中的 League Edge 服务（`match-history-query`）获取。
    -   认证使用 LCU `/entitlements/v1/token` 返回的 `accessToken`（Bearer Token）；服务地址从 `/lol-client-config/v3/client-config/lol` 配置的 `league_edge.url` 动态读取。
-   **安全与加密**:
    -   `ssl`: LCU API 使用自签名 SSL 证书，因此在发送请求时，需要使用 `ssl` 模块创建一个不验证证书的上下文，以避免握手失败。
    -   `base64`: LCU API 的认证方式是 HTTP Basic Auth。需要将 `riot:{token}` 这个字符串编码为 Base64，并放入 `Authorization` 请求头中。
-   **并发模型**: `threading` 模块 (标准库)
    -   GUI 操作必须在主线程中执行。而网络请求和 WebSocket 事件监听是耗时操作，如果放在主线程会造成界面卡死。因此，程序启动一个独立的守护线程 (`daemon=True`) 来运行监听循环 (`listen_loop`)，实现了后台任务与前台界面的分离。
    -   使用 `root.after()` 实现从后台线程安全地更新 Tkinter UI 控件。

## 4. 程序流程

程序的整体工作流程可以通过下面的图表来描述。

### 流程图 (Mermaid Syntax)

```mermaid
graph TD
    A[程序启动] --> B[初始化GUI界面];
    B --> C[自动启动监听线程];
    C --> D{获取客户端信息 (端口/Token)};
    D -- 失败 --> E[记录日志: "等待客户端启动"];
    E --> |延迟5秒| D;
    D -- 成功 --> F[建立 WebSocket 连接并订阅 OnJsonApiEvent];
    F --> G[主动查询一次当前状态, 同步UI];
    F --> H{接收客户端事件推送};
    H -- "gameflow-phase 变化" --> I[更新阶段显示];
    I --> H;
    H -- "ready-check 更新" --> J{state 为 InProgress?};
    J -- 否 --> H;
    J -- 是 --> K{不在冷却期且未调度过?};
    K -- 否 --> H;
    K -- 是 --> L[延迟N秒调度接受];
    L --> M{仍处于 ReadyCheck?};
    M -- 否 --> N[跳过: 对局已取消或已接受];
    M -- 是 --> O[发送"接受匹配"请求];
    O --> P{接受是否成功?};
    P -- 是 --> Q[记录成功日志, 更新冷却时间];
    P -- 否 --> R[记录失败日志];

    F -- 连接断开 --> S[重新获取凭据并重连];
    S --> D;

    subgraph GUI交互
        T[用户操作开关] --> U{开启/关闭?};
        U -- 开启 --> C;
        U -- 关闭 --> V[停止监听线程并关闭 WebSocket];
    end
```

### 详细步骤说明

1.  **启动与初始化**:
    -   程序启动时，初始化 `tkinter` 主窗口和所有 UI 控件。
    -   程序会自动触发 `start_listening`，开启自动接受功能（默认开启）。

2.  **获取客户端凭据**:
    -   在后台监听线程中，首先调用 `get_client_info()`。
    -   该函数使用 `psutil.process_iter()` 遍历进程，查找名为 `LeagueClientUx.exe` 的进程。
    -   从进程的 `cmdline` 中使用正则表达式解析出 `--app-port` 和 `--remoting-auth-token`。
    -   此方式无需管理员权限，且比 `WMIC` 更快、更可靠。
    -   如果获取失败（通常是因为客户端未运行），程序会等待5秒后重试。

3.  **事件监听 (WebSocket)**:
    -   成功获取凭据后，线程调用 `run_websocket()` 连接 `wss://127.0.0.1:{port}/`，握手时携带与 REST 相同的 Basic Auth 头，并声明 `wamp` 子协议。
    -   连接建立后发送 `[5, "OnJsonApiEvent"]` 订阅所有 LCU 接口事件。
    -   因为 WebSocket 只推送状态的变化，连接建立后会主动通过 REST 查询一次当前状态（`/lol-gameflow/v1/session` 与 `/lol-matchmaking/v1/ready-check`）同步 UI。
    -   事件消息在 `on_ws_message()` 中解析，并通过 `root.after()` 分发到主线程处理：
        -   `/lol-gameflow/v1/gameflow-phase`: 游戏阶段 (如 `Lobby`, `Matchmaking`, `ReadyCheck` 等) 变化，更新状态标签。
        -   `/lol-matchmaking/v1/ready-check`: 匹配确认状态变化。当 `state` 为 `InProgress`（匹配已找到）且满足条件时，调度自动接受：
            -   距离上次成功接受已超过10秒（`last_accepted` 冷却时间），防止重复接受；
            -   `accept_scheduled` 标志为 `False`，防止同一局重复调度。

4.  **接受对局**:
    -   延迟接受通过 `root.after(delay * 1000, do_accept)` 在主线程调度，监听线程在等待期间保持畅通，不阻塞后续事件。
    -   `do_accept()` 先复查当前阶段是否仍为 `ReadyCheck`（延迟期间对局可能已被取消），确认后再调用 `accept_match()`。
    -   `accept_match()` 通过 `lcu_request` 向 `https://127.0.0.1:{port}/lol-matchmaking/v1/ready-check/accept` 发送一个空的 `POST` 请求（需包含正确的认证头）。
    -   如果请求成功 (HTTP 状态码为 204 No Content)，则认为接受成功，记录日志并更新 `last_accepted` 时间戳；如果失败，则记录失败日志。

5.  **连接维持与断线重连**:
    -   监听线程的循环在每次连接前重新获取客户端凭据（客户端重启会更换端口和令牌）。
    -   `run_forever()` 启用了心跳（每 10 秒 ping、5 秒超时），连接失效（客户端关闭、网络异常）最多约 15 秒内被感知，`run_forever` 随即返回。
    -   连接断开后，线程在 2 秒后重新获取凭据并重连，实现断线重连。

6.  **停止与退出**:
    -   当用户通过 GUI 关闭开关时，`self.is_running` 标志位被设为 `False`，并主动调用 `WebSocketApp.close()` 关闭连接，使监听线程尽快退出。
    -   关闭窗口时，`tkinter` 的 `mainloop` 结束，整个程序退出。由于后台线程是守护线程，它会随主程序的退出而结束。

7.  **对局记录查重**:
    -   主窗口点击"对局记录查重"按钮弹出独立窗口 (`MatchHistoryWindow`)，打开后自动开始分析；窗口已存在时再次点击会前置已打开的窗口（`_bring_to_front`：最小化则先还原，再置顶 200ms 强制提升后取消，不重新分析）。
    -   腾讯超级服的逐局完整名单不在 LCU 接口内（`/lol-match-history/v1/gameId/...` 等详情接口均返回 404，对局列表接口每局也只包含自己一人的身份信息，且 `/lol-match-history/v1/recently-played-summoners` 返回的是去重后的玩家清单而非逐场记录），而是通过客户端配置中的 League Edge 服务 (`match-history-query`) 获取：
        -   认证：Bearer Token 使用 LCU `/entitlements/v1/token` 返回的 `accessToken`；
        -   服务地址：从 LCU `/lol-client-config/v3/client-config/lol` 配置的 `league_edge.url` 动态读取（随平台变化，如 `https://hn1-k8s-sgp.lol.qq.com:21019`）；
        -   对局列表：`/match-history-query/v1/products/lol/player/{puuid}?startIndex=0&count={N}&tagsQueryType=AND`，返回 `HN1_{gameId}` 格式的 matchId 数组（实时，含最新对局）；
        -   单局详情：`/match-history-query/v1/products/lol/{matchId}/SUMMARY`，返回完整记分板（`json.participants` 含全部 10 名玩家的 puuid、Riot ID、summonerId、队伍、英雄、KDA 等）。各局通过 8 路线程池并发获取（`FETCH_CONCURRENCY`），结果按列表顺序解析以保证"出现的局"顺序稳定；窗口提前关闭时取消未开始的请求。
    -   玩家以 puuid 为唯一标识（缺失时退回 summonerId / 名字），显示名使用与游戏内一致的 `riotIdGameName`（此版本 `summonerName` 为空）；先定位"自己"所在队伍再统计其余玩家，自己不计入结果。
    -   工作线程的进度与结果通过线程安全队列 (`queue.Queue`) 交给主线程的 100ms 轮询任务渲染，所有 Tk 操作均在主线程执行，避免跨线程操作 Tk 控件。
    -   结果以逐局列表呈现（`ttk.Treeview` 树形模式）：顶层每行为一局（模式 + 时间 + 我的胜负，胜利绿底 / 失败红底，默认折叠；"出现次数"列显示本局遇到的重复玩家数），双击展开显示双方玩家子行（先"己方（蓝/红方）"后"对方（红/蓝方）"，含灰色队伍分隔行），玩家子行带缩进。
    -   玩家子行显示：玩家名（自己带"（我）"后缀）、该局胜负、KDA、该玩家在分析范围内的出现次数/同队/对面次数、评分；出现次数大于 1 的玩家视为"重复出现"，黄色高亮标注。汇总行含"我的战绩 W胜 L负"。
    -   胜负与 KDA 为防御式解析（`extract_win` / `extract_kda`，含 `normalize_win` 值归一化）：依次尝试 `participant.win` → `participant.stats.win` → `match.teams` 按 `teamId` 匹配，值兼容布尔/数值/字符串（'Win'/'true'/'1' 等）；KDA 需 kills/deaths/assists 三者均为非负数，字段缺失时对应单元格留空（胜负显示"未知"）。逐局名单与查重统计共用同一次并发 SUMMARY 请求，无新增网络开销。
    -   重开对局用 `detect_remake` 单独识别（与游戏客户端一致显示"重开"，灰色底，不计入胜负汇总）：SUMMARY 中重开局全员 `gameEndedInEarlySurrender=True`（另有 `gameEndedInIGNBSurrender` / `teamEarlySurrendered` 等标志，均在参与者或其 `stats` 上防御式检测），兜底判定 `gameDuration` ≤ 300 秒（实测重开局仅 71 秒）；注意重开局 `endOfGameResult` 仍为 'GameComplete'、`win` 字段按队伍随意赋值，均不可作判据。
    -   评分列用 `compute_match_scores` 本地近似计算（WeGame 官方评分 `game_score` / `is_mvp` / `is_svp` 只随 WeGame/掌盟登录态下发，掌盟公开接口 `mlol.qt.qq.com/go/battle_info/get_battle_detail_h5` 实测统一返回 1001 登录态失效，League Edge SUMMARY/DETAILS 视图均无评分字段）：按该局 SUMMARY 全量统计将 KDA/参团率/输出占比/承伤占比/视野·分/补刀·分/经济占比各自软上限归一化后加权（0.25/0.16/0.21/0.08/0.10/0.12/0.08），叠加胜负 +0.3、一血 +0.2、多杀加成，围绕 5.6 以 ×1.35 展开后保留 1 位小数；MVP/SVP = 胜败双方各自最高分（口径与客户端弹窗一致，用 `extract_win` 分组），金色前景标注。重开局不评分（列留空）。数值为工具自算，非官方评分。
    -   真分链路（可选）：主窗口"QQ 扫码获取真分 Cookie"按钮拉起独立子进程（`main --qq-login`，避免 pywebview 事件循环混入 Tk 主线程），用 pywebview（Windows 走 WebView2）弹出嵌入浏览器打开 lol.qq.com，手机 QQ 扫码后后台轮询 `window.get_cookies()`（每 2 秒，出现 `p_skey`/`skey` 即认定登录成功，5 分钟超时），再切 qt.qq.com 合并抓取适用 cookie，写入程序同目录 `mlol_cookie.txt`（等同登录凭据，与 `mlol_area.json` 一起被 .gitignore 忽略；窗口存活期间才能读 cookie，关闭后读取会报错）。分析时若有该文件，则调掌盟详情接口（带 Cookie 头 + lol.qq.com Referer）并发获取每局官方评分与 MVP/SVP，按 puuid 优先、名字兜底匹配覆盖自算分；掌盟 `game_score` 同样为显示分 ×10000。掌盟 area_id 与平台前缀（如 HN1）无公开映射表：`_resolve_area_id` 用一局已知对局扫描 1~40 实测（业务码 0 即正确），结果缓存到 `mlol_area.json`；任一请求返回 1001 视为 Cookie 失效，中止真分并在汇总行提示重新扫码。汇总行注明评分来源（"掌盟真分 N 局 / 自算 M 局"），单局失败不影响其它局。

