import subprocess
import re
import base64
import json
import queue
import time
import urllib.request
import urllib.error
import urllib.parse
import ssl
import sys
import os
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
import tkinter as tk
from tkinter import ttk, messagebox

try:
    import psutil
except ImportError:
    psutil = None

try:
    import websocket
except ImportError:
    websocket = None

try:
    import webview  # pywebview：QQ 扫码登录的嵌入浏览器（Windows 走 WebView2）
except ImportError:
    webview = None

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

def _score_norm(value, cap):
    """把指标归一化到 0~1（软上限封顶），异常值记 0"""
    return min(_score_num(value) / cap, 1.0)

def compute_match_scores(match, participants):
    """按 SUMMARY 全量统计近似计算每名玩家评分，并评定 MVP/SVP（胜败双方各自最高分）。

    WeGame 原始评分（game_score/is_mvp/is_svp）只随 WeGame/掌盟登录态下发，独立工具
    拿不到（掌盟公开接口实测返回 1001），故按社区共识口径本地近似：KDA/参团率/输出
    占比/承伤占比/视野/补刀/经济占比加权，叠加胜负、一血与多杀加成。数值为工具自算，
    仅供快速判断“谁是这局的关键玩家”，与客户端弹窗评分可能不一致。
    返回与 participants 等长的列表，元素为 {'score': float, 'badge': 'MVP'|'SVP'|''}；
    重开局不评分（与客户端一致），元素为 None。
    """
    n = len(participants)
    if n == 0 or detect_remake(match):
        return [None] * n

    # 时长（秒）：match.gameDuration → 参与者 timePlayed 最大值；毫秒归一化
    duration = match.get('gameDuration')
    if isinstance(duration, bool) or not isinstance(duration, (int, float)) or duration <= 0:
        times = [_score_num(p.get('timePlayed')) for p in participants]
        duration = max(times) if times else 0
    if duration > 10 ** 5:  # 毫秒归一化为秒
        duration /= 1000.0
    minutes = max(duration / 60.0, 1.0)

    # 各队聚合：总击杀（参团率分母）与输出/承伤/经济总量（占比分母）
    teams = {}
    for p in participants:
        agg = teams.setdefault(p.get('teamId'), {'kills': 0, 'dmg': 0, 'taken': 0, 'gold': 0})
        agg['kills'] += _score_num(p.get('kills'))
        agg['dmg'] += _score_num(p.get('totalDamageDealtToChampions'))
        agg['taken'] += _score_num(p.get('totalDamageTaken'))
        agg['gold'] += _score_num(p.get('goldEarned'))

    raw = []
    for p in participants:
        kills = _score_num(p.get('kills'))
        deaths = _score_num(p.get('deaths'))
        assists = _score_num(p.get('assists'))
        agg = teams.get(p.get('teamId'), {'kills': 0, 'dmg': 0, 'taken': 0, 'gold': 0})
        cs = _score_num(p.get('totalMinionsKilled')) + _score_num(p.get('neutralMinionsKilled'))
        base = (0.25 * _score_norm((kills + assists) / max(deaths, 1), 6.0)          # KDA
                + 0.16 * _score_norm((kills + assists) / max(agg['kills'], 1), 0.80)  # 参团率
                + 0.21 * _score_norm(_score_num(p.get('totalDamageDealtToChampions')),
                                     max(agg['dmg'], 1) * 0.33)                      # 输出占比
                + 0.08 * _score_norm(_score_num(p.get('totalDamageTaken')),
                                     max(agg['taken'], 1) * 0.36)                    # 承伤占比
                + 0.10 * _score_norm(_score_num(p.get('visionScore')) / minutes, 1.6)  # 视野/分
                + 0.12 * _score_norm(cs / minutes, 9.5)                             # 补刀/分
                + 0.08 * _score_norm(_score_num(p.get('goldEarned')),
                                     max(agg['gold'], 1) * 0.30))                   # 经济占比
        bonus = 0.3 if extract_win(p, match) else 0.0                               # 胜负加成
        if p.get('firstBloodKill'):
            bonus += 0.2                                                            # 一血
        bonus += (0.15 * _score_num(p.get('doubleKills')) + 0.4 * _score_num(p.get('tripleKills'))
                  + 0.7 * _score_num(p.get('quadraKills')) + 1.0 * _score_num(p.get('pentaKills')))
        raw.append(round(5.6 + (base * 10 - 5.6) * 1.35 + bonus, 1))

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

