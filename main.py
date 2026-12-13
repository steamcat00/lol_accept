import subprocess
import re
import base64
import json
import math
import queue
import time
import urllib.request
import urllib.error
import ssl
import sys
import os
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
import tkinter as tk
from tkinter import ttk, messagebox

from versionstamp import get_version_info

try:
    import psutil
except ImportError:
    psutil = None

try:
    import websocket
except ImportError:
    websocket = None

# 版本号：开发态实时读 git，打包后读构建期写死的 _build_version 模块
VERSION_INFO = get_version_info()

def get_client_info():
    """
    通过psutil获取LeagueClient的端口和token信息
    """
    if psutil is None:
        print("psutil库未安装，请运行: pip install psutil")
        return None, None

    try:
        for proc in psutil.process_iter(['pid', 'name', 'cmdline']):
            try:
                info = proc.info
                name = info['name'].lower()
                if 'leagueclientux' in name:
                    cmdline = info['cmdline']
                    if not cmdline:
                        continue
                    commandline_output = ' '.join(cmdline)

                    # 使用正则表达式提取port和token (无引号格式)
                    port_match = re.search(r'--app-port=(\d+)', commandline_output)
                    token_match = re.search(r'--remoting-auth-token=([^\s]+)', commandline_output)

                    if port_match and token_match:
                        port = port_match.group(1)
                        token = token_match.group(1)
                        return port, token
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                continue

        # 监听循环每 5 秒轮询一次，此处不打印以免控制台刷屏（界面日志已有“等待客户端启动...”提示）
        return None, None

    except Exception as e:
        print(f"获取客户端信息时出错: {e}")
        return None, None

def create_auth_header(token):
    """
    创建认证头
    """
    # 将token编码为base64
    auth_string = f"riot:{token}"
    encoded_auth = base64.b64encode(auth_string.encode('utf-8')).decode('utf-8')
    return {
        "Authorization": f"Basic {encoded_auth}",
        "Accept": "application/json",
        "Content-Type": "application/json"
    }

def lcu_request(port, token, method, path, timeout=5):
    """
    向 LCU API 发送 HTTPS 请求，返回 (HTTP状态码, 解析后的JSON)。

    - 状态码为 None 表示网络连接失败（客户端未运行/端口失效等）
    - 无响应体或 JSON 解析失败时 data 为 None
    """
    try:
        url = f"https://127.0.0.1:{port}{path}"
        headers = create_auth_header(token)

        # LCU使用自签名证书，创建不验证SSL的请求上下文
        context = ssl.create_default_context()
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE

        request = urllib.request.Request(url, headers=headers, method=method)
        response = urllib.request.urlopen(request, context=context, timeout=timeout)
        status = response.status
        raw = response.read()
        try:
            data = json.loads(raw.decode('utf-8')) if raw else None
        except (ValueError, UnicodeDecodeError):
            data = None
        return status, data

    except urllib.error.HTTPError as e:
        return e.code, None
    except Exception:
        return None, None

def check_game_status(port, token):
    """
    检查游戏状态
    """
    status, data = lcu_request(port, token, 'GET', '/lol-gameflow/v1/session')
    if status == 200 and isinstance(data, dict):
        return data.get('phase', 'None')
    return 'None'

def get_ready_check(port, token):
    """
    获取完整的 ready-check 数据（含 state、计时器等），失败返回 None
    """
    status, data = lcu_request(port, token, 'GET', '/lol-matchmaking/v1/ready-check')
    if status == 200 and isinstance(data, dict):
        return data
    return None

def accept_match(port, token):
    """
    接受匹配
    """
    status, _ = lcu_request(port, token, 'POST', '/lol-matchmaking/v1/ready-check/accept')
    if status == 204:
        print("成功接受匹配!")
        return True
    if status is None:
        print("接受匹配失败：无法连接客户端")
    else:
        print(f"接受匹配失败，状态码: {status}")
    return False

def edge_request(edge_host, access_token, method, path, timeout=15):
    """
    向 League Edge 战绩服务（腾讯超级服）发送请求，返回 (HTTP状态码, 解析后的JSON)。

    认证方式为 HTTP Bearer + entitlements accessToken（通过 LCU 的
    /entitlements/v1/token 获取）；该服务使用自签名/内部证书，不验证SSL。
    """
    try:
        url = f"{edge_host}{path}"
        context = ssl.create_default_context()
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE

        request = urllib.request.Request(url, method=method)
        request.add_header('Authorization', f'Bearer {access_token}')
        request.add_header('Accept', 'application/json')
        response = urllib.request.urlopen(request, context=context, timeout=timeout)
        raw = response.read()
        try:
            data = json.loads(raw.decode('utf-8')) if raw else None
        except (ValueError, UnicodeDecodeError):
            data = None
        return response.status, data

    except urllib.error.HTTPError as e:
        return e.code, None
    except Exception:
        return None, None

def find_dict_key_values(obj, key):
    """在任意嵌套的字典/列表结构中查找指定键名，返回所有匹配值的列表"""
    found = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k == key:
                found.append(v)
            found.extend(find_dict_key_values(v, key))
    elif isinstance(obj, list):
        for v in obj:
            found.extend(find_dict_key_values(v, key))
    return found

def normalize_win(value):
    """将 SUMMARY 中各种风格的胜负值归一化为 True(胜)/False(负)，无法识别返回 None"""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        return value.strip().lower() in ('win', 'true', '1', 'victory', '胜', '胜利')
    return None

def extract_win(participant, match=None):
    """防御式提取参与者胜负：participant.win → stats.win → match.teams 按 teamId 匹配，取不到返回 None"""
    win = normalize_win(participant.get('win'))
    if win is None and isinstance(participant.get('stats'), dict):
        win = normalize_win(participant['stats'].get('win'))
    if win is None and isinstance(match, dict) and participant.get('teamId') is not None:
        for team in match.get('teams') or []:
            if isinstance(team, dict) and team.get('teamId') == participant.get('teamId'):
                win = normalize_win(team.get('win'))
                break
    return win

def extract_kda(participant):
    """防御式提取 KDA：kills/deaths/assists 优先取顶层，其次 stats 子对象，三者齐全且为非负数才返回"""
    stats = participant.get('stats') if isinstance(participant.get('stats'), dict) else {}
    values = []
    for key in ('kills', 'deaths', 'assists'):
        value = participant.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            value = stats.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
            return None
        values.append(int(value))
    return "{}/{}/{}".format(*values)

def load_champion_names(port, token):
    """从客户端游戏数据读取英雄中文名映射 {championId: '称号·本名'}（如 '盲僧·李青'），失败返回空字典。

    SUMMARY 自带的 championName 只是英文内部名（如 LeeSin）；中文称谓取自客户端本地资源，
    随客户端版本同步。映射取不到不影响分析，英雄列由 extract_champion 逐级回退。
    """
    status, data = lcu_request(port, token, 'GET', '/lol-game-data/assets/v1/champion-summary.json',
                               timeout=10)
    if status != 200 or not isinstance(data, list):
        return {}
    names = {}
    for champion in data:
        if not isinstance(champion, dict):
            continue
        champion_id = champion.get('id')
        if isinstance(champion_id, bool) or not isinstance(champion_id, int):
            continue
        title = champion.get('name')
        real = champion.get('description')
        title = title.strip() if isinstance(title, str) else ''
        real = real.strip() if isinstance(real, str) else ''
        names[champion_id] = f"{title}·{real}" if title and real else (title or real)
    return names

