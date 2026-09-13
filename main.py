import subprocess
import re
import base64
import json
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

def check_game_status(port, token):
    """
    检查游戏状态
    """
    try:
        url = f"https://127.0.0.1:{port}/lol-gameflow/v1/session"
        headers = create_auth_header(token)

        # 创建不验证SSL的请求上下文
        context = ssl.create_default_context()
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE

        request = urllib.request.Request(url, headers=headers)

        response = urllib.request.urlopen(request, context=context, timeout=5)
        data = json.loads(response.read().decode())
        return data.get('phase', 'None')

    except urllib.error.URLError as e:
        # print(f"URL错误: {e}")
        return 'None'
    except Exception as e:
        # print(f"检查游戏状态时出错: {e}")
        return 'None'

def check_ready_check_status(port, token):
    """
    检查是否处于准备确认状态
    """
    try:
        url = f"https://127.0.0.1:{port}/lol-matchmaking/v1/ready-check"
        headers = create_auth_header(token)

        # 创建不验证SSL的请求上下文
        context = ssl.create_default_context()
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE

        request = urllib.request.Request(url, headers=headers)

        response = urllib.request.urlopen(request, context=context, timeout=5)
        data = json.loads(response.read().decode())
        return data.get('state', 'None')

    except urllib.error.URLError as e:
        # print(f"URL错误: {e}")
        return 'None'
    except Exception as e:
        # print(f"检查准备状态时出错: {e}")
        return 'None'