# ============ QQ 扫码登录（获取掌盟真分 Cookie）与掌盟真分接口 ============
# WeGame/掌盟官方评分（game_score/is_mvp/is_svp）需要 QQ 侧登录态；独立请求实测统一
# 返回 1001。此处通过 pywebview 弹出嵌入浏览器登录 lol.qq.com（手机 QQ 扫码），
# 捕获 QQ 侧 cookie 存入 mlol_cookie.txt，之后对局记录分析即可调掌盟接口拿真分。
QQ_LOGIN_TIMEOUT_SECONDS = 300  # 扫码等待超时
QQ_LOGIN_POLL_SECONDS = 2
LOGIN_COOKIE_MARKERS = ('p_skey', 'skey')  # 出现即认为已登录（未登录时实测不存在）
MLOL_DETAIL_URL = 'https://mlol.qt.qq.com/go/battle_info/get_battle_detail_h5'
MLOL_AREA_MAX = 40  # area_id 扫描上限（电信+网通+全网络大区总数约 30 余个）

def get_app_dir():
    """可写数据目录：打包后为 exe 所在目录，开发时为源码目录。

    注意不能用 get_resource_path（onefile 下指向解包临时目录，不可写）。"""
    if getattr(sys, 'frozen', False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))

def get_cookie_path():
    """掌盟真分 QQ Cookie 存放路径（等同登录凭据，已加入 .gitignore）"""
    return os.path.join(get_app_dir(), 'mlol_cookie.txt')

def load_qq_cookie():
    try:
        with open(get_cookie_path(), 'r', encoding='utf-8') as f:
            return f.read().strip() or None
    except OSError:
        return None

def _cookies_to_dict(simple_cookies):
    """pywebview window.get_cookies() 返回 List[SimpleCookie]，拍平为 {name: value}"""
    result = {}
    for cookie in simple_cookies or []:
        try:
            for name, morsel in cookie.items():
                if morsel.value is not None:
                    result[name] = morsel.value
        except Exception:
            continue
    return result