def extract_champion(participant, champion_names):
    """防御式提取玩家所用英雄的显示名：中文映射 → SUMMARY 英文名 → 英雄{ID}，均无则返回空串"""
    champion_id = participant.get('championId')
    if isinstance(champion_id, int) and not isinstance(champion_id, bool):
        name = champion_names.get(champion_id)
        if name:
            return name
    name = participant.get('championName')
    if isinstance(name, str) and name.strip():
        return name.strip()
    return f"英雄{champion_id}" if champion_id is not None else ''

def detect_remake(match):
    """判断对局是否为重开（early surrender / IGNB）。

    实测（League Edge SUMMARY）：重开局全员 gameEndedInEarlySurrender=True（时长 71 秒），
    而 endOfGameResult 仍为 'GameComplete'、win 字段按队伍随意赋值，均不可作判据；
    兜底用时长：真实对局不可能在 5 分钟内结束，重开局仅 1-2 分钟。
    """
    participants = [p for p in match.get('participants') or [] if isinstance(p, dict)]
    for participant in participants:
        stats = participant.get('stats') if isinstance(participant.get('stats'), dict) else {}
        for source in (participant, stats):
            for key in ('gameEndedInEarlySurrender', 'gameEndedInIGNBSurrender',
                        'teamEarlySurrendered', 'teamIGNBSurrendered'):
                if source.get(key) is True:
                    return True
    duration = match.get('gameDuration')
    if isinstance(duration, (int, float)) and not isinstance(duration, bool):
        if duration > 10 ** 5:  # 毫秒归一化为秒
            duration /= 1000.0
        if duration <= 300:
            return True
    return False

def _score_num(value):
    """防御式取数值：非数字（含 bool/None/NaN/负数按 0 处理的需求方）一律记 0"""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value or value < 0:
        return 0
    return value

# —— 单局评分：移植 winer 项目（github.com/sunerpy/winer，MIT）对照 WeGame 校准的公式 ——
# 各项指标与全场 10 人人均值对比（单项目封顶 3 倍）加权平均，经逻辑曲线映射：
# 全场平均水平=6.0，1.25 倍平均=8.0，0.75 倍=3.6；权重为 winer 作者用 126 场峡谷 /
# 139 场大乱斗的 WeGame 实际打分拟合（MVP/SVP 一致率约 85%/83%），本工具再按实测
# WeGame 展示刻度做线性标定。
SCORE_WEIGHTS_RIFT = {  # 召唤师峡谷及派生模式（含迅捷玩法）：计补刀/视野，不计控制时长
    'kills': 0.12, 'assists': 0.09, 'damage': 0.09, 'tanked': 0.05,
    'gold': 0.36, 'minions': 0.06, 'vision': 0.04, 'survival': 0.19,
}
SCORE_WEIGHTS_ARAM = {  # 大乱斗：无补刀/视野，计控制时长（未按英雄定位细分，用基准权重）
    'kills': 0.09, 'assists': 0.09, 'damage': 0.10, 'tanked': 0.09,
    'gold': 0.34, 'cc': 0.01, 'survival': 0.22,
}
SCORE_CAP = 3.0          # 单项最高按全场人均的 3 倍封顶
SCORE_MEANINGFUL = 1.0   # 全场均值低于此数的指标不计入（权重同时移出分母）
SCORE_STEEPNESS = 4.0
SCORE_CENTRE = 1.0 - 0.4054651081081644 / SCORE_STEEPNESS  # ln(1.5)/4，使平均倍数恰得 6.0
# 展示刻度：按 2026-11-29 两局迅捷玩法（GZ100_601053311138 胜方 5 人 + GZ100_601053341363
# 败方 5 人）共 10 个 WeGame 实际评分最小二乘拟合（MAE 0.9 分；试过叠加胜负偏移项无增益）。
# 样本少、两端外推失真，评分下限截为 1.0；对照样本充足后可重标。
WG_SCALE_A = 1.476
WG_SCALE_B = 0.345

def _score_stats(participant):
    """汇总评分所需的原始统计，缺字段记 0"""
    return {
        'kills': _score_num(participant.get('kills')),
        'assists': _score_num(participant.get('assists')),
        'damage': _score_num(participant.get('totalDamageDealtToChampions')),
        'tanked': _score_num(participant.get('totalDamageTaken')),
        'gold': _score_num(participant.get('goldEarned')),
        'minions': (_score_num(participant.get('totalMinionsKilled'))
                    + _score_num(participant.get('neutralMinionsKilled'))),
        'vision': _score_num(participant.get('visionScore')),
        'cc': _score_num(participant.get('timeCCingOthers')),
        'deaths': _score_num(participant.get('deaths')),
        'heal': (_score_num(participant.get('totalHealsOnTeammates'))
                 + _score_num(participant.get('totalDamageShieldedOnTeammates'))),
    }

def _score_raw(participant, stat, average, weights):
    """winer 公式的 0-10 原始分（未做 WeGame 展示刻度标定）"""
    total = weight_sum = 0.0
    for key, weight in weights.items():
        usual = average['deaths'] if key == 'survival' else average[key]
        if usual < SCORE_MEANINGFUL:
            continue  # 全场均值过低的指标不计入（权重同时移出分母）
        if key == 'survival':
            ratio = (usual + 1.0) / (stat['deaths'] + 1.0)  # 存活按死亡数反比
        else:
            ratio = stat[key] / usual
        total += weight * min(ratio, SCORE_CAP)
        weight_sum += weight
    score = (10.0 / (1.0 + math.exp(-SCORE_STEEPNESS * (total / weight_sum - SCORE_CENTRE)))
             if weight_sum else 0.0)
    # 治疗/护盾加分：仅高于全场人均的部分计入，辅助定位权重更高，不进加权分母
    if average['heal'] >= SCORE_MEANINGFUL:
        over = min(stat['heal'] / average['heal'], SCORE_CAP) - 1.0
        if over > 0:
            support = participant.get('teamPosition') == 'UTILITY'
            score += (0.04 if support else 0.01) * over
    return score

def compute_match_scores(match, participants):
    """按 SUMMARY 全量统计计算每名玩家评分，并评定 MVP/SVP（胜败双方各自最高分）。

    WeGame 原始评分（game_score/is_mvp/is_svp）只随 WeGame/掌盟登录态下发，独立工具
    拿不到（掌盟公开接口实测返回 1001）。本公式移植自 winer 项目（MIT）对照 WeGame
    校准的权重，再按实测 WeGame 展示刻度线性标定。
    已知近似：大乱斗未按英雄定位细分权重；治疗加分的"辅助"以 teamPosition=UTILITY
    代理英雄定位；评分极低段截为 1.0。数值仅供快速判断"谁是这局的关键玩家"。
    返回与 participants 等长的列表，元素为 {'score': float, 'badge': 'MVP'|'SVP'|''}；
    重开局不评分（与客户端一致），元素为 None。
    """
    n = len(participants)
    if n == 0 or detect_remake(match):
        return [None] * n

    weights = SCORE_WEIGHTS_ARAM if match.get('queueId') == 450 else SCORE_WEIGHTS_RIFT
    stats = [_score_stats(p) for p in participants]
    average = {key: sum(s[key] for s in stats) / n for key in stats[0]}

    raw = []
    for participant, stat in zip(participants, stats):
        score = _score_raw(participant, stat, average, weights)
        raw.append(round(max(WG_SCALE_A * score + WG_SCALE_B, 1.0), 1))

    win_flags = [extract_win(p, match) for p in participants]
    result = []
    for i, p in enumerate(participants):
        badge = ''
        win = win_flags[i]
        if win is not None:
            side = [j for j, w in enumerate(win_flags) if w == win]
            if i == max(side, key=lambda j: raw[j]):
                badge = 'MVP' if win else 'SVP'
        result.append({'score': raw[i], 'badge': badge})
    return result

