"""虚拟显示驱动自动安装（Windows，配合 IddCx 开源驱动 VirtualDrivers/Virtual-Display-Driver）。

两条自动路径，按可靠性依次尝试：
  A. winget 静默安装：winget install --id VirtualDrivers.Virtual-Display-Driver -e --silent
     官方包（MIT，SignPath 代码签名，无需开启 Windows 测试模式）。
  B. 驱动 ZIP + 系统原生 setupapi + pnputil（winget 不存在或失败时自动降级）：
     从 GitHub Releases 拉驱动包 zip → 防 Zip-Slip 解压 → 解析 INF 里的 Root\\... 硬件 ID →
     调 Windows 自带的 setupapi.dll 创建根枚举设备节点（不依赖第三方 devcon / nefcon）→
     调系统自带 pnputil.exe /add-driver <inf> /install → 验证虚拟显示器已出现。

权限现实（必须如实告知前端，不做静默绕过）：
  - Windows 装驱动需要管理员权限。本进程已是管理员（IsUserAnAdmin）时，全程后台静默安装；
  - 本进程非管理员时，不能直接静默装。可请求走 runas（ShellExecuteW "runas"）触发一次 UAC 弹窗——
    UAC 在物理屏的安全桌面上显示，人需要在电脑前点一次「是」，远控注入点不到安全桌面。

所有外部交互（下载、跑命令、系统 API）都封装在 hooks 字典里，方便在 Linux CI 上用假 hooks 完整测流程。
"""
import ctypes
import io
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import zipfile
from ctypes import wintypes

log = logging.getLogger(__name__)

REPO = "VirtualDrivers/Virtual-Display-Driver"
WINGET_ID = "VirtualDrivers.Virtual-Display-Driver"
RELEASES_API = "https://api.github.com/repos/%s/releases?per_page=5" % REPO
RELEASES_HTML = "https://github.com/%s/releases" % REPO

# winget 特有退出码（已安装/已是最新，不算失败）
WINGET_ALREADY_INSTALLED = -1978335189  # 0x8A15002B
MAX_DOWNLOAD_BYTES = 150 * 1024 * 1024  # 驱动 zip 上限 150MB，防止异常超大包撑爆磁盘
HTTP_TIMEOUT = 20
DOWNLOAD_TIMEOUT = 180
WINGET_TIMEOUT = 300
PNPUTIL_TIMEOUT = 90

_USER_AGENT = "phone-pc-monitor-vdisplay-setup/1.0"


class InstallError(Exception):
    pass


# ======================================================================
# 纯逻辑小函数（直接单测）
# ======================================================================

def winget_install_args(winget_path):
    """winget 静默安装命令（--disable-interactivity 禁止安装器弹交互窗口）。"""
    return [
        winget_path, "install",
        "--id", WINGET_ID, "-e",
        "--silent", "--disable-interactivity",
        "--accept-package-agreements", "--accept-source-agreements",
    ]


def pnputil_install_args(pnputil_path, inf_path):
    return [pnputil_path, "/add-driver", inf_path, "/install"]


def is_winget_ok_returncode(code):
    return int(code) in (0, WINGET_ALREADY_INSTALLED)


def parse_inf_hardware_id(inf_text):
    """从 INF 内容解析根枚举硬件 ID（形如 Root\\MttVDD 之类）。

    INF 写法不固定：有的在 [Manufacturer] 指向的 Models 段里写
    %DeviceDesc%=InstallSection, Root\\XXX；也有直接写 Root\\XXX 的。
    做法：去掉注释（; 之后），优先找 Root\\ 开头的硬件 ID，其次含 IddCx 的硬件 ID。
    返回字符串，找不到返回 None。
    """
    if not inf_text:
        return None
    cleaned_lines = []
    for line in inf_text.splitlines():
        # 去掉行尾注释；Windows INF 注释以 ; 开始（字符串内极少含 ;）
        pos = line.find(";")
        if pos != -1:
            line = line[:pos]
        cleaned_lines.append(line)
    text = "\n".join(cleaned_lines)
    candidates = re.findall(r"Root\\[A-Za-z0-9_.\-]+(?:\\[A-Za-z0-9_.\-]+)?", text, flags=re.I)
    for c in candidates:
        # 排除 INF 里有时出现的模板占位词
        if not c.lower().startswith("root\\system"):
            return c
    m = re.search(r"IddCx\\[A-Za-z0-9_.\-]+", text, flags=re.I)
    if m:
        return m.group(0)
    return None