def run_qq_cookie_login():
    """弹出嵌入浏览器登录 lol.qq.com（手机 QQ 扫码），捕获 QQ 侧登录 Cookie 写入文件。

    以独立子进程运行（main() 检测 --qq-login），避免 pywebview 事件循环混入 Tk 主线程；
    窗口存活期间读 cookie（窗口销毁后 get_cookies 会失败）。成功保存后自动关窗，
    未登录/超时/用户提前关闭则不写文件，由主程序提示。
    """
    if webview is None:
        print("缺少 pywebview 库，无法打开登录窗口! 请执行: uv sync 或 pip install pywebview")
        return
    try:
        sys.stdout.reconfigure(line_buffering=True)  # stdout 指向主程序日志文件时是块缓冲，改行缓冲保证实时可见
    except Exception:
        pass
    # 说明：lol.qq.com 官网登录已改版为 QQ 互联 openid/access_token 流程，不再下发经典
    # skey/p_skey（2026-11 实测，掌盟接口不认 token 型 Cookie，返回 1001）。改走 ptlogin
    # 经典扫码页（QZone appid），手机 QQ 扫码后由 ssl.ptlogin2.qq.com 下发 .qq.com 域的
    # skey/uin 通用票据——QT 系接口（mlol.qt.qq.com）的传统验证凭据。
    window = webview.create_window(
        'QQ 扫码登录（获取掌盟真分凭据）',
        'https://xui.ptlogin2.qq.com/cgi-bin/xlogin?appid=549000912'
        '&daid=5&style=11&low_style=2&s_url=https%3A%2F%2Fqzone.qq.com%2F',
        width=1000, height=720)

    def capture_merged():
        """合并抓取：pywebview 的 get_cookies 按“当前页面 URL”向 WebView2 查询，
        QQ 登录 Cookie 可能落在任一 qq.com 子域视角，故依次导航到三个域各抓一次。
        Cookie 值后续由本程序拼进请求头，服务端不关心其原始归属域。"""
        merged = {}
        for label, url in (('ptlogin2', None),
                           ('qt.qq.com', 'https://qt.qq.com/'),
                           ('qzone.qq.com', 'https://qzone.qq.com/'),
                           ('lol.qq.com', 'https://lol.qq.com/')):
            try:
                if url is not None:
                    window.load_url(url)
                    time.sleep(3)  # 等跳转与 set-cookie 完成
                names = _cookies_to_dict(window.get_cookies())
                merged.update(names)
                print(f"{label} 视角捕获 {len(names)} 项")
            except Exception as e:
                print(f"{label} 视角 Cookie 读取失败: {e!r}")
        return merged

    def poll():
        deadline = time.time() + QQ_LOGIN_TIMEOUT_SECONDS
        logged_in = False
        closed = {'flag': False}
        window.events.closed += lambda *a: closed.update(flag=True)
        last_err = last_count = None
        print("开始监控登录 Cookie（每 2 秒轮询，5 分钟超时）...")
        while time.time() < deadline:
            if closed['flag']:
                return  # 用户已关窗，主程序会提示未获取
            try:
                names = _cookies_to_dict(window.get_cookies())
            except Exception as e:
                if closed['flag']:
                    return
                err = repr(e)
                if err != last_err:  # 同一错误只打印一次，避免刷屏
                    print(f"读取 Cookie 出错（将继续重试）: {err}")
                    last_err = err
                time.sleep(QQ_LOGIN_POLL_SECONDS)
                continue
            prev = last_count
            if len(names) != prev:
                print(f"当前可见 Cookie {len(names)} 项: {', '.join(sorted(names))}")
                last_count = len(names)
            if any(name in names for name in LOGIN_COOKIE_MARKERS):
                logged_in = True
                break
            if prev is not None and len(names) - prev >= 5:
                # 兜底：登录标记可能因 WebView2 按 URL 过滤而不可见，登录瞬间 Cookie 数量会骤增；
                # 误触发无害——最多存一份缺 skey 的 Cookie，后续调掌盟接口会以 1001 明确反馈。
                print(f"未见到登录标记，但 Cookie 数量骤增（{prev}→{len(names)}），按已登录处理")
                logged_in = True
                break
            time.sleep(QQ_LOGIN_POLL_SECONDS)
        if not logged_in:
            try:
                window.destroy()
            except Exception:
                pass
            print("等待扫码超时（5 分钟），未保存 Cookie")
            return
        merged = capture_merged()
        missing = [m for m in LOGIN_COOKIE_MARKERS if m not in merged]
        if missing:
            print(f"警告：未捕获到 {'/'.join(missing)}，掌盟接口可能返回 1001（登录态失效）")
        if not merged:
            print("登录成功但未能捕获任何 Cookie，请改用手动粘贴方式")
            try:
                window.destroy()
            except Exception:
                pass
            return
        with open(get_cookie_path(), 'w', encoding='utf-8') as f:
            f.write('; '.join(f'{k}={v}' for k, v in sorted(merged.items())))
        try:
            window.destroy()
        except Exception:
            pass
        print(f"Cookie 已保存（{len(merged)} 项），对局记录分析将使用掌盟真分")

    webview.start(poll)  # poll 为闭包，window 无需传参；pywebview 会把 start 的额外实参转发给目标函数

def mlol_fetch_detail(cookie, area_id, game_id, start_time):
    """调用掌盟对局详情接口，返回 (result_code, info)。

    info 为 payload['data']['info']（含 match.my_team/opponent_team、win 等），
    result_code 为业务码：0 成功；1001 登录态失效；其它为数据缺失/风控等。"""
    try:
        data = urllib.parse.urlencode({
            'uuid': '', 'area_id': str(area_id), 'game_id': str(game_id),
            'start_time': str(start_time or ''),
        }).encode()
        request = urllib.request.Request(MLOL_DETAIL_URL, data=data)
        request.add_header('Content-Type', 'application/x-www-form-urlencoded')
        request.add_header('Cookie', cookie)
        request.add_header('Referer', 'https://lol.qq.com/cp/gamedetail/index.html')
        request.add_header('User-Agent', 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) '
                                         'AppleWebKit/537.36 (KHTML, like Gecko) Chrome/108.0.0.0 Safari/537.36')
        with urllib.request.urlopen(request, timeout=15) as response:
            payload = json.loads(response.read().decode('utf-8'))
        info = (payload.get('data') or {}).get('info') if isinstance(payload, dict) else None
        result = payload.get('result') if isinstance(payload, dict) else None
        return result, (info if isinstance(info, dict) else None)
    except (ValueError, OSError, KeyError) as e:
        return f'网络错误: {e}', None