def accept_match(port, token):
    """
    接受匹配
    """
    try:
        url = f"https://127.0.0.1:{port}/lol-matchmaking/v1/ready-check/accept"
        headers = create_auth_header(token)

        # 创建不验证SSL的请求上下文
        context = ssl.create_default_context()
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE

        # 创建POST请求
        request = urllib.request.Request(url, headers=headers, method='POST')

        response = urllib.request.urlopen(request, context=context, timeout=5)

        if response.status == 204:
            print("成功接受匹配!")
            return True
        else:
            print(f"接受匹配失败，状态码: {response.status}")
            return False

    except urllib.error.HTTPError as e:
        if e.code == 204:
            print("成功接受匹配!")
            return True
        else:
            print(f"接受匹配失败，HTTP错误码: {e.code}")
            return False
    except Exception as e:
        print(f"接受匹配时出错: {e}")
        return False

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
        self.root.geometry("500x450")
        self.root.resizable(False, False)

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
        self.client_check_job = None  # 客户端检查任务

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
        main_frame = ttk.Frame(self.root, padding="20")
        main_frame.pack(fill=tk.BOTH, expand=True)

        # 标题
        title_label = ttk.Label(main_frame, text="LOL 自动接受匹配", style='Title.TLabel')
        title_label.pack(pady=(0, 20))

        # 状态显示框架
        status_frame = ttk.LabelFrame(main_frame, text="当前状态", padding="15", style='Section.TLabelframe')
        status_frame.pack(fill=tk.X, pady=(0, 15))

        self.status_label = ttk.Label(status_frame, text="未运行", style='Status.TLabel')
        self.status_label.pack()

        # 延迟设置框架
        delay_frame = ttk.LabelFrame(main_frame, text="接受延迟设置", padding="15", style='Section.TLabelframe')
        delay_frame.pack(fill=tk.X, pady=(0, 15))

        delay_inner_frame = ttk.Frame(delay_frame)
        delay_inner_frame.pack(fill=tk.X)

        ttk.Label(delay_inner_frame, text="延迟(秒):", font=('Arial', 10)).pack(side=tk.LEFT)

        self.delay_var = tk.StringVar(value="5")
        self.delay_entry = ttk.Entry(delay_inner_frame, textvariable=self.delay_var, width=10,
                                    font=('Arial', 10))
        self.delay_entry.pack(side=tk.LEFT, padx=(10, 10))

        ttk.Label(delay_inner_frame, text="(检测到匹配后延迟多少秒接受)", font=('Arial', 9)).pack(side=tk.LEFT)

        # 开关控制框架
        switch_frame = ttk.LabelFrame(main_frame, text="自动接受控制", padding="15", style='Section.TLabelframe')
        switch_frame.pack(fill=tk.X, pady=(0, 15))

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

        # 日志显示框架
        log_frame = ttk.LabelFrame(main_frame, text="运行日志", padding="10", style='Section.TLabelframe')
        log_frame.pack(fill=tk.BOTH, expand=True)

        # 创建日志文本框和滚动条
        log_text_frame = ttk.Frame(log_frame)
        log_text_frame.pack(fill=tk.BOTH, expand=True)

        self.log_text = tk.Text(log_text_frame, height=10, state=tk.DISABLED,
                               font=("Consolas", 9))
        log_scrollbar = ttk.Scrollbar(log_text_frame, orient=tk.VERTICAL, command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=log_scrollbar.set)

        self.log_text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        log_scrollbar.pack(side=tk.RIGHT, fill=tk.Y)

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

    def get_client_info_wrapper(self):
        self.log_message("正在获取League of Legends客户端信息...")
        self.port, self.token = get_client_info()

        if not self.port or not self.token:
            self.log_message("请确保League of Legends客户端正在运行!")
            return False

        self.log_message(f"成功获取客户端信息:")
        self.log_message(f"端口: {self.port}")
        self.log_message(f"Token: {self.token}")

        return True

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

        # 启动客户端连接检查
        self.start_client_check()

    def stop_listening(self):
        self.is_running = False
        # 停止客户端检查
        if self.client_check_job:
            self.root.after_cancel(self.client_check_job)
            self.client_check_job = None
        self.update_status('None')
        self.stop_animation()
        self.log_message("停止监听匹配")

    def start_client_check(self):
        """启动客户端连接检查"""
        def check_client_connection():
            if self.is_running:
                # 尝试发送一个简单的请求来检查连接是否仍然有效
                try:
                    url = f"https://127.0.0.1:{self.port}/riotclient/app-name"
                    headers = create_auth_header(self.token)

                    # 创建不验证SSL的请求上下文
                    context = ssl.create_default_context()
                    context.check_hostname = False
                    context.verify_mode = ssl.CERT_NONE

                    request = urllib.request.Request(url, headers=headers)
                    urllib.request.urlopen(request, context=context, timeout=3)
                    # 如果成功，继续检查
                except Exception:
                    # 如果失败，尝试重新获取客户端信息
                    self.log_message("检测到客户端连接断开，尝试重新连接...")
                    if self.get_client_info_wrapper():
                        self.log_message("重新连接成功!")
                    else:
                        self.log_message("重新连接失败!")

                # 每5秒检查一次连接
                self.client_check_job = self.root.after(5000, check_client_connection)

        # 启动检查
        self.client_check_job = self.root.after(5000, check_client_connection)

    def listen_loop(self):
        while self.is_running:
            try:
                # 如果没有端口和token，先获取客户端信息
                if not self.port or not self.token:
                    if not self.get_client_info_wrapper():
                        self.log_message("等待客户端启动...")
                        time.sleep(5)
                        continue

                # 检查游戏状态
                gameflow_status = check_game_status(self.port, self.token)

                # 如果处于准备状态，检查更详细的状态
                ready_check_status = None
                if gameflow_status == 'ReadyCheck':
                    ready_check_status = check_ready_check_status(self.port, self.token)

                # 更新状态显示
                self.root.after(0, self.update_status, gameflow_status, ready_check_status)

                # 检查是否需要接受匹配
                if gameflow_status == 'ReadyCheck':
                    # 检查是否在冷却期内（避免重复接受）
                    current_time = time.time()
                    if current_time - self.last_accepted > 10:  # 至少间隔10秒
                        self.log_message(f"检测到匹配，将在 {self.delay} 秒后接受...")
                        # 延迟接受
                        time.sleep(self.delay)
                        if self.is_running:  # 再次检查是否仍在运行
                            success = accept_match(self.port, self.token)
                            if success:
                                self.log_message("成功接受匹配!")
                                self.last_accepted = time.time()
                            else:
                                self.log_message("接受匹配失败!")

                # 每秒检查一次
                time.sleep(1)

            except Exception as e:
                # 检查是否是因为连接断开导致的错误
                if self.is_running:  # 只有在运行状态下才记录错误
                    self.log_message(f"运行时出错: {e}")
                    # 等待5秒后继续
                    time.sleep(5)
                else:
                    # 如果已经停止，则退出循环
                    break

def main():
    root = tk.Tk()
    app = LolAutoAcceptGUI(root)
    root.mainloop()

if __name__ == "__main__":
    main()