def safe_extract_zip(zip_path, dest_dir):
    """解压 zip，拦截绝对路径与 .. 路径穿越（Zip Slip）。返回解压出的文件列表。"""
    dest_abs = os.path.abspath(dest_dir)
    extracted = []
    with zipfile.ZipFile(zip_path, "r") as zf:
        for info in zf.infolist():
            name = info.filename.replace("\\", "/")
            # 拒绝盘符路径 / 绝对路径 / 上级目录穿越
            if name.startswith("/") or re.match(r"^[A-Za-z]:", name):
                raise InstallError("驱动压缩包含非法绝对路径：%s" % name)
            parts = [p for p in name.split("/") if p not in ("", ".")]
            if ".." in parts:
                raise InstallError("驱动压缩包含路径穿越条目：%s" % name)
            target = os.path.abspath(os.path.join(dest_abs, *parts))
            if target != dest_abs and not target.startswith(dest_abs + os.sep):
                raise InstallError("驱动压缩包条目越界：%s" % name)
            if info.is_dir() or name.endswith("/"):
                continue
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with zf.open(info, "r") as src, open(target, "wb") as dst:
                shutil.copyfileobj(src, dst)
            extracted.append(target)
    return extracted


def choose_driver_asset(releases_json):
    """从 GitHub Releases JSON 里挑选驱动 zip 下载地址（排除纯控制面板包）。"""
    for rel in releases_json or []:
        if rel.get("draft") or rel.get("prerelease"):
            continue
        assets = rel.get("assets") or []
        # 优先名字里明确带 driver / vdd 且不带 control / setup 的 zip
        scored = []
        for a in assets:
            nm = str(a.get("name", "")).lower()
            url = a.get("browser_download_url")
            if not url or not nm.endswith(".zip"):
                continue
            if "arm64" in nm:
                continue  # 当前默认面向 x64；ARM64 需要用户手动选对应包
            score = 0
            if "driver" in nm or "vdd" in nm:
                score += 10
            if "control" in nm or "vdc" in nm or "app" in nm or "gui" in nm:
                score -= 15
            if score >= 5:
                scored.append((score, a["name"], url, int(a.get("size", 0) or 0)))
        if scored:
            scored.sort(key=lambda x: (-x[0], x[1]))
            _, name, url, size = scored[0]
            return {"name": name, "url": url, "size": size, "tag": rel.get("tag_name", "")}
    return None


def find_inf_file(files):
    """在解压出的文件里挑 INF（优先文件名或目录含 vdd / display / driver 的）。"""
    infs = [f for f in files if f.lower().endswith(".inf")]
    if not infs:
        return None

    def rank(f):
        low = f.lower()
        s = 0
        if "vdd" in low:
            s += 4
        if "display" in low:
            s += 2
        if "driver" in low:
            s += 1
        if "usb" in low:
            s -= 3  # 有些包附带 USB 显示器驱动 INF，不是 IddCx 主驱动
        return (-s, len(f), f)
    return sorted(infs, key=rank)[0]


# ======================================================================
# 系统接口（真实 Windows 用，测试里替换成假实现）
# ======================================================================

def default_is_admin():
    if sys.platform != "win32":
        return False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def default_find_winget():
    if sys.platform != "win32":
        return None
    p = shutil.which("winget")
    if p:
        return p
    local = os.environ.get("LOCALAPPDATA", "")
    cand = os.path.join(local, "Microsoft", "WindowsApps", "winget.exe") if local else ""
    if cand and os.path.isfile(cand):
        return cand
    return None


def default_pnputil():
    windir = os.environ.get("WINDIR", r"C:\Windows")
    return os.path.join(windir, "System32", "pnputil.exe")