def mlol_parse_players(info):
    """从掌盟详情 info 提取每名玩家的官方评分/MVP/SVP，返回 (by_puuid, by_name) 两个映射。

    值为 (score, badge)；掌盟 game_score 与显示分同样相差 10000 倍。"""
    match = info.get('match') if isinstance(info, dict) else None
    players = []
    if isinstance(match, dict):
        players = [p for p in (match.get('my_team') or []) + (match.get('opponent_team') or [])
                   if isinstance(p, dict)]
    by_puuid, by_name = {}, {}
    for p in players:
        raw = p.get('game_score')
        score = None
        if isinstance(raw, (int, float)) and not isinstance(raw, bool):
            score = round(raw / 10000.0, 1)
        elif raw:
            try:
                score = round(float(raw) / 10000.0, 1)
            except (TypeError, ValueError):
                score = None
        if p.get('is_mvp'):
            badge = 'MVP'
        elif p.get('is_svp'):
            badge = 'SVP'
        else:
            badge = ''
        entry = (score, badge)
        puuid = p.get('puuid') or p.get('uuid')
        if puuid:
            by_puuid[str(puuid)] = entry
        name = p.get('name')
        if name:
            by_name[str(name)] = entry
    return by_puuid, by_name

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


class LolAutoAcceptGUI:
    def __init__(self, root):
        self.root = root
        self.root.title("LOL 自动接受匹配")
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
        self._qq_login_thread = None  # QQ 扫码登录子进程等待线程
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
        self.style.configure('Title.TLabel', font=('Arial', 16, 'bold'), foreground='#333333')
        self.style.configure('Status.TLabel', font=('Arial', 12, 'bold'), foreground='#333333')
        self.style.configure('Section.TLabelframe', font=('Arial', 10, 'bold'))
        self.style.configure('Custom.TEntry', font=('Arial', 10))
        self.style.configure('Switch.TLabel', font=('Arial', 10, 'bold'))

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

        ttk.Label(delay_inner_frame, text="延迟(秒):", font=('Arial', 10)).pack(side=tk.LEFT)

        self.delay_var = tk.StringVar(value="5")
        self.delay_entry = ttk.Entry(delay_inner_frame, textvariable=self.delay_var, width=10,
                                    font=('Arial', 10))
        self.delay_entry.pack(side=tk.LEFT, padx=(10, 0))

        ttk.Label(delay_frame, text="(检测到匹配后延迟多少秒接受)",
                  font=('Arial', 9), foreground='#888888').pack(anchor=tk.W, pady=(4, 0))

        # 开关控制框架
        switch_frame = ttk.LabelFrame(left_frame, text="自动接受匹配", padding="15", style='Section.TLabelframe')
        switch_frame.pack(fill=tk.X, pady=(0, 12))

        switch_inner_frame = ttk.Frame(switch_frame)
        switch_inner_frame.pack(fill=tk.X)

        ttk.Label(switch_inner_frame, text="关闭", font=('Arial', 10)).pack(side=tk.LEFT)

        # 开关滑块 (0=关闭, 1=开启)
        self.switch_var = tk.IntVar(value=1)  # 默认设置为开启
        self.switch_scale = tk.Scale(switch_inner_frame, from_=0, to=1, orient=tk.HORIZONTAL,
                                    variable=self.switch_var, length=100,
                                    highlightthickness=0, showvalue=0,
                                    troughcolor='#cccccc', bg='#f0f0f0',
                                    activebackground='#0078d7', relief='flat')
        self.switch_scale.pack(side=tk.LEFT, padx=10)

        ttk.Label(switch_inner_frame, text="开启", font=('Arial', 10)).pack(side=tk.LEFT)

        self.switch_status_label = ttk.Label(switch_inner_frame, text="已开启",
                                            font=('Arial', 10, 'bold'), foreground='#008000')
        self.switch_status_label.pack(side=tk.LEFT, padx=(10, 0))

        # 绑定开关事件
        self.switch_scale.configure(command=self.toggle_auto_accept)

        # 工具入口
        tool_frame = ttk.Frame(left_frame)
        tool_frame.pack(fill=tk.X, pady=(0, 12))

        ttk.Button(tool_frame, text="对局记录查重", command=self.open_match_history_window).pack(fill=tk.X)
        ttk.Button(tool_frame, text="QQ 扫码获取真分 Cookie",
                   command=self.start_qq_cookie_login).pack(fill=tk.X, pady=(6, 0))

        # ===== 右侧：运行日志（占满剩余宽度与高度）=====
        log_frame = ttk.LabelFrame(content_frame, text="运行日志", padding="10", style='Section.TLabelframe')
        log_frame.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        # 创建日志文本框和垂直滚动条
        log_text_frame = ttk.Frame(log_frame)
        log_text_frame.pack(fill=tk.BOTH, expand=True)

        self.log_text = tk.Text(log_text_frame, height=10, state=tk.DISABLED,
                               font=("Consolas", 9), wrap=tk.WORD)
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
        """打开对局记录查重窗口"""
        win = self.match_history_window
        if win is not None:
            try:
                alive = win.window.winfo_exists()  # 存在性判断必须落在内部 Tk 控件上，包装类本身没有该方法
            except tk.TclError:
                alive = False  # 窗口已关闭销毁
            if alive:
                self._bring_to_front(win.window)
                return
        if not self.port or not self.token:
            self.log_message("对局记录查重：尚未获取到客户端信息，请确保客户端正在运行")
            messagebox.showwarning("提示", "尚未连接到客户端，请确保英雄联盟客户端正在运行后再试!")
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

    def start_qq_cookie_login(self):
        """拉起子进程弹出嵌入浏览器，手机 QQ 扫码登录 lol.qq.com 后捕获真分 Cookie"""
        if webview is None:
            messagebox.showwarning("提示", "缺少 pywebview 库，无法打开登录窗口!\n"
                                           "请执行: uv sync 或 pip install pywebview",
                                   parent=self.root)
            return
        if self._qq_login_thread and self._qq_login_thread.is_alive():
            messagebox.showinfo("提示", "登录窗口已在运行，请先完成扫码或等待其关闭", parent=self.root)
            return
        cookie_path = get_cookie_path()
        before = os.path.getmtime(cookie_path) if os.path.exists(cookie_path) else None

        def worker():
            # 冻结模式下子进程为 exe 自身加 --qq-login；开发模式为解释器再跑本文件
            if getattr(sys, 'frozen', False):
                cmd = [sys.executable, '--qq-login']
            else:
                cmd = [sys.executable, os.path.abspath(__file__), '--qq-login']
            try:
                subprocess.run(cmd, cwd=get_app_dir(),
                               timeout=QQ_LOGIN_TIMEOUT_SECONDS + 120)
            except Exception as e:
                self.log_message(f"QQ 登录窗口异常退出: {e}")
                return
            after = os.path.getmtime(cookie_path) if os.path.exists(cookie_path) else None
            if after is not None and after != before:
                self.log_message("真分 Cookie 已获取（等同登录凭据，请勿外传），"
                                 "重新点击“对局记录查重”即可显示掌盟官方评分")
            else:
                self.log_message("未获取到 Cookie（窗口被关闭或扫码超时），评分列继续使用自算口径")

        self._qq_login_thread = threading.Thread(target=worker, daemon=True)
        self._qq_login_thread.start()
        self.log_message("已打开 QQ 扫码登录窗口，请在浏览器中完成登录（5 分钟内有效）")


