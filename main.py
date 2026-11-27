import subprocess
import re
import base64
import json
import queue
import datetime
import time
import urllib.request
import urllib.error
import ssl
import sys
import os
import threading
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

        print("未找到LeagueClientUx进程或端口/token信息")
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

def format_iso_time_local(iso_str):
    """将 ISO 8601 UTC 时间字符串转换为本地时间 'MM-DD HH:MM'，失败返回 '?'"""
    if not iso_str:
        return '?'
    dt = None
    for fmt in ('%Y-%m-%dT%H:%M:%S.%fZ', '%Y-%m-%dT%H:%M:%SZ'):
        try:
            dt = datetime.datetime.strptime(iso_str, fmt)
            break
        except ValueError:
            continue
    if dt is None:
        return '?'
    # 字符串为 UTC 时间，先补时区再转本地
    dt = dt.replace(tzinfo=datetime.timezone.utc)
    return time.strftime('%m-%d %H:%M', time.localtime(dt.timestamp()))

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

        # 状态映射
        self.status_mapping = {
            'None': '未运行',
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
        status_frame = ttk.LabelFrame(left_frame, text="当前状态", padding="15", style='Section.TLabelframe')
        status_frame.pack(fill=tk.X, pady=(0, 12))

        self.status_label = ttk.Label(status_frame, text="未运行", style='Status.TLabel')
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
        switch_frame = ttk.LabelFrame(left_frame, text="自动接受控制", padding="15", style='Section.TLabelframe')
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

        while self.is_running:
            try:
                # 每次连接前重新获取凭据（客户端重启会更换端口和token）
                port, token = get_client_info()
                if not port or not token:
                    self.port = self.token = None
                    self.log_message("等待客户端启动...")
                    time.sleep(5)
                    continue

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
        if self.match_history_window is not None and self.match_history_window.winfo_exists():
            self.match_history_window.lift()
            self.match_history_window.focus_force()
            return
        if not self.port or not self.token:
            self.log_message("对局记录查重：尚未获取到客户端信息，请确保客户端正在运行")
            messagebox.showwarning("提示", "尚未连接到客户端，请确保英雄联盟客户端正在运行后再试!")
            return
        self.match_history_window = MatchHistoryWindow(self.root, self.port, self.token)


class MatchHistoryWindow:
    """对局记录查重窗口：分析近期对局中玩家重复出现的情况"""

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
        self.window.geometry("780x520")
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

        columns = ('name', 'count', 'ally', 'enemy', 'games')
        self.tree = ttk.Treeview(tree_frame, columns=columns, show='headings')
        self.tree.heading('name', text='玩家')
        self.tree.heading('count', text='出现次数')
        self.tree.heading('ally', text='同队')
        self.tree.heading('enemy', text='对面')
        self.tree.heading('games', text='出现详情 (模式 时间)')
        self.tree.column('name', width=140, anchor=tk.W)
        self.tree.column('count', width=75, anchor=tk.CENTER)
        self.tree.column('ally', width=55, anchor=tk.CENTER)
        self.tree.column('enemy', width=55, anchor=tk.CENTER)
        self.tree.column('games', width=400, anchor=tk.W)

        ysb = ttk.Scrollbar(tree_frame, orient=tk.VERTICAL, command=self.tree.yview)
        xsb = ttk.Scrollbar(tree_frame, orient=tk.HORIZONTAL, command=self.tree.xview)
        self.tree.configure(yscrollcommand=ysb.set, xscrollcommand=xsb.set)
        self.tree.grid(row=0, column=0, sticky='nsew')
        ysb.grid(row=0, column=1, sticky='ns')
        xsb.grid(row=1, column=0, sticky='ew')
        tree_frame.rowconfigure(0, weight=1)
        tree_frame.columnconfigure(0, weight=1)

        # 重复出现的玩家用黄色高亮
        self.tree.tag_configure('dup', background='#fff3cd')

        # 说明
        ttk.Label(main_frame,
                  text="说明: 数据来自客户端的“最近一起游戏”同场记录（约最近 20 局，含队友与对手），"
                       "出现次数大于 1（黄色行）即重复出现的玩家。",
                  foreground='#888888', wraplength=750).pack(anchor=tk.W, pady=(6, 0))

    def start_analysis(self):
        if self.fetching or self.closed:
            return
        if not self.port or not self.token:
            messagebox.showwarning("提示", "尚未获取到客户端信息，请确保英雄联盟客户端正在运行!", parent=self.window)
            return

        self.fetching = True
        self.analyze_button.config(state=tk.DISABLED)
        self.summary_var.set("")
        self.tree.delete(*self.tree.get_children())
        self.event_queue.put(('progress', "正在获取召唤师信息..."))

        # 在后台线程中执行网络请求，避免卡住界面
        threading.Thread(target=self.analysis_worker, daemon=True).start()

    def analysis_worker(self):
        """后台线程：获取最近同场玩家记录并统计重复情况（结果经事件队列交主线程渲染）"""
        try:
            # 1. 当前召唤师信息（用于识别并排除"自己"）
            status, me = lcu_request(self.port, self.token, 'GET', '/lol-summoner/v1/current-summoner')
            if status != 200 or not isinstance(me, dict) or not me.get('puuid'):
                self.event_queue.put(('error', "无法获取当前召唤师信息，请确保客户端正在运行并已登录"))
                return
            my_puuid = me['puuid']
            my_summoner_id = me.get('summonerId')

            # 2. 自己的对局列表：确定每局自己的队伍与模式（同队/对面判定与展示的依据）。
            #    此接口在当前客户端版本下每局只包含自己的身份信息，且不支持 start/count 参数
            status, history = lcu_request(
                self.port, self.token, 'GET',
                f'/lol-match-history/v1/products/lol/{my_puuid}/matches?begIndex=0&endIndex=19')
            my_games = {}
            if status == 200 and isinstance(history, dict):
                for game in (history.get('games') or {}).get('games') or []:
                    if not isinstance(game, dict) or game.get('gameId') is None:
                        continue
                    team_of = {}
                    for participant in game.get('participants') or []:
                        if isinstance(participant, dict):
                            team_of[participant.get('participantId')] = participant.get('teamId')
                    my_team = None
                    for ident in game.get('participantIdentities') or []:
                        if not isinstance(ident, dict):
                            continue
                        player = ident.get('player') or {}
                        if ((my_puuid and player.get('puuid') == my_puuid)
                                or (my_summoner_id is not None
                                    and str(player.get('summonerId')) == str(my_summoner_id))):
                            my_team = team_of.get(ident.get('participantId'))
                    mode = self.QUEUE_NAMES.get(game.get('queueId'), f"模式{game.get('queueId')}")
                    my_games[game['gameId']] = {'my_team': my_team, 'mode': mode}

            # 3. 最近同场玩家记录（客户端"最近一起游戏"面板的数据源，实测约返回最近 20 局的同场记录；
            #    需先请求过完整对局列表，客户端才会填充完整数据）
            self.event_queue.put(('progress', "正在获取最近同场玩家记录..."))
            status, entries = lcu_request(
                self.port, self.token, 'GET', '/lol-match-history/v1/recently-played-summoners')
            if status != 200 or not isinstance(entries, list):
                self.event_queue.put(('error', f"无法获取最近同场玩家记录 (HTTP {status})"))
                return

            players = {}
            games_covered = set()
            for entry in entries:
                if self.closed:
                    return
                if not isinstance(entry, dict):
                    continue

                puuid = entry.get('puuid')
                summoner_id = entry.get('summonerId')

                # 排除自己
                if ((my_puuid and puuid == my_puuid)
                        or (my_summoner_id is not None
                            and str(summoner_id) == str(my_summoner_id))):
                    continue

                # 玩家显示名：此版本下 summonerName 为空，用 Riot ID（gameName#tagLine）
                display_name = entry.get('summonerName') or ''
                game_name = entry.get('gameName') or ''
                tag_line = entry.get('tagLine') or ''
                if not display_name:
                    display_name = f"{game_name}#{tag_line}" if game_name and tag_line else game_name

                # 以 puuid 优先作为唯一标识，缺失时退回 summonerId / 名字
                key = puuid or summoner_id or display_name or None
                if key is None:
                    continue
                if not display_name:
                    display_name = str(key)

                # 自己在该局的队伍：用于判定同队/对面
                info = my_games.get(entry.get('gameId'))
                my_team = info.get('my_team') if info else None
                entry_team = entry.get('teamId')
                is_ally = (entry_team is not None and my_team is not None and entry_team == my_team)
                is_enemy = (entry_team is not None and my_team is not None and entry_team != my_team)

                mode = info.get('mode') if info else '?'
                when = format_iso_time_local(entry.get('gameCreationDate'))
                game_label = f"{mode} {when}" if info else when

                stat = players.setdefault(key, {
                    'name': display_name, 'count': 0, 'ally': 0, 'enemy': 0, 'games': []
                })
                stat['count'] += 1
                if is_ally:
                    stat['ally'] += 1
                elif is_enemy:
                    stat['enemy'] += 1
                stat['games'].append(game_label)
                games_covered.add(entry.get('gameId'))

            self.event_queue.put(('render', (players, len(games_covered), len(entries))))
        finally:
            self.event_queue.put(('finished', None))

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

    def render_result(self, players, games_count, entry_count):
        """渲染统计结果（主线程）"""
        dup_count = sum(1 for s in players.values() if s['count'] > 1)
        self.summary_var.set(
            f"同场记录 {entry_count} 条 | 覆盖 {games_count} 局 | "
            f"遇到 {len(players)} 位玩家 | {dup_count} 位重复出现")

        self.tree.delete(*self.tree.get_children())
        for stat in sorted(players.values(), key=lambda s: (-s['count'], s['name'])):
            values = (stat['name'], stat['count'], stat['ally'], stat['enemy'],
                      '，'.join(stat['games']))
            tags = ('dup',) if stat['count'] > 1 else ()
            self.tree.insert('', tk.END, values=values, tags=tags)

        self._set_progress("分析完成" if entry_count else "暂无同场记录")

    def analysis_finished(self):
        self.fetching = False
        self.analyze_button.config(state=tk.NORMAL)

    def on_close(self):
        self.closed = True
        self.window.destroy()

    def _set_progress(self, text):
        self.progress_var.set(text)

    def _show_error(self, message):
        self._set_progress(message)
        messagebox.showwarning("分析失败", message, parent=self.window)


def main():
    root = tk.Tk()
    app = LolAutoAcceptGUI(root)
    root.mainloop()

if __name__ == "__main__":
    main()