def default_create_root_devnode(hardware_id):
    """用系统 setupapi.dll 创建根枚举设备节点（不依赖 devcon / nefcon）。

    流程（微软「Installing a Root-Enumerated Driver」标准步骤）：
      SetupDiCreateDeviceInfoList(NULL, NULL)
      SetupDiCreateDeviceInfoW(list, "Display", &GUID_DEVCLASS_DISPLAY, hardware_id, NULL, DICD_GENERATE_ID, &devinfo)
      SetupDiSetDeviceRegistryPropertyW(list, &devinfo, SPDRP_HARDWAREID, multi_sz_bytes, len)
      SetupDiCallClassInstaller(DIF_REGISTERDEVICE, list, &devinfo)
      SetupDiDestroyDeviceInfoList(list)
    """
    if sys.platform != "win32":
        raise InstallError("仅 Windows 支持创建显示设备节点")
    setupapi = ctypes.WinDLL("setupapi", use_last_error=True)

    # DISPLAY class GUID: {4D36E968-E325-11CE-BFC1-08002BE10318}
    class _GUID(ctypes.Structure):
        _fields_ = [("Data1", ctypes.c_uint32), ("Data2", ctypes.c_uint16),
                    ("Data3", ctypes.c_uint16), ("Data4", ctypes.c_uint8 * 8)]

    class _SP_DEVINFO_DATA(ctypes.Structure):
        _fields_ = [("cbSize", ctypes.c_uint32), ("ClassGuid", _GUID),
                    ("DevInst", ctypes.c_uint32), ("Reserved", ctypes.c_void_p)]

    def _u32(x):
        return ctypes.c_uint32(int(x) & 0xFFFFFFFF)

    setupapi.SetupDiCreateDeviceInfoList.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    setupapi.SetupDiCreateDeviceInfoList.restype = ctypes.c_void_p
    setupapi.SetupDiCreateDeviceInfoW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_void_p,
                                                ctypes.c_wchar_p, ctypes.c_void_p, ctypes.c_uint32,
                                                ctypes.c_void_p]
    setupapi.SetupDiCreateDeviceInfoW.restype = ctypes.c_int32
    setupapi.SetupDiSetDeviceRegistryPropertyW.argtypes = [ctypes.c_void_p, ctypes.c_void_p,
                                                         ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32]
    setupapi.SetupDiSetDeviceRegistryPropertyW.restype = ctypes.c_int32
    setupapi.SetupDiCallClassInstaller.argtypes = [ctypes.c_uint32, ctypes.c_void_p, ctypes.c_void_p]
    setupapi.SetupDiCallClassInstaller.restype = ctypes.c_int32
    setupapi.SetupDiDestroyDeviceInfoList.argtypes = [ctypes.c_void_p]
    setupapi.SetupDiDestroyDeviceInfoList.restype = ctypes.c_int32

    guid = _GUID(0x4D36E968, 0xE325, 0x11CE,
                 (ctypes.c_uint8 * 8)(0xBF, 0xC1, 0x08, 0x00, 0x2B, 0xE1, 0x03, 0x18))
    hdev = setupapi.SetupDiCreateDeviceInfoList(None, None)
    invalid = ctypes.c_void_p(-1).value
    if not hdev or hdev == invalid:
        raise InstallError("SetupDiCreateDeviceInfoList 失败 (err=%d)" % ctypes.get_last_error())
    try:
        info = _SP_DEVINFO_DATA()
        info.cbSize = ctypes.sizeof(_SP_DEVINFO_DATA)
        # DICD_GENERATE_ID = 0x00000001
        if not setupapi.SetupDiCreateDeviceInfoW(hdev, "Display", ctypes.byref(guid), hardware_id,
                                                None, 0x00000001, ctypes.byref(info)):
            raise InstallError("SetupDiCreateDeviceInfoW 失败 (err=%d)" % ctypes.get_last_error())
        # SPDRP_HARDWAREID = 1，REG_MULTI_SZ 双 NUL 结尾 UTF-16LE
        raw = (hardware_id + "\x00\x00").encode("utf-16-le")
        if not setupapi.SetupDiSetDeviceRegistryPropertyW(hdev, ctypes.byref(info), 1, raw, len(raw)):
            raise InstallError("写入硬件 ID 失败 (err=%d)" % ctypes.get_last_error())
        # DIF_REGISTERDEVICE = 0x00000019
        if not setupapi.SetupDiCallClassInstaller(0x00000019, hdev, ctypes.byref(info)):
            raise InstallError("DIF_REGISTERDEVICE 注册设备节点失败 (err=%d)" % ctypes.get_last_error())
    finally:
        setupapi.SetupDiDestroyDeviceInfoList(hdev)
    return True