class MatchHistoryWindow:
    """对局记录查重窗口：分析近期对局中玩家重复出现的情况"""

    # 获取单局 SUMMARY 的并发请求数
    FETCH_CONCURRENCY = 8

    # 常见队列模式名称映射（queueId -> 显示名），未覆盖的显示"模式{ID}"
    QUEUE_NAMES = {
        400: '匹配', 410: '匹配', 420: '单双排', 430: '匹配', 440: '灵活排',
        450: '大乱斗', 480: '迅捷玩法', 900: 'URF', 1020: '轮换', 1090: '克隆',
        1200: '闪击战', 1300: '云顶', 1400: '终极闪击', 1700: '斗魂竞技场',
    }

    def __init__(self, master, port, token):
        self.port = port
        self.token = token
        self.closed = False  # 窗口是否已关闭（工作线程据此中止）
        self.fetching = False  # 是否正在分析
        self.event_queue = queue.Queue()  # 工作线程 -> 主线程 的事件队列

        self.window = tk.Toplevel(master)
        self.window.title("对局记录查重")
        self.window.geometry("900x560")
        try:
            self.window.iconbitmap(get_resource_path("res/zilean_transparent.ico"))
        except Exception:
            pass
        self.window.protocol("WM_DELETE_WINDOW", self.on_close)

        self.build_ui()
        self._poll_queue()  # 启动主线程轮询，处理工作线程的进度/结果
        # 打开后自动开始分析
        self.window.after(300, self.start_analysis)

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
                  font=('Arial', 10, 'bold'), foreground='#333333').pack(anchor=tk.W, pady=(0, 8))

        # 结果表格
        tree_frame = ttk.Frame(main_frame)
        tree_frame.pack(fill=tk.BOTH, expand=True)

        # 树形表格：顶层每行一局（双击展开双方玩家子行），#0 为层级列（自动缩进）
        columns = ('result', 'count', 'ally', 'enemy', 'kda', 'score')
        self.tree = ttk.Treeview(tree_frame, columns=columns, show='tree headings')
        self.tree.heading('#0', text='对局 / 玩家', anchor=tk.W)
        self.tree.heading('result', text='胜负')
        self.tree.heading('count', text='出现次数')
        self.tree.heading('ally', text='同队')
        self.tree.heading('enemy', text='对面')
        self.tree.heading('kda', text='KDA')
        self.tree.heading('score', text='评分')
        self.tree.column('#0', width=220, anchor=tk.W)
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
                       "评分默认为本工具按该局全量数据（KDA/参团/输出/承伤/视野/补刀/经济等）自算，"
                       "MVP/SVP 即胜败双方各自最高分；若已通过主窗口“QQ 扫码获取真分 Cookie”登录掌盟，"
                       "则自动改用掌盟官方评分与 MVP/SVP 标注（汇总行注明来源）。",
                  foreground='#888888', wraplength=860).pack(anchor=tk.W, pady=(6, 0))

    def start_analysis(self):
        if self.fetching or self.closed:
            return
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

    def analysis_worker(self, count):
        """后台线程：通过 League Edge 逐局获取对局名单并统计玩家重复情况（结果经事件队列交主线程渲染）"""
        try:
            # 1. 当前召唤师信息（用于识别并排除"自己"）
            status, me = lcu_request(self.port, self.token, 'GET', '/lol-summoner/v1/current-summoner')
            if status != 200 or not isinstance(me, dict) or not me.get('puuid'):
                self.event_queue.put(('error', "无法获取当前召唤师信息，请确保客户端正在运行并已登录"))
                return
            my_puuid = me['puuid']

            # 2. 战绩服务凭据与地址：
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

            # 3. 对局列表（返回 HN1_xxx 格式的 matchId 数组，实时、含最新对局）
            status, match_ids = edge_request(
                edge_host, access_token, 'GET',
                f'/match-history-query/v1/products/lol/player/{my_puuid}'
                f'?startIndex=0&count={count}&tagsQueryType=AND')
            if status != 200 or not isinstance(match_ids, list):
                self.event_queue.put(('error', f"无法获取对局列表 (HTTP {status})"))
                return

            # 4. 并发获取每局 SUMMARY（完整记分板：全员 puuid/名字/队伍/英雄）
            players = {}
            games = []  # 逐局信息（最新在前）：胜负 + 双方玩家，供对局列表渲染
            parsed = 0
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

            # 4.5 真分（可选）：本机存有 QQ Cookie 时调掌盟接口获取官方评分与 MVP/SVP
            qq_cookie = load_qq_cookie()
            real_scores = None
            real_note = None
            if qq_cookie and not self.closed:
                real_scores, real_note = self._fetch_real_scores(qq_cookie, match_ids, details)

            # 按列表顺序解析，保证"出现的局"时间顺序稳定
            for match_idx, result in enumerate(details):
                status, detail = result if result else (None, None)
                if status != 200 or not isinstance(detail, dict):
                    continue  # 单局失败不影响整体分析
                match = detail.get('json')
                if not isinstance(match, dict):
                    continue
                parsed += 1

                # 本局的时间与模式
                created = match.get('gameCreation')
                if created and created > 10 ** 12:  # 毫秒时间戳转秒
                    created /= 1000.0
                when = time.strftime('%m-%d %H:%M', time.localtime(created)) if created else '?'
                mode = self.QUEUE_NAMES.get(match.get('queueId'), f"模式{match.get('queueId')}")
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
                    score_val = entry['score'] if entry else None
                    badge_val = entry['badge'] if entry else ''
                    # 掌盟真分覆盖自算分（重开局不评分，与客户端一致）
                    if not is_remake and real_scores:
                        per_match = real_scores.get(match_idx)
                        if per_match:
                            hit = per_match['by_puuid'].get(puuid) or per_match['by_name'].get(name)
                            if hit and hit[0] is not None:
                                score_val, badge_val = hit
                    game_players.append({
                        'key': key, 'name': name, 'team_id': team_id, 'is_me': is_me,
                        'is_ally': is_ally, 'is_enemy': is_enemy,
                        'win': extract_win(participant, match),
                        'kda': extract_kda(participant),
                        'score': score_val,
                        'badge': badge_val,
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
                    'score_source': 'real' if (real_scores and match_idx in real_scores) else 'approx',
                })

            self.event_queue.put(('render', (players, parsed, games, real_note)))
        finally:
            self.event_queue.put(('finished', None))

    def _fetch_real_scores(self, qq_cookie, match_ids, details):
        """通过掌盟接口获取每局官方评分（game_score / is_mvp / is_svp）。

        返回 (real_scores, note)：real_scores 为 {对局索引: {'by_puuid':…, 'by_name':…}}，
        玩家映射值为 (score, badge)；note 为给汇总行的提示（Cookie 失效等）。
        失败的对局不出现在结果里，对应局自动回退自算分。"""
        areas = {}        # 平台前缀(如 HN1) -> 掌盟 area_id
        failed_platforms = set()
        real_scores = {}
        expired = False
        for idx, match_id in enumerate(match_ids):
            if self.closed or expired:
                break
            status, detail = details[idx] if idx < len(details) and details[idx] else (None, None)
            if status != 200 or not isinstance(detail, dict):
                continue  # SUMMARY 都没拿到的局无 gameCreation，无法查真分
            match = detail.get('json')
            if not isinstance(match, dict):
                continue
            created = match.get('gameCreation')
            if isinstance(created, bool) or not isinstance(created, (int, float)) or created <= 0:
                continue
            if created > 10 ** 12:  # 毫秒时间戳转秒
                created = int(created / 1000.0)
            else:
                created = int(created)
            if not isinstance(match_id, str) or '_' not in match_id:
                continue
            platform, game_id = match_id.split('_', 1)
            # 每个平台只需解析一次 area_id（用首局做探测样本）
            if platform not in areas:
                if platform in failed_platforms:
                    continue  # 该平台此前探测失败，跳过
                area, cookie_expired = self._resolve_area_id(qq_cookie, platform, game_id, created)
                if cookie_expired:
                    expired = True  # Cookie 失效：中止真分获取，全部回退自算
                    break
                if area is None:
                    failed_platforms.add(platform)
                    continue
                areas[platform] = area
            result, info = mlol_fetch_detail(qq_cookie, areas[platform], game_id, created)
            if result == 1001:
                expired = True  # Cookie 失效：中止真分获取，全部回退自算
                break
            if result != 0 or not info:
                continue  # 单局失败不影响其它局
            by_puuid, by_name = mlol_parse_players(info)
            real_scores[idx] = {'by_puuid': by_puuid, 'by_name': by_name}
        note = None
        if expired:
            note = "掌盟 Cookie 已失效，请点击主窗口“QQ 扫码获取真分 Cookie”重新登录"
        return (real_scores or None), note

    def _resolve_area_id(self, qq_cookie, platform, game_id, start_time):
        """解析掌盟 area_id 与超级服平台前缀（如 HN1）的映射。

        掌盟接口用数字 area_id 标识大区且无公开映射表：先读缓存文件 mlol_area.json，
        未命中则用一局已知对局扫描 1..MLOL_AREA_MAX 实测（业务码 0 即正确），命中后写缓存。
        返回 (area_id, False) 表示解析成功；(None, expired) 表示失败，expired 标记扫描是否
        因 Cookie 失效（1001）中止——调用方据此给出重登提示，而不是静默回退自算。"""
        cache_path = os.path.join(get_app_dir(), 'mlol_area.json')
        cache = {}
        try:
            with open(cache_path, 'r', encoding='utf-8') as f:
                loaded = json.load(f)
            if isinstance(loaded, dict):
                cache = loaded
        except (OSError, ValueError):
            pass
        if platform in cache:
            return cache[platform], False
        for area in range(1, MLOL_AREA_MAX + 1):
            result, _ = mlol_fetch_detail(qq_cookie, area, game_id, start_time)
            if result == 1001:
                return None, True  # Cookie 失效，扫描中止
            if result == 0:
                cache[platform] = area
                try:
                    with open(cache_path, 'w', encoding='utf-8') as f:
                        json.dump(cache, f, ensure_ascii=False, indent=2)
                except OSError:
                    pass
                return area, False
            time.sleep(0.1)  # 扫描请求礼貌间隔
        return None, False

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

    def render_result(self, players, parsed, games, note=None):
        """渲染逐局列表（主线程）：顶层每行一局，双击展开双方玩家子行"""
        win_count = sum(1 for g in games if g['my_win'] is True)
        lose_count = sum(1 for g in games if g['my_win'] is False)
        remake_count = sum(1 for g in games if g.get('is_remake'))
        dup_count = sum(1 for s in players.values() if s['count'] > 1)
        summary = f"共分析 {parsed} 局 | 我的战绩 {win_count}胜{lose_count}负"
        if remake_count:
            summary += f"（重开 {remake_count} 场不计）"
        summary += f" | 遇到 {len(players)} 位玩家 | {dup_count} 位重复出现"
        real_count = sum(1 for g in games if g.get('score_source') == 'real')
        if real_count:
            summary += f" | 评分：掌盟真分 {real_count} 局"
            if parsed > real_count:
                summary += f" / 自算 {parsed - real_count} 局"
        else:
            summary += " | 评分：自算"
        if note:
            summary += f"（{note}）"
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
                                         values=(game['result'],
                                                 f"重复 {dup_in_game}" if dup_in_game else '',
                                                 '', '', '',
                                                 format_score_text(own['score'], own['badge']) if own else ''),
                                         tags=game_tags)
            self._insert_game_players(game_item, game, players)

        self._set_progress("分析完成" if parsed else "没有可分析的对局记录")

    def _insert_game_players(self, game_item, game, players):
        """在对局行下插入队伍分隔行与玩家子行（主线程）"""
        side_labels = {100: '蓝方', 200: '红方'}
        my_team = game.get('my_team')
        allies = [p for p in game['players'] if p['is_me'] or p['is_ally']]
        enemies = [p for p in game['players'] if not p['is_me'] and not p['is_ally']]
        my_side = side_labels.get(my_team, f"队伍{my_team}" if my_team is not None else '')
        enemy_team = next((p['team_id'] for p in enemies if p['team_id'] is not None), None)
        enemy_side = side_labels.get(enemy_team, f"队伍{enemy_team}" if enemy_team is not None else '')

        for label, group in ((f"── 己方 {my_side}".rstrip(), allies),
                             (f"── 对方 {enemy_side}".rstrip(), enemies)):
            self.tree.insert(game_item, tk.END, text=label, open=False, tags=('team',))
            for p in group:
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
                                 values=(result, count, ally, enemy, p['kda'] or '',
                                         format_score_text(p['score'], p['badge'])),
                                 tags=tags)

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
    if '--qq-login' in sys.argv:
        # 独立子进程模式：QQ 扫码登录捕获真分 Cookie（由主窗口按钮拉起）
        run_qq_cookie_login()
        return
    root = tk.Tk()
    app = LolAutoAcceptGUI(root)
    root.mainloop()

if __name__ == "__main__":
    main()