def format_score_text(score, badge):
    """评分列显示文本：分数 + MVP/SVP 徽章；无评分（重开局）返回空"""
    if score is None:
        return ''
    return f"{score:.1f}" + (f" {badge}" if badge else '')

def get_resource_path(relative_path):
    """获取资源文件的绝对路径（兼容开发环境和Nuitka onefile打包后环境）"""
    # Nuitka onefile 模式：资源解压在临时目录，通过 sys._MEIPASS 或 sys.argv[0] 所在目录获取
    if getattr(sys, 'frozen', False):
        # 打包后的环境
        base_path = getattr(sys, '_MEIPASS', os.path.dirname(sys.executable))
    else:
        # 开发环境
        base_path = os.path.dirname(os.path.abspath(__file__))
    return os.path.join(base_path, relative_path)

def get_app_data_dir():
    """缓存等可写数据的目录：程序入口（exe/脚本）所在目录

    Nuitka onefile 模式下 sys.frozen 不生效、__file__ 与 sys.executable 都指向
    临时解包目录，只有 sys.argv[0] 仍指向用户实际启动的 exe，因此优先按它取目录。
    """
    argv0 = sys.argv[0] if getattr(sys, 'argv', None) else ''
    if argv0:
        return os.path.dirname(os.path.abspath(argv0))
    if getattr(sys, 'frozen', False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))

def save_match_cache(path, my_puuid, champion_names, matches):
    """把最近一次成功拉取的对局原始数据写入缓存；失败静默（缓存不属于主流程）"""
    data = {
        'version': 1,
        'fetched_at': time.time(),
        'my_puuid': my_puuid,
        'champion_names': {str(k): v for k, v in champion_names.items()},
        'matches': matches,
    }
    tmp_path = path + '.tmp'
    try:
        with open(tmp_path, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, separators=(',', ':'))
        os.replace(tmp_path, path)  # 先写临时文件再替换，避免留下半截缓存
    except OSError:
        try:
            os.remove(tmp_path)
        except OSError:
            pass

def load_match_cache(path):
    """读取缓存（客户端未运行时的浏览数据）；文件缺失/损坏/版本不符返回 None"""
    try:
        with open(path, encoding='utf-8') as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get('version') != 1:
        return None
    matches = data.get('matches')
    if not isinstance(matches, list) or not matches:
        return None
    champion_names = {}
    if isinstance(data.get('champion_names'), dict):
        for key, value in data['champion_names'].items():
            if isinstance(value, str):
                try:
                    champion_names[int(key)] = value
                except (TypeError, ValueError):
                    continue
    fetched_at = data.get('fetched_at')
    return {
        'my_puuid': data.get('my_puuid'),
        'champion_names': champion_names,
        'matches': [m for m in matches if isinstance(m, dict)],
        'fetched_at': fetched_at if isinstance(fetched_at, (int, float)) else None,
    }