def default_run(cmd, timeout=120):
    """静默执行命令行（不弹黑窗口），返回 (returncode, 输出末尾文本)。"""
    kwargs = {"stdout": subprocess.PIPE, "stderr": subprocess.STDOUT,
              "timeout": timeout, "text": True, "errors": "replace"}
    if sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        p = subprocess.run(cmd, **kwargs)
        return int(p.returncode), (p.stdout or "")[-1500:]
    except subprocess.TimeoutExpired:
        return -999, "执行超时（%d 秒）" % timeout
    except Exception as e:
        return -998, str(e)


def default_fetch_json(url, timeout=HTTP_TIMEOUT):
    req = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT,
                                               "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def default_download(url, dest_path, timeout=DOWNLOAD_TIMEOUT):
    req = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT})
    total = 0
    with urllib.request.urlopen(req, timeout=timeout) as resp, open(dest_path, "wb") as f:
        while True:
            chunk = resp.read(256 * 1024)
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_DOWNLOAD_BYTES:
                raise InstallError("下载的驱动包超过 %d MB 上限，已中止" % (MAX_DOWNLOAD_BYTES // 1024 // 1024))
            f.write(chunk)
    return total


# ======================================================================
# 安装器状态机
# ======================================================================

class DriverInstaller:
    """线程安全的单实例安装器（同一台电脑同一时间只跑一个安装流程）。"""

    def __init__(self, backend, hooks=None, work_dir=None):
        self.backend = backend   # 复用 VDisplayManager 的 backend（用于安装后验证虚拟屏出现）
        self.hooks = hooks or {}
        self._lock = threading.Lock()
        self._running = False
        self.state = "idle"      # idle / running / success / failed / need_elevation
        self.stage = ""
        self.message = ""
        self.percent = 0
        self.logs = []
        self.last_error = ""
        self._listeners = []
        self.work_dir = work_dir or os.path.join(
            os.environ.get("ProgramData", tempfile.gettempdir()), "PhonePCMonitor", "drivers")

    # ---- 查询 ----

    def snapshot(self):
        with self._lock:
            return {
                "state": self.state, "stage": self.stage, "message": self.message,
                "percent": int(self.percent), "running": self._running,
                "last_error": self.last_error,
            }

    def add_listener(self, fn):
        self._listeners.append(fn)

    def _emit(self, state=None, stage=None, message=None, percent=None):
        with self._lock:
            if state is not None:
                self.state = state
            if stage is not None:
                self.stage = stage
            if message is not None:
                self.message = message
                self.logs.append(message)
                self.logs = self.logs[-40:]
            if percent is not None:
                # 进度只允许单调不减（失败后由失败消息说明）
                self.percent = max(int(self.percent), int(percent))
            snap = {
                "type": "vdisplay_install_progress",
                "state": self.state, "stage": self.stage, "message": self.message,
                "percent": int(self.percent), "running": self._running,
                "last_error": self.last_error,
            }
        log.info("[虚拟屏驱动安装] %s (%s%%)", snap["message"], snap["percent"])
        for fn in list(self._listeners):
            try:
                fn(dict(snap))
            except Exception:
                pass

    # ---- hooks ----

    def _h(self, name, default_fn):
        return self.hooks.get(name) or default_fn

    def is_admin(self):
        return self._h("is_admin", default_is_admin)()

    def find_winget(self):
        return self._h("find_winget", default_find_winget)()

    def has_virtual_output(self):
        try:
            outs = self.backend.list_outputs() if self.backend else []
        except Exception:
            outs = []
        return any(o.get("is_virtual") for o in outs)

    # ---- 主流程 ----

    def start(self, allow_uac=False, force_zip=False):
        """触发安装。非阻塞（起后台线程）。返回 (accepted: bool, message: str, need_elevation: bool)。"""
        with self._lock:
            if self._running:
                return False, "驱动正在安装中，请勿重复点击", False
        if self.has_virtual_output():
            self._emit(state="success", stage="done", message="已检测到虚拟显示驱动，无需重复安装", percent=100)
            return False, "已经装好驱动了，可以直接启用插槽", False

        admin = self.is_admin()
        if not admin and not allow_uac:
            msg = ("当前电脑端是【普通用户权限】运行，安装驱动需要管理员权限。\n"
                   "方案一（推荐，以后全自动）：在电脑上右键程序 →「以管理员身份运行」一次，再点这里就能全程静默安装；\n"
                   "方案二：点「弹窗提权安装」，Windows 会在电脑屏幕上弹一次蓝色 UAC 确认框，需要有人在电脑前点一下「是」。")
            self._emit(state="need_elevation", stage="check_admin", message=msg, percent=0)
            return True, msg, True

        if not admin and allow_uac:
            # 通过 ShellExecute runas 启动一个独立的提权子进程跑本模块 CLI 入口（结果写状态文件）
            return self._start_elevated_subprocess()

        self._running = True
        self.percent = 0
        self.last_error = ""
        t = threading.Thread(target=self._run_worker, args=(force_zip,), daemon=True)
        t.start()
        return True, "开始后台安装驱动，进度会实时推送到手机", False

    def _run_worker(self, force_zip=False):
        try:
            ok, msg = self._install_sync(force_zip=force_zip)
            if ok:
                self._running = False
                self._emit(state="success", stage="done",
                           message=msg or "虚拟屏驱动安装成功！现在可以点击插槽「启用」", percent=100)
            else:
                self._running = False
                self.last_error = msg
                self._emit(state="failed", stage="failed", message="驱动安装未完成：" + msg)
        except Exception as e:
            self._running = False
            self.last_error = str(e)
            log.exception("驱动安装异常")
            self._emit(state="failed", stage="failed", message="驱动安装异常：" + str(e))

    def _install_sync(self, force_zip=False):
        """同步安装（在 worker 线程里跑）。返回 (ok, msg)。"""
        self._emit(state="running", stage="precheck", message="检查运行环境与系统架构…", percent=2)
        import platform
        if self._h("platform_check", lambda: sys.platform)() != "win32":
            return False, "虚拟屏驱动仅支持 Windows 10 2004+ / Windows 11"
        arch_raw = str(self._h("machine", lambda: platform.machine)())
        arch = arch_raw.lower()
        if arch not in ("amd64", "x86_64"):
            return False, "当前 CPU 架构为 %s，自动安装包面向 x64；请到官方页面下载对应架构版本" % arch_raw

        if not force_zip:
            wg = self.find_winget()
            if wg:
                self._emit(stage="winget", message="检测到 winget，正在通过官方源静默安装（无需下载第三方工具）…", percent=8)
                runner = self._h("run", default_run)
                code, out = runner(winget_install_args(wg), WINGET_TIMEOUT)
                if is_winget_ok_returncode(code):
                    self._emit(stage="verify", message="winget 安装命令执行完成，正在检查虚拟显示器…", percent=65)
                    if self._poll_virtual_ready(timeout=25):
                        return True, "虚拟显示驱动安装成功（winget 官方源）"
                    # winget 显示装好但没识别到虚拟屏：常见于安装器只装了软件控制端而驱动节点未建，转 ZIP 驱动直装兜底
                    self._emit(stage="winget_fallback", message="winget 已执行但系统里还没看到虚拟屏，自动改用驱动包直接安装…", percent=35)
                else:
                    self._emit(stage="winget_fallback",
                               message="winget 安装未成功（代码 %s），自动改用官方驱动包直接安装…" % code, percent=35)
            else:
                self._emit(stage="download", message="电脑未安装 winget，直接下载官方驱动包安装…", percent=8)

        # ---- 路径 B：驱动 ZIP + setupapi + pnputil ----
        fetch_json = self._h("fetch_json", default_fetch_json)
        download = self._h("download", default_download)
        self._emit(stage="metadata", message="正在查询官方最新驱动版本…", percent=15)
        try:
            releases = fetch_json(RELEASES_API, HTTP_TIMEOUT)
        except Exception as e:
            return False, "查询 GitHub Releases 失败（请检查被控电脑能否访问 github.com）：%s" % e
        asset = choose_driver_asset(releases)
        if not asset:
            return False, "没有在最新 Release 里找到 Windows x64 驱动 zip 包，请到 %s 手动下载" % RELEASES_HTML

        work = self.work_dir
        os.makedirs(work, exist_ok=True)
        zip_path = os.path.join(work, "vdd-driver.zip")
        self._emit(stage="download", message="正在下载驱动包 %s…" % asset["name"], percent=20)
        try:
            size = download(asset["url"], zip_path, DOWNLOAD_TIMEOUT)
        except Exception as e:
            return False, "驱动包下载失败（国内直连 GitHub 可能较慢，可换网络或手动下载）：%s" % e
        self._emit(stage="extract", message="驱动包下载完成（%.1f MB），正在解压…" % (size / 1048576.0), percent=50)
        try:
            files = safe_extract_zip(zip_path, os.path.join(work, "pkg"))
        except InstallError as e:
            return False, "驱动包解压安全检查未通过：%s" % e
        except Exception as e:
            return False, "驱动包解压失败：%s" % e
        inf = find_inf_file(files)
        if not inf:
            return False, "下载的包里没有 .inf 驱动文件（可能选到了纯控制面板包）"
        with open(inf, "r", encoding="utf-8", errors="replace") as f:
            inf_text = f.read()
        hwid = parse_inf_hardware_id(inf_text)
        if not hwid:
            return False, "未能从 INF 文件解析出 Root\\ 硬件 ID：%s" % os.path.basename(inf)

        self._emit(stage="devnode", message="正在向系统注册虚拟显示设备节点（%s）…" % hwid, percent=65)
        try:
            self._h("create_devnode", default_create_root_devnode)(hwid)
        except Exception as e:
            return False, "创建设备节点失败（请确认程序以管理员身份运行）：%s" % e

        self._emit(stage="pnputil", message="正在调用系统 pnputil 安装签名驱动…", percent=78)
        runner = self._h("run", default_run)
        code, out = runner(pnputil_install_args(self._h("pnputil", default_pnputil)(), inf), PNPUTIL_TIMEOUT)
        if code != 0:
            # 部分系统 devnode 建好后驱动已自动装上，再确认一次
            if self.has_virtual_output():
                return True, "虚拟显示驱动安装成功"
            return False, "pnputil 安装驱动返回错误码 %d：%s" % (code, out.strip()[-200:])

        self._emit(stage="verify", message="正在确认虚拟显示器已被系统识别…", percent=92)
        if self._poll_virtual_ready(timeout=20):
            return True, "虚拟显示驱动安装成功（已识别到虚拟显示器）"
        return False, ("驱动已写入系统，但暂时还没检测到虚拟显示器。"
                       "请重启一次电脑，或在「设备管理器 → 显示适配器」里查看是否有未启用设备。")

    def _poll_virtual_ready(self, timeout=20):
        end = time.time() + timeout
        while time.time() < end:
            if self.has_virtual_output():
                return True
            time.sleep(1.0)
        return self.has_virtual_output()

    # ---- 提权安装（弹一次 UAC） ----

    def _start_elevated_subprocess(self):
        """非管理员 + 用户同意弹 UAC：用 ShellExecuteW runas 启动一个独立提权进程跑本模块 main。

        提权进程把进度写到状态文件，主程序起一个轻量轮询线程读取状态文件并 _emit 给前端。
        """
        if sys.platform != "win32":
            return False, "仅 Windows 支持 UAC 提权", False
        os.makedirs(self.work_dir, exist_ok=True)
        status_file = os.path.join(self.work_dir, "install_status.json")
        # 清旧状态
        try:
            if os.path.isfile(status_file):
                os.remove(status_file)
        except Exception:
            pass
        script_path = os.path.join(self.work_dir, "_elevated_runner.py")
        module_path = os.path.abspath(__file__)
        with open(script_path, "w", encoding="utf-8") as f:
            f.write(
                "# -*- coding: utf-8 -*-\n"
                "import json, sys, io, contextlib\n"
                "sys.path.insert(0, %r)\n" % os.path.dirname(module_path) +
                "import vdisplay, vdisplay_setup\n"
                "out = %r\n" % status_file +
                "def save(d):\n"
                "    d['type'] = 'vdisplay_install_progress'\n"
                "    open(out, 'w', encoding='utf-8').write(json.dumps(d, ensure_ascii=False))\n"
                "be = vdisplay.create_backend()\n"
                "inst = vdisplay_setup.DriverInstaller(be)\n"
                "inst.add_listener(save)\n"
                "try:\n"
                "    inst._running = True\n"
                "    ok, msg = inst._install_sync()\n"
                "    save({'state': 'success' if ok else 'failed', 'stage': 'done' if ok else 'failed',"
                "          'message': msg, 'percent': 100 if ok else inst.percent, 'running': False, 'last_error': '' if ok else msg})\n"
                "except Exception as e:\n"
                "    save({'state': 'failed', 'stage': 'failed', 'message': '提权安装异常: ' + str(e),"
                "          'percent': inst.percent, 'running': False, 'last_error': str(e)})\n"
            )
        # 通过 PowerShell Start-Process -Verb RunAs 弹一次 UAC，提权后跑独立 runner 脚本；
        # runner 把进度写入 install_status.json，下方 wrapper 轮询该文件转发给手机。
        py_exe = sys.executable
        arg_str = '"%s"' % script_path.replace('"', '\"')
        ps_cmd = "Start-Process -FilePath '%s' -Verb RunAs -ArgumentList '%s' -Wait" % (
            py_exe.replace("'", "''"), arg_str.replace("'", "''"))
        return self._run_elevated_wrapper(ps_cmd, status_file)

    def _run_elevated_wrapper(self, ps_cmd, status_file):
        import base64
        b64 = base64.b64encode(ps_cmd.encode("utf-16-le")).decode("ascii")
        windir = os.environ.get("WINDIR", r"C:\Windows")
        ps = os.path.join(windir, "System32", "WindowsPowerShell", "v1.0", "powershell.exe")

        def worker():
            self._running = True
            self.percent = 5
            self._emit(state="running", stage="uac_wait",
                       message="已请求管理员权限：请在电脑屏幕弹出的蓝色 UAC 窗口点「是」（手机点不到该窗口）", percent=5)
            last_key = None
            # 起一个线程跑 powershell 等待 UAC 与安装结束，主循环读状态文件更新进度
            import subprocess as sp
            proc = sp.Popen([ps, "-NoProfile", "-ExecutionPolicy", "Bypass", "-EncodedCommand", b64],
                            creationflags=getattr(sp, "CREATE_NO_WINDOW", 0))
            end = time.time() + 600
            while time.time() < end and proc.poll() is None:
                try:
                    if os.path.isfile(status_file):
                        d = json.loads(open(status_file, encoding="utf-8").read())
                        key = (d.get("stage"), d.get("percent"), d.get("state"))
                        if key != last_key:
                            last_key = key
                            st = d.get("state", "running")
                            self._emit(state=st if st != "success" else "running",
                                       stage=d.get("stage"), message=d.get("message"),
                                       percent=d.get("percent"))
                except Exception:
                    pass
                time.sleep(0.8)
            try:
                if proc.poll() is None:
                    proc.kill()
            except Exception:
                pass
            self._running = False
            # 最终优先看虚拟屏设备有没有出现（最硬的证据）
            if self.has_virtual_output():
                self._emit(state="success", stage="done", message="管理员安装完成，已检测到虚拟显示器！", percent=100)
            elif os.path.isfile(status_file):
                try:
                    d = json.loads(open(status_file, encoding="utf-8").read())
                    ok = d.get("state") == "success"
                    msg = d.get("message") or "安装结束"
                    self._emit(state="success" if ok else "failed",
                               stage="done" if ok else "failed",
                               message=msg, percent=100 if ok else self.percent)
                except Exception:
                    self._emit(state="failed", stage="failed", message="安装进程已退出，未检测到虚拟屏设备（可能取消了 UAC）")
            else:
                self._emit(state="failed", stage="failed",
                           message="安装未完成：可能在电脑屏幕上取消了 UAC 弹窗，或超时未确认", percent=self.percent)

        threading.Thread(target=worker, daemon=True).start()
        return True, "正在请求管理员权限：请到电脑屏幕点击 UAC「是」（如果没有弹窗请看电脑任务栏闪烁图标）", False


# CLI 入口：供外部提权调用（python vdisplay_setup.py --install-zip-only）
if __name__ == "__main__":
    import vdisplay as _vd
    be = _vd.create_backend()
    ins = DriverInstaller(be)
    ok, msg = ins._install_sync(force_zip="--zip" in sys.argv)
    sys.stdout.write(("OK " if ok else "FAIL ") + msg + "\n")
    sys.exit(0 if ok else 1)