class LolAutoAcceptGUI:
    def __init__(self, root):
        self.root = root
        self.root.title(f"LOL 自动接受匹配 {VERSION_INFO.display()}")
        self.root.geometry("860x440")
        self.root.minsize(760, 400)
        self.root.resizable(True, True)

        # 设置窗口图标和任务栏图标
        try:
            icon_path = get_resource_path("res/zilean_transparent.ico")
            self.root.iconbitmap(icon_path)
        except Exception:
            pass  # 图标加载失败时静默忽略

        # 初始化变量
        self.port = None
        self.token = None
        self.is_running = False
        self.delay = 5  # 默认延迟5秒
        self.last_accepted = 0  # 上次接受匹配的时间
        self.animation_id = None
        self.ws_app = None  # 当前 WebSocket 连接
        self.gameflow_phase = 'None'  # 最近一次收到的游戏阶段
        self.ready_check_state = None  # 最近一次收到的准备确认状态
        self.accept_scheduled = False  # 是否已调度本次匹配的延迟接受
        self.match_history_window = None  # 对局记录查重窗口
        self._log_times = {}  # 各消息上次输出的时间，用于相同消息节流防刷屏

        # 状态映射
        self.status_mapping = {
            'None': '未进行',
            'Lobby': '大厅中',
            'Matchmaking': '正在匹配',
            'ReadyCheck': '等待接受',
            'ChampSelect': '英雄选择中',
            'InProgress': '游戏中',
            'Reconnect': '重新连接',
            'WaitingForStats': '等待统计',
            'PreEndOfGame': '游戏结束前',
            'EndOfGame': '游戏结束'
        }

        # 准备状态映射
        self.ready_check_mapping = {
            'None': '未知',
            'InProgress': '等待接受',
            'EveryoneReady': '所有人已准备',
            'StrangerCancelled': '陌生人取消',
            'PartyCancelled': '队伍取消',
            'Error': '错误'
        }

        self.setup_ui()
        self.check_admin()

        # 程序启动后自动开始检测
        self.root.after(1000, self.auto_start_detection)

    def setup_ui(self):
        # 设置样式
        self.style = ttk.Style()
        self.style.theme_use('clam')

        # 自定义样式
        self.style.configure('Title.TLabel', font=('Microsoft YaHei UI', 16, 'bold'), foreground='#333333')
        self.style.configure('Status.TLabel', font=('Microsoft YaHei UI', 12, 'bold'), foreground='#333333')
        self.style.configure('Section.TLabelframe', font=('Microsoft YaHei UI', 10, 'bold'))
        self.style.configure('Custom.TEntry', font=('Microsoft YaHei UI', 10))
        self.style.configure('Switch.TLabel', font=('Microsoft YaHei UI', 10, 'bold'))

        # 主框架
        main_frame = ttk.Frame(self.root, padding="15")
        main_frame.pack(fill=tk.BOTH, expand=True)

        # 标题
        title_label = ttk.Label(main_frame, text="LOL 自动接受匹配", style='Title.TLabel')
        title_label.pack(pady=(0, 15))

        # 内容区：左侧控制面板 + 右侧运行日志
        content_frame = ttk.Frame(main_frame)
        content_frame.pack(fill=tk.BOTH, expand=True)

        # ===== 左侧：控制面板 =====
        left_frame = ttk.Frame(content_frame)
        left_frame.pack(side=tk.LEFT, fill=tk.Y, padx=(0, 12))

        # 状态显示框架
        status_frame = ttk.LabelFrame(left_frame, text="游戏状态", padding="15", style='Section.TLabelframe')
        status_frame.pack(fill=tk.X, pady=(0, 12))

        self.status_label = ttk.Label(status_frame, text="未进行", style='Status.TLabel')
        self.status_label.pack()

        # 延迟设置框架
        delay_frame = ttk.LabelFrame(left_frame, text="接受延迟设置", padding="15", style='Section.TLabelframe')
        delay_frame.pack(fill=tk.X, pady=(0, 12))

        delay_inner_frame = ttk.Frame(delay_frame)
        delay_inner_frame.pack(fill=tk.X)

        ttk.Label(delay_inner_frame, text="延迟(秒):", font=('Microsoft YaHei UI', 10)).pack(side=tk.LEFT)

        self.delay_var = tk.StringVar(value="5")
        self.delay_entry = ttk.Entry(delay_inner_frame, textvariable=self.delay_var, width=10,
                                    font=('Microsoft YaHei UI', 10))
        self.delay_entry.pack(side=tk.LEFT, padx=(10, 0))

        ttk.Label(delay_frame, text="(检测到匹配后延迟多少秒接受)",
                  font=('Microsoft YaHei UI', 9), foreground='#888888').pack(anchor=tk.W, pady=(4, 0))

        # 开关控制框架
        switch_frame = ttk.LabelFrame(left_frame, text="自动接受匹配", padding="15", style='Section.TLabelframe')
        switch_frame.pack(fill=tk.X, pady=(0, 12))

        switch_inner_frame = ttk.Frame(switch_frame)
        switch_inner_frame.pack(fill=tk.X)

        ttk.Label(switch_inner_frame, text="关闭", font=('Microsoft YaHei UI', 10)).pack(side=tk.LEFT)

        # 开关滑块 (0=关闭, 1=开启)
        self.switch_var = tk.IntVar(value=1)  # 默认设置为开启
        self.switch_scale = tk.Scale(switch_inner_frame, from_=0, to=1, orient=tk.HORIZONTAL,
                                    variable=self.switch_var, length=100,
                                    highlightthickness=0, showvalue=0,
                                    troughcolor='#cccccc', bg='#f0f0f0',
                                    activebackground='#0078d7', relief='flat')
        self.switch_scale.pack(side=tk.LEFT, padx=10)

        ttk.Label(switch_inner_frame, text="开启", font=('Microsoft YaHei UI', 10)).pack(side=tk.LEFT)

        self.switch_status_label = ttk.Label(switch_inner_frame, text="已开启",
                                            font=('Microsoft YaHei UI', 10, 'bold'), foreground='#008000')
        self.switch_status_label.pack(side=tk.LEFT, padx=(10, 0))

        # 绑定开关事件
        self.switch_scale.configure(command=self.toggle_auto_accept)

        # 工具入口
        tool_frame = ttk.Frame(left_frame)
        tool_frame.pack(fill=tk.X, pady=(0, 12))

        ttk.Button(tool_frame, text="对局记录查重", command=self.open_match_history_window).pack(fill=tk.X)

        # ===== 右侧：运行日志（占满剩余宽度与高度）=====
        log_frame = ttk.LabelFrame(content_frame, text="运行日志", padding="10", style='Section.TLabelframe')
        log_frame.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        # 创建日志文本框和垂直滚动条
        log_text_frame = ttk.Frame(log_frame)
        log_text_frame.pack(fill=tk.BOTH, expand=True)

        self.log_text = tk.Text(log_text_frame, height=10, state=tk.DISABLED,
                               font=('Microsoft YaHei UI', 9), wrap=tk.WORD)
        log_scrollbar = ttk.Scrollbar(log_text_frame, orient=tk.VERTICAL, command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=log_scrollbar.set)

        log_scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
        self.log_text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

    def auto_start_detection(self):
        """程序启动后自动开始检测"""
        self.switch_var.set(1)
        self.switch_status_label.config(text="已开启", foreground='#008000')
        self.start_listening()

    def toggle_auto_accept(self, value):
        """切换自动接受功能"""
        if int(value) == 1:  # 开启
            self.switch_status_label.config(text="已开启", foreground='#008000')  # 绿色
            self.start_listening()
        else:  # 关闭
            self.switch_status_label.config(text="已关闭", foreground='#cc0000')  # 红色
            self.stop_listening()

    def check_admin(self):
        return True

    def log_message(self, message):
        # 相同消息 10 秒内只记录一次，避免轮询/重连场景重复刷屏
        now = time.time()
        if now - self._log_times.get(message, 0) < 10:
            return
        self._log_times[message] = now

        self.log_text.config(state=tk.NORMAL)
        self.log_text.insert(tk.END, f"[{time.strftime('%H:%M:%S')}] {message}\n")
        self.log_text.see(tk.END)
        self.log_text.config(state=tk.DISABLED)

    def update_status(self, gameflow_status, ready_check_status=None):
        # 根据游戏流程状态和准备状态显示更准确的信息
        if gameflow_status == 'ReadyCheck' and ready_check_status:
            display_status = self.ready_check_mapping.get(ready_check_status, ready_check_status)
        else:
            display_status = self.status_mapping.get(gameflow_status, gameflow_status)

        self.status_label.config(text=display_status)

        # 如果状态是"等待接受"，添加动画效果
        if display_status == '等待接受':
            self.start_animation()
        else:
            self.stop_animation()

    def start_animation(self):
        """开始状态标签的动画效果"""
        self.stop_animation()  # 先停止之前的动画

        def animate():
            current_text = self.status_label.cget("text")
            if current_text.endswith("..."):
                self.status_label.config(text=current_text[:-3])
            else:
                self.status_label.config(text=current_text + ".")
            self.animation_id = self.root.after(500, animate)

        self.animation_id = self.root.after(500, animate)

    def stop_animation(self):
        """停止动画效果"""
        if self.animation_id:
            self.root.after_cancel(self.animation_id)
            self.animation_id = None

    def start_listening(self):
        # 如果已经在运行，则不重复启动
        if self.is_running:
            return

        try:
            self.delay = int(self.delay_var.get())
        except ValueError:
            messagebox.showwarning("输入错误", "延迟时间必须是数字!")
            self.switch_var.set(0)  # 将开关设置为关闭
            self.switch_status_label.config(text="已关闭", foreground='#cc0000')
            return

        if self.delay < 0:
            messagebox.showwarning("输入错误", "延迟时间不能为负数!")
            self.switch_var.set(0)  # 将开关设置为关闭
            self.switch_status_label.config(text="已关闭", foreground='#cc0000')
            return

        self.is_running = True
        self._log_times.clear()  # 重新监听时允许提示消息重新输出

        # 在新线程中运行监听循环
        self.listener_thread = threading.Thread(target=self.listen_loop, daemon=True)
        self.listener_thread.start()

        self.log_message("开始监听匹配...")

    def stop_listening(self):
        self.is_running = False
        self.accept_scheduled = False
        self.gameflow_phase = 'None'
        self.ready_check_state = None
        self.update_status('None')
        self.stop_animation()
        self.log_message("停止监听匹配")
        # 主动关闭 WebSocket 连接，使监听线程尽快退出
        if self.ws_app:
            try:
                self.ws_app.close()
            except Exception:
                pass
        self.ws_app = None

    def listen_loop(self):
        """监听线程：维持与客户端的 WebSocket 连接，实时接收 LCU 事件"""
        if websocket is None:
            self.log_message("缺少 websocket-client 库，无法启动监听! 请执行: uv sync 或 pip install websocket-client")
            return
        if psutil is None:
            self.log_message("缺少 psutil 库，无法启动监听! 请执行: uv sync 或 pip install psutil")
            return

        waiting_logged = False  # 避免“等待客户端启动...”重复刷屏
        while self.is_running:
            try:
                # 每次连接前重新获取凭据（客户端重启会更换端口和token）
                port, token = get_client_info()
                if not port or not token:
                    self.port = self.token = None
                    if not waiting_logged:
                        self.log_message("等待客户端启动...")
                        waiting_logged = True
                    time.sleep(5)
                    continue

                waiting_logged = False
                self.port, self.token = port, token
                self.log_message(f"成功获取客户端信息(端口: {port})，正在建立 WebSocket 连接...")
                self.run_websocket(port, token)  # 阻塞直到连接断开

                if self.is_running:
                    self.log_message("WebSocket 连接断开，尝试重连...")
                    time.sleep(2)
            except Exception as e:
                if self.is_running:  # 只有在运行状态下才记录错误
                    self.log_message(f"监听线程出错: {e}")
                    time.sleep(5)
                else:
                    break

    def run_websocket(self, port, token):
        """建立 WebSocket 连接并阻塞接收事件，直到连接断开"""
        auth_string = f"riot:{token}"
        encoded_auth = base64.b64encode(auth_string.encode('utf-8')).decode('utf-8')

        ws = websocket.WebSocketApp(
            f"wss://127.0.0.1:{port}/",
            header=[f"Authorization: Basic {encoded_auth}"],
            subprotocols=["wamp"],
            on_open=self.on_ws_open,
            on_message=self.on_ws_message,
        )
        self.ws_app = ws

        # ping_interval: 连接失效(如客户端异常退出)时最多约15秒内感知并触发重连
        ws.run_forever(sslopt={"cert_reqs": ssl.CERT_NONE}, ping_interval=10, ping_timeout=5)
        self.ws_app = None

    def on_ws_open(self, ws):
        """连接建立后订阅所有 LCU 事件，并主动查询一次当前状态"""
        if not self.is_running:
            ws.close()
            return
        self.log_message("WebSocket 已连接，开始订阅客户端事件")
        try:
            # [5, "OnJsonApiEvent"] 为 WAMP 订阅指令，订阅所有 LCU 接口事件
            ws.send('[5, "OnJsonApiEvent"]')
        except Exception as e:
            self.log_message(f"订阅事件失败: {e}")
            return
        # WebSocket 只推送变化，连接前已处于的状态需要主动查询同步
        self.root.after(0, self.sync_initial_status)

    def on_ws_message(self, ws, message):
        """解析 WAMP 事件消息并分发到主线程"""
        try:
            msg = json.loads(message)
        except (ValueError, TypeError):
            return
        # 事件格式: [0, "OnJsonApiEvent", {"uri": ..., "eventType": ..., "data": ...}]
        if not (isinstance(msg, list) and len(msg) >= 3 and isinstance(msg[2], dict)):
            return
        payload = msg[2]
        uri = payload.get('uri')
        data = payload.get('data')

        if uri == '/lol-gameflow/v1/gameflow-phase':
            self.root.after(0, self.on_gameflow_phase, data)
        elif uri == '/lol-matchmaking/v1/ready-check' and isinstance(data, dict):
            self.root.after(0, self.on_ready_check_update, data)

    def sync_initial_status(self):
        """连接建立后主动查询一次当前状态（主线程）"""
        if not self.is_running:
            return
        phase = check_game_status(self.port, self.token)
        self.gameflow_phase = phase
        if phase == 'ReadyCheck':
            ready_data = get_ready_check(self.port, self.token)
            if ready_data:
                self.on_ready_check_update(ready_data)
                return
        self.ready_check_state = None
        self.update_status(phase)

    def on_gameflow_phase(self, phase):
        """处理游戏阶段变化事件（主线程）"""
        if phase == self.gameflow_phase:
            return
        self.gameflow_phase = phase
        if phase == 'ReadyCheck':
            self.update_status(phase, self.ready_check_state)
        else:
            self.accept_scheduled = False
            self.ready_check_state = None
            self.update_status(phase)

    def on_ready_check_update(self, data):
        """处理准备确认状态事件（主线程）"""
        state = data.get('state', 'None')
        self.ready_check_state = state
        # gameflow-phase 事件可能晚于 ready-check 事件到达，此时先按等待接受显示
        phase = self.gameflow_phase if self.gameflow_phase != 'None' else 'ReadyCheck'
        self.update_status(phase, state)

        # 自动接受：冷却期10秒防重复，accept_scheduled 防同一局重复调度
        if (self.is_running and state == 'InProgress'
                and not self.accept_scheduled
                and time.time() - self.last_accepted > 10):
            self.log_message(f"检测到匹配，将在 {self.delay} 秒后接受...")
            self.accept_scheduled = True
            self.root.after(max(self.delay, 0) * 1000, self.do_accept)

    def do_accept(self):
        """延迟结束后执行接受匹配（主线程）"""
        self.accept_scheduled = False
        if not self.is_running:
            return
        # 延迟期间对局可能已被取消或接受
        if check_game_status(self.port, self.token) != 'ReadyCheck':
            self.log_message("匹配已取消或已接受，跳过自动接受")
            return
        if accept_match(self.port, self.token):
            self.log_message("成功接受匹配!")
            self.last_accepted = time.time()
        else:
            self.log_message("接受匹配失败!")

    def open_match_history_window(self):
        """打开对局记录查重窗口（客户端未运行时可浏览上次缓存的记录）"""
        win = self.match_history_window
        if win is not None:
            try:
                alive = win.window.winfo_exists()  # 存在性判断必须落在内部 Tk 控件上，包装类本身没有该方法
            except tk.TclError:
                alive = False  # 窗口已关闭销毁
            if alive:
                self._bring_to_front(win.window)
                return
        self.match_history_window = MatchHistoryWindow(self.root, self.port, self.token)

    @staticmethod
    def _bring_to_front(win):
        """Windows 下可靠地把已打开的 Toplevel 前置：
        最小化时先还原（此时 lift 无可见效果）；再以"置顶一瞬间"绕过系统对
        非激活窗口的提升限制，200ms 后取消置顶，不会留下"总在最前"。"""
        try:
            if win.state() == 'iconic':
                win.deiconify()
        except tk.TclError:
            pass
        win.lift()
        win.focus_force()
        try:
            win.attributes('-topmost', True)

            def _cancel_topmost():
                try:
                    win.attributes('-topmost', False)
                except tk.TclError:
                    pass

            win.after(200, _cancel_topmost)
        except tk.TclError:
            pass


class MatchHistoryWindow:
    """对局记录查重窗口：分析近期对局中玩家重复出现的情况"""

    # 获取单局 SUMMARY 的并发请求数
    FETCH_CONCURRENCY = 8

    # 最近一次成功分析结果的本地缓存文件名（存放在程序目录，客户端未运行时供浏览）
    CACHE_FILE = 'match_history_cache.json'

    # 常见队列模式名称映射（queueId -> 显示名），未覆盖的显示"模式{ID}"
    QUEUE_NAMES = {
        400: '匹配', 410: '匹配', 420: '单双排', 430: '匹配', 440: '灵活排',
        450: '大乱斗', 480: '迅捷玩法', 900: 'URF', 1020: '轮换', 1090: '克隆',
        1200: '闪击战', 1300: '云顶', 1400: '终极闪击', 1700: '斗魂竞技场',
    }

    # 队伍 ID -> 阵营名称映射，未覆盖的显示"队伍{ID}"
    SIDE_NAMES = {100: '蓝方', 200: '红方'}

    def __init__(self, master, port, token):
        self.port = port
        self.token = token
        self.closed = False  # 窗口是否已关闭（工作线程据此中止）
        self.fetching = False  # 是否正在分析
        self.event_queue = queue.Queue()  # 工作线程 -> 主线程 的事件队列
        self.cache_path = os.path.join(get_app_data_dir(), self.CACHE_FILE)

        self.window = tk.Toplevel(master)
        self.window.title(f"对局记录查重 {VERSION_INFO.display()}")
        self.window.geometry("900x560")
        try:
            self.window.iconbitmap(get_resource_path("res/zilean_transparent.ico"))
        except Exception:
            pass
        self.window.protocol("WM_DELETE_WINDOW", self.on_close)

        self.build_ui()
        self._poll_queue()  # 启动主线程轮询，处理工作线程的进度/结果
        # 打开后自动开始：客户端在线则拉取最新数据，离线则载入上次缓存
        self.window.after(300, self.auto_start)

    def build_ui(self):
        main_frame = ttk.Frame(self.window, padding="10")
        main_frame.pack(fill=tk.BOTH, expand=True)

        # 分析设置
        setting_frame = ttk.Frame(main_frame)
        setting_frame.pack(fill=tk.X, pady=(0, 8))

        ttk.Label(setting_frame, text="分析局数:").pack(side=tk.LEFT)
        self.count_var = tk.StringVar(value="20")
        self.count_spin = ttk.Spinbox(setting_frame, from_=5, to=50, increment=5,
                                      textvariable=self.count_var, width=6)
        self.count_spin.pack(side=tk.LEFT, padx=(5, 15))

        self.analyze_button = ttk.Button(setting_frame, text="开始分析", command=self.start_analysis)
        self.analyze_button.pack(side=tk.LEFT)

        self.progress_var = tk.StringVar(value="")
        ttk.Label(setting_frame, textvariable=self.progress_var,
                  foreground='#666666').pack(side=tk.LEFT, padx=(15, 0))

        # 汇总信息
        self.summary_var = tk.StringVar(value="")
        ttk.Label(main_frame, textvariable=self.summary_var,
                  font=('Microsoft YaHei UI', 10, 'bold'), foreground='#333333').pack(anchor=tk.W, pady=(0, 8))

        # 结果表格
        tree_frame = ttk.Frame(main_frame)
        tree_frame.pack(fill=tk.BOTH, expand=True)

        # 树形表格：顶层每行一局（双击展开双方玩家子行），#0 为层级列（自动缩进）
        columns = ('champion', 'result', 'count', 'ally', 'enemy', 'kda', 'score')
        self.tree = ttk.Treeview(tree_frame, columns=columns, show='tree headings')
        self.tree.heading('#0', text='对局 / 玩家', anchor=tk.W)
        self.tree.heading('champion', text='英雄')
        self.tree.heading('result', text='胜负')
        self.tree.heading('count', text='出现次数')
        self.tree.heading('ally', text='同队')
        self.tree.heading('enemy', text='对面')
        self.tree.heading('kda', text='KDA')
        self.tree.heading('score', text='评分')
        self.tree.column('#0', width=220, anchor=tk.W)
        self.tree.column('champion', width=140, anchor=tk.CENTER)
        self.tree.column('result', width=70, anchor=tk.CENTER)
        self.tree.column('count', width=70, anchor=tk.CENTER)
        self.tree.column('ally', width=55, anchor=tk.CENTER)
        self.tree.column('enemy', width=55, anchor=tk.CENTER)
        self.tree.column('kda', width=90, anchor=tk.CENTER)
        self.tree.column('score', width=95, anchor=tk.CENTER)

        ysb = ttk.Scrollbar(tree_frame, orient=tk.VERTICAL, command=self.tree.yview)
        xsb = ttk.Scrollbar(tree_frame, orient=tk.HORIZONTAL, command=self.tree.xview)
        self.tree.configure(yscrollcommand=ysb.set, xscrollcommand=xsb.set)
        self.tree.grid(row=0, column=0, sticky='nsew')
        ysb.grid(row=0, column=1, sticky='ns')
        xsb.grid(row=1, column=0, sticky='ew')
        tree_frame.rowconfigure(0, weight=1)
        tree_frame.columnconfigure(0, weight=1)

        # 行配色：对局胜负绿/红（重开为灰色），重复出现的玩家黄色高亮，队伍分隔行灰色
        self.tree.tag_configure('win', background='#d4edda')
        self.tree.tag_configure('lose', background='#f8d7da')
        self.tree.tag_configure('remake', background='#e2e3e5')
        self.tree.tag_configure('dup', background='#fff3cd')
        self.tree.tag_configure('mvp', foreground='#b8860b')
        self.tree.tag_configure('team', background='#e9ecef', foreground='#666666')

        # 双击展开/收起对局行（显示双方玩家子行）
        self.tree.bind('<Double-1>', self._on_double_click)

        # 说明
        ttk.Label(main_frame,
                  text="说明: 数据来自官方战绩服务（League Edge），每行为一局（绿色=胜利，红色=失败，灰色=重开），"
                       "双击展开双方玩家；子行统计该玩家在分析范围内的出现次数（黄色行即重复出现的玩家）；"
                       "评分采用 winer 对照 WeGame 校准的权重（经济/存活/击杀/助攻/伤害/承伤/补刀/视野等与"
                       "全场人均对比）并按实测 WeGame 刻度标定，MVP/SVP 即胜败双方各自最高分，非官方评分。",
                  foreground='#888888', wraplength=860).pack(anchor=tk.W, pady=(6, 0))

    def start_analysis(self):
        if self.fetching or self.closed:
            return
        if not self.port or not self.token:
            # 客户端可能在窗口打开之后才启动，点击分析时重新探测一次
            port, token = get_client_info()
            if port and token:
                self.port, self.token = port, token
        if not self.port or not self.token:
            messagebox.showwarning("提示", "尚未获取到客户端信息，请确保英雄联盟客户端正在运行!", parent=self.window)
            return
        try:
            count = int(self.count_var.get())
        except ValueError:
            messagebox.showwarning("输入错误", "分析局数必须是数字!", parent=self.window)
            return
        count = max(5, min(50, count))

        self.fetching = True
        self.analyze_button.config(state=tk.DISABLED)
        self.count_spin.config(state=tk.DISABLED)
        self.summary_var.set("")
        self.tree.delete(*self.tree.get_children())
        self.event_queue.put(('progress', "正在获取召唤师信息..."))

        # 在后台线程中执行网络请求，避免卡住界面
        threading.Thread(target=self.analysis_worker, args=(count,), daemon=True).start()

    def auto_start(self):
        """打开窗口后自动开始：探测到客户端则分析最新对局，否则载入上次缓存"""
        port, token = get_client_info()  # 窗口可能先于客户端启动，在线状态以打开时探测为准
        if port and token:
            self.port, self.token = port, token
        if self.port and self.token:
            self.start_analysis()
        else:
            self.load_cache()

    def load_cache(self):
        """客户端未运行时，载入上次成功分析的对局缓存"""
        if self.fetching or self.closed:
            return
        self.fetching = True
        self.analyze_button.config(state=tk.DISABLED)
        self.count_spin.config(state=tk.DISABLED)
        self.summary_var.set("")
        self.tree.delete(*self.tree.get_children())
        self.progress_var.set("正在读取本地缓存...")
        threading.Thread(target=self.cache_worker, daemon=True).start()

    def cache_worker(self):
        """后台线程：读取缓存，用与在线分析相同的解析路径渲染（无缓存时仅提示，不弹窗）"""
        try:
            cache = load_match_cache(self.cache_path)
            if not cache:
                self.event_queue.put(('progress', f"客户端未运行，且程序目录缺少 {self.CACHE_FILE}；启动游戏后点击「开始分析」"))
                return
            players, parsed, games = self.build_analysis(
                cache['matches'], cache['my_puuid'], cache['champion_names'])
            self.event_queue.put(('render', (players, parsed, games)))
            when = (time.strftime('%m-%d %H:%M', time.localtime(cache['fetched_at']))
                    if cache['fetched_at'] else '?')
            self.event_queue.put(('progress', f"已载入缓存（{when} 分析，启动客户端后可刷新）"))
        finally:
            self.event_queue.put(('finished', None))

    def analysis_worker(self, count):
        """后台线程：通过 League Edge 逐局获取对局名单并统计玩家重复情况（结果经事件队列交主线程渲染）"""
        try:
            # 1. 当前召唤师信息（用于识别并排除"自己"）
            status, me = lcu_request(self.port, self.token, 'GET', '/lol-summoner/v1/current-summoner')
            if status != 200 or not isinstance(me, dict) or not me.get('puuid'):
                self.event_queue.put(('error', "无法获取当前召唤师信息，请确保客户端正在运行并已登录"))
                return
            my_puuid = me['puuid']

            # 2. 英雄中文名映射（取不到不影响分析，英雄列回退显示英文名）
            champion_names = load_champion_names(self.port, self.token)

            # 3. 战绩服务凭据与地址：
            #    腾讯超级服的逐局名单不在 LCU 接口内（详情接口均 404），客户端通过
            #    League Edge 服务（match-history-query）获取，认证使用 entitlements accessToken
            status, ent = lcu_request(self.port, self.token, 'GET', '/entitlements/v1/token')
            access_token = ent.get('accessToken') if isinstance(ent, dict) else None
            if status != 200 or not access_token:
                self.event_queue.put(('error', f"无法获取战绩服务凭据 (HTTP {status})"))
                return
            status, config = lcu_request(self.port, self.token, 'GET',
                                         '/lol-client-config/v3/client-config/lol', timeout=10)
            hosts = find_dict_key_values(config, 'league_edge') if isinstance(config, dict) else []
            edge_host = None
            for item in hosts:
                if isinstance(item, dict) and item.get('url'):
                    edge_host = item['url']
                    break
            if not edge_host:
                self.event_queue.put(('error', "无法从客户端配置中获取战绩服务地址"))
                return

            # 4. 对局列表（返回 HN1_xxx 格式的 matchId 数组，实时、含最新对局）
            status, match_ids = edge_request(
                edge_host, access_token, 'GET',
                f'/match-history-query/v1/products/lol/player/{my_puuid}'
                f'?startIndex=0&count={count}&tagsQueryType=AND')
            if status != 200 or not isinstance(match_ids, list):
                self.event_queue.put(('error', f"无法获取对局列表 (HTTP {status})"))
                return

            # 5. 并发获取每局 SUMMARY（完整记分板：全员 puuid/名字/队伍/英雄）
            total = len(match_ids)
            details = [None] * total
            executor = ThreadPoolExecutor(max_workers=self.FETCH_CONCURRENCY)
            try:
                futures = {
                    executor.submit(edge_request, edge_host, access_token, 'GET',
                                    f'/match-history-query/v1/products/lol/{match_id}/SUMMARY'): idx
                    for idx, match_id in enumerate(match_ids)
                }
                done = 0
                for future in as_completed(futures):
                    if self.closed:
                        return
                    done += 1
                    self.event_queue.put(('progress', f"正在获取对局 {done}/{total} ..."))
                    details[futures[future]] = future.result()
            finally:
                # 窗口提前关闭时取消尚未开始的请求，不等待在途请求
                executor.shutdown(wait=False, cancel_futures=True)

            # 按列表顺序收集成功的原始数据，保证"出现的局"时间顺序稳定
            matches = []
            for result in details:
                status, detail = result if result else (None, None)
                if status != 200 or not isinstance(detail, dict):
                    continue  # 单局失败不影响整体分析
                match = detail.get('json')
                if isinstance(match, dict):
                    matches.append(match)

            if matches:
                # 缓存最近一次成功拉取的原始数据，供客户端未运行时浏览
                save_match_cache(self.cache_path, my_puuid, champion_names, matches)

            self.event_queue.put(('render', self.build_analysis(matches, my_puuid, champion_names)))
        finally:
            self.event_queue.put(('finished', None))

    @classmethod
    def build_analysis(cls, matches, my_puuid, champion_names):
        """解析 SUMMARY 原始数据，统计玩家重复情况（纯计算，在线分析与缓存浏览共用同一条路径）

        返回 (players, parsed, games)：players 为跨局聚合统计，parsed 为解析局数，
        games 为逐局信息（最新在前），供对局列表渲染。
        """
        players = {}
        games = []
        for match in matches:
            # 本局的时间与模式
            created = match.get('gameCreation')
            if created and created > 10 ** 12:  # 毫秒时间戳转秒
                created /= 1000.0
            when = time.strftime('%m-%d %H:%M', time.localtime(created)) if created else '?'
            mode = cls.QUEUE_NAMES.get(match.get('queueId'), f"模式{match.get('queueId')}")
            game_label = f"{mode} {when}"

            # 第一遍：先定位"自己"所在队伍与胜负（自己在列表中的位置不固定）
            participants = [p for p in match.get('participants') or [] if isinstance(p, dict)]
            my_team = None
            my_win = None
            for participant in participants:
                if my_puuid and participant.get('puuid') == my_puuid:
                    my_team = participant.get('teamId')
                    # 本局胜负取自己的结果（extract_win 防御式解析，失败/未知单独标注）
                    my_win = extract_win(participant, match)
                    break
            # 重开局（early surrender/IGNB）不区分胜负，win 字段不可信，显示"重开"
            is_remake = detect_remake(match)
            if is_remake:
                my_win = None
                game_result = '重开'
            else:
                game_result = '胜利' if my_win else ('失败' if my_win is False else '未知')

            # 第二遍：构建逐局名单（含自己）并统计其他玩家（含队友与对手）
            match_scores = compute_match_scores(match, participants)  # 与 participants 等长，重开局为 None
            game_players = []
            for index, participant in enumerate(participants):
                puuid = participant.get('puuid')
                team_id = participant.get('teamId')
                is_me = bool(my_puuid and puuid == my_puuid)

                # 以 puuid 优先作为唯一标识，缺失时退回 summonerId / 名字
                key = puuid or participant.get('summonerId') or participant.get('riotIdGameName')
                # 显示名与游戏内一致（riotIdGameName），此版本 summonerName 为空
                name = participant.get('riotIdGameName') or participant.get('summonerName') or ''
                if not name:
                    name = str(key) if key is not None else '?'
                is_ally = (my_team is not None and team_id is not None and team_id == my_team)
                is_enemy = (my_team is not None and team_id is not None and team_id != my_team)

                entry = match_scores[index] if index < len(match_scores) else None
                game_players.append({
                    'key': key, 'name': name, 'team_id': team_id, 'is_me': is_me,
                    'is_ally': is_ally, 'is_enemy': is_enemy,
                    'champion': extract_champion(participant, champion_names),
                    'win': extract_win(participant, match),
                    'kda': extract_kda(participant),
                    'score': entry['score'] if entry else None,
                    'badge': entry['badge'] if entry else '',
                })

                # 自己不计入查重聚合；key 缺失的异常记录也无法跨局聚合
                if is_me or key is None:
                    continue
                stat = players.setdefault(key, {
                    'name': name, 'count': 0, 'ally': 0, 'enemy': 0, 'games': []
                })
                stat['count'] += 1
                if is_ally:
                    stat['ally'] += 1
                elif is_enemy:
                    stat['enemy'] += 1
                stat['games'].append(game_label)

            games.append({
                'mode': mode, 'when': when, 'label': game_label,
                'result': game_result, 'my_win': my_win, 'my_team': my_team,
                'is_remake': is_remake, 'players': game_players,
            })
        return players, len(matches), games

    def _poll_queue(self):
        """主线程轮询事件队列，保证所有 Tk 操作都在主线程执行"""
        if self.closed:
            return
        try:
            while True:
                kind, payload = self.event_queue.get_nowait()
                if kind == 'progress':
                    self.progress_var.set(payload)
                elif kind == 'render':
                    self.render_result(*payload)
                elif kind == 'error':
                    self._show_error(payload)
                elif kind == 'finished':
                    self.analysis_finished()
        except queue.Empty:
            pass
        if not self.closed:
            self.window.after(100, self._poll_queue)

    def render_result(self, players, parsed, games):
        """渲染逐局列表（主线程）：顶层每行一局，双击展开双方玩家子行"""
        win_count = sum(1 for g in games if g['my_win'] is True)
        lose_count = sum(1 for g in games if g['my_win'] is False)
        remake_count = sum(1 for g in games if g.get('is_remake'))
        dup_count = sum(1 for s in players.values() if s['count'] > 1)
        summary = f"共分析 {parsed} 局 | 我的战绩 {win_count}胜{lose_count}负"
        if remake_count:
            summary += f"（重开 {remake_count} 场不计）"
        summary += f" | 遇到 {len(players)} 位玩家 | {dup_count} 位重复出现"
        self.summary_var.set(summary)

        self.tree.delete(*self.tree.get_children())
        for game in games:
            # 本局遇到的重复玩家数（在分析范围内出现次数 > 1 且非自己）
            dup_in_game = sum(1 for p in game['players']
                              if not p['is_me'] and p['key'] in players
                              and players[p['key']]['count'] > 1)
            if game.get('is_remake'):
                game_tags = ('remake',)
            elif game['my_win'] is True:
                game_tags = ('win',)
            elif game['my_win'] is False:
                game_tags = ('lose',)
            else:
                game_tags = ()
            own = next((p for p in game['players'] if p['is_me']), None)
            game_item = self.tree.insert('', tk.END, text=game['label'], open=False,
                                         values=(own['champion'] if own else '',
                                                 game['result'],
                                                 f"重复 {dup_in_game}" if dup_in_game else '',
                                                 '', '', '',
                                                 format_score_text(own['score'], own['badge']) if own else ''),
                                         tags=game_tags)
            self._insert_game_players(game_item, game, players)

        self._set_progress("分析完成" if parsed else "没有可分析的对局记录")

    @classmethod
    def _side_name(cls, team_id):
        """队伍的阵营显示名（蓝方/红方），未知队伍显示"队伍{ID}"，无队伍信息返回空"""
        if team_id is None:
            return ''
        return cls.SIDE_NAMES.get(team_id, f"队伍{team_id}")

    @classmethod
    def _divider_label(cls, my_team, enemy_team):
        """两组玩家之间唯一分隔行的文本：▲ 指向上方的己方组，▼ 指向下方的敌方组"""
        my_side = cls._side_name(my_team)
        enemy_side = cls._side_name(enemy_team)
        left = "▲ 己方" + (f" {my_side}" if my_side else '')
        right = "▼ 敌方" + (f" {enemy_side}" if enemy_side else '')
        return f"{left}\u3000\u3000\u3000\u3000{right}"

    def _insert_player_row(self, game_item, game, p, players):
        """插入一名玩家的子行（主线程）"""
        stat = players.get(p['key']) if p['key'] else None
        # 出现次数/同队/对面为该玩家在分析范围内的聚合数据；自己不计入
        count = stat['count'] if stat else ''
        ally = stat['ally'] if stat else ''
        enemy = stat['enemy'] if stat else ''
        display_name = p['name'] + ('（我）' if p['is_me'] else '')
        # 重开局全员显示"重开"；否则按该玩家本局胜负着色
        result = '重开' if game.get('is_remake') else \
            ('胜利' if p['win'] else ('失败' if p['win'] is False else ''))
        tags = ()
        if stat and stat['count'] > 1:
            tags += ('dup',)
        if p['badge']:
            tags += ('mvp',)  # MVP/SVP 行金色标注（列内也带文字）
        self.tree.insert(game_item, tk.END, text=display_name, open=False,
                         values=(p['champion'], result, count, ally, enemy, p['kda'] or '',
                                 format_score_text(p['score'], p['badge'])),
                         tags=tags)

    def _insert_game_players(self, game_item, game, players):
        """在对局行下插入双方玩家子行：己方在上、分隔行居中、敌方在下（主线程）"""
        allies = [p for p in game['players'] if p['is_me'] or p['is_ally']]
        enemies = [p for p in game['players'] if not p['is_me'] and not p['is_ally']]
        enemy_team = next((p['team_id'] for p in enemies if p['team_id'] is not None), None)

        for p in allies:
            self._insert_player_row(game_item, game, p, players)
        # 分隔行夹在两组之间：▲ 指向上方的己方组，▼ 指向下方的敌方组
        self.tree.insert(game_item, tk.END, text=self._divider_label(game.get('my_team'), enemy_team),
                         open=False, tags=('team',))
        for p in enemies:
            self._insert_player_row(game_item, game, p, players)

    def _on_double_click(self, event):
        """双击有子行的对局行时展开/收起；玩家子行与分隔行无子行，双击无动作"""
        item = self.tree.identify_row(event.y)
        if item and self.tree.get_children(item):
            self.tree.item(item, open=not self.tree.item(item, 'open'))
        return 'break'

    def analysis_finished(self):
        self.fetching = False
        self.analyze_button.config(state=tk.NORMAL)
        self.count_spin.config(state=tk.NORMAL)

    def on_close(self):
        self.closed = True
        self.window.destroy()

    def _set_progress(self, text):
        self.progress_var.set(text)

    def _show_error(self, message):
        self._set_progress(message)
        messagebox.showwarning("分析失败", message, parent=self.window)


def main():
    print(f"[版本] {VERSION_INFO}")
    root = tk.Tk()
    app = LolAutoAcceptGUI(root)
    root.mainloop()

if __name__ == "__main__":
    main()
