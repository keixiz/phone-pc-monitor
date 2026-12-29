"""虚拟显示驱动自动安装（Windows，配合 IddCx 开源驱动 VirtualDrivers/Virtual-Display-Driver）。

v4.16 修复版要点（根治旧版「UAC 点是不也装不上」）：
  1. UAC 提权不再生成 .py 脚本交给 sys.executable 跑（打包成 exe 后 sys.executable 是程序自己而非 Python，
     跑 .py 必报非法参数秒退）。改为通过 ShellExecuteExW("runas") 重新启动【自身程序】并传入专用参数
     --vdisplay-install-worker <job.json>（源码模式自动变为 python.exe monitor-lan.py --vdisplay-install-worker ...），
     复用 exe 内已内嵌的 vdisplay / vdisplay_setup 模块，不依赖磁盘上有 .py 源文件。
     能准确区分 UAC 被拒绝（ERROR_CANCELLED=1223）与真实安装失败，状态文件采用原子写入并记录独立 install.log。
  2. INF 编码自适应：官方 MttVDD.inf 是 UTF-16LE（带 BOM），旧代码按 UTF-8 读导致字符间全是 NUL 解析不出 Root\\MttVDD。
     新增 read_inf_text 自动识别 UTF-16LE/BE、UTF-8 BOM、GBK。
  3. 下载多通道容灾（绕过匿名 api.github.com 限流 403）：
     优先 GitHub releases/latest 重定向取 tag + expanded_assets HTML 提取真实下载链接（无需 API），
     失败再回退 api.github.com；下载 URL 支持公共加速镜像回退；全部在线通道失败时自动使用【程序内置的官方原版签名驱动包】
     （lan/drivers_vdd/vdd-x64.zip，打包时内嵌进 exe，仅 ~180KB，带 SignPath 签名）离线安装。
  4. 驱动安装与验收更准确：
     - 资产挑选严格排除 audio / x86 / arm64，避免误装虚拟声卡或 32 位驱动；
     - 先 pnputil /add-driver 发布驱动包到系统驱动库，再检查并复用已存在的同硬件 ID 设备节点（不重复建幽灵设备），
       再用 newdev.UpdateDriverForPlugAndPlayDevicesW 主动绑定驱动 + pnputil /install + /scan-devices 接力；
     - 验收同时看 GDI 显示器拓扑与 PnP 设备健康状态（CM_Get_DevNode_Status 无问题码），设备装好但尚未挂载到桌面时
       尝试主动挂载亮屏，不再把「已装好未激活」误报成安装失败。

所有外部交互（下载、跑命令、系统 API、UAC 拉起与等待）都封装在 hooks 字典里，方便在 Linux CI 上用假 hooks 完整测流程。
"""
import ctypes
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

log = logging.getLogger("vdisplay_setup")

REPO = "VirtualDrivers/Virtual-Display-Driver"
WINGET_ID = "VirtualDrivers.Virtual-Display-Driver"
RELEASES_API = "https://api.github.com/repos/%s/releases?per_page=5" % REPO
RELEASES_HTML = "https://github.com/%s/releases" % REPO
LATEST_WEB_URL = "https://github.com/%s/releases/latest" % REPO

# winget 特有退出码（已安装/已是最新，不算失败）
WINGET_ALREADY_INSTALLED = -1978335189  # 0x8A15002B
MAX_DOWNLOAD_BYTES = 150 * 1024 * 1024  # 驱动 zip 上限 150MB，防止异常超大包撑爆磁盘
HTTP_TIMEOUT = 15
DOWNLOAD_TIMEOUT = 120
WINGET_TIMEOUT = 180
PNPUTIL_TIMEOUT = 90
ELEVATED_TIMEOUT_SEC = 480  # 提权安装最长等待 8 分钟

# UAC 取消错误码
ERROR_CANCELLED = 1223
SEE_MASK_NOCLOSEPROCESS = 0x00000040
SW_HIDE = 0

_USER_AGENT = "phone-pc-monitor-vdisplay-setup/2.0"
_BROWSER_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
               "(KHTML, like Gecko) Chrome/126.0 Safari/537.36 phone-pc-monitor")

# 内置离线驱动包固定文件名（与仓库 lan/drivers_vdd/ 目录对应）
BUNDLED_ZIP_NAME = "vdd-x64.zip"

# 公共 GitHub 文件加速镜像前缀（仅在官方 github.com 直连下载失败后依次尝试；
# 驱动包内含微软强制校验签名的 MttVDD.cat，被篡改后 Windows 会拒绝安装，不会降低安全性）
_DOWNLOAD_MIRRORS = (
    "https://ghfast.top/",
    "https://gh-proxy.com/",
)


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


def pnputil_add_only_args(pnputil_path, inf_path):
    """仅将驱动包发布进 Driver Store（不触发 /install）。"""
    return [pnputil_path, "/add-driver", inf_path]


def pnputil_scan_args(pnputil_path):
    return [pnputil_path, "/scan-devices"]


def is_winget_ok_returncode(code):
    return int(code) in (0, WINGET_ALREADY_INSTALLED)


def read_inf_text(inf_path):
    """读取 INF 文本并自动识别编码（官方 MttVDD.inf 为 UTF-16LE BOM，旧版按 utf-8 读导致 NUL 分隔解析失败）。"""
    with open(inf_path, "rb") as f:
        raw = f.read()
    if raw.startswith(b"\xff\xfe") or raw.startswith(b"\xfe\xff"):
        try:
            return raw.decode("utf-16")
        except UnicodeDecodeError:
            pass
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw.decode("utf-8-sig", errors="replace")
    # 无 BOM 但 NUL 字节较多：按 UTF-16LE 处理
    sample = raw[:512]
    if sample and sample.count(b"\x00") / float(len(sample)) > 0.2:
        try:
            return raw.decode("utf-16-le", errors="replace")
        except Exception:
            pass
    for enc in ("utf-8", "gbk", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def parse_inf_hardware_id(inf_text):
    """从 INF 内容解析根枚举硬件 ID（形如 Root\\MttVDD 之类）。

    做法：去掉行尾分号注释、去掉残留的 NUL 字符（防 UTF-16 误读后混入 \\x00），
    优先找 Root\\ 开头的硬件 ID，其次 Manufacturer Models 段逗号后的硬件 ID，最后含 IddCx 的 ID。
    返回字符串，找不到返回 None。
    """
    if not inf_text:
        return None
    text_clean = inf_text.replace("\x00", "")
    cleaned_lines = []
    for line in text_clean.splitlines():
        pos = line.find(";")
        if pos != -1:
            line = line[:pos]
        if line.strip():
            cleaned_lines.append(line)
    text = "\n".join(cleaned_lines)
    candidates = re.findall(r"Root\\[A-Za-z0-9_.\-]+(?:\\[A-Za-z0-9_.\-]+)?", text, flags=re.I)
    for c in candidates:
        if not c.lower().startswith("root\\system"):
            return c
    # 兼容不带 Root\ 前缀的根枚举硬件 ID（Models 段形如 %DeviceName%=Install, MttVDD）
    m_model = re.search(r"^\s*%[^%]+%\s*=\s*[^,\r\n]+,\s*([A-Za-z0-9_][A-Za-z0-9_.\\\-]{1,80})\s*$",
                        text, flags=re.M)
    if m_model:
        return m_model.group(1)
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
    """从 GitHub Releases 结构里挑选 Windows x64 显示驱动 zip（严格排除控制面板、虚拟声卡与 ARM64/x86 包）。"""
    for rel in releases_json or []:
        if rel.get("draft") or rel.get("prerelease"):
            continue
        assets = rel.get("assets") or []
        scored = []
        for a in assets:
            nm = str(a.get("name", "")).lower()
            url = a.get("browser_download_url")
            if not url or not nm.endswith(".zip"):
                continue
            # 排除 ARM64、32 位 x86、音频驱动与纯控制面板包
            if any(k in nm for k in ("arm64", "aarch64", "x86", "audio", "microphone", "control", "vdc", "gui")):
                continue
            # "vdc" 或 "app" 注意 x64 文件名里不会误含，"app" 单独用 "-app" / ".app" 判断
            if ".app." in nm or nm.startswith("app"):
                continue
            if "vad" in nm.split(".")[0].lower() and "display" not in nm and "vdd" not in nm:
                continue
            score = 0
            if "displaydriver" in nm.replace("-", "").replace("_", "").replace(".", "") or "vdd" in nm:
                score += 12
            if "driver" in nm:
                score += 6
            if "signed" in nm:
                score += 4
            if "x64" in nm or "64" in nm:
                score += 5
            if "only" in nm:
                score += 2
            if score >= 6:
                scored.append((score, a["name"], url, int(a.get("size", 0) or 0)))
        if scored:
            scored.sort(key=lambda x: (-x[0], x[1]))
            _, name, url, size = scored[0]
            return {"name": name, "url": url, "size": size, "tag": rel.get("tag_name", "")}
    return None


def parse_assets_from_expanded_html(html, tag):
    """从 GitHub releases/expanded_assets/<tag> 的 HTML 片段提取资产列表（不依赖 api.github.com）。"""
    if not html:
        return []
    prefix = "https://github.com/%s/releases/download/%s/" % (REPO, tag)
    found = []
    seen = set()
    # 匹配形如 href="/VirtualDrivers/Virtual-Display-Driver/releases/download/26.12.3/xxx.zip" 的链接
    for m in re.finditer(r'href="([^"]*?/releases/download/[^"]+)"', html):
        href = m.group(1)
        if href.startswith("http://") or href.startswith("https://"):
            full = href
        elif href.startswith("/"):
            full = "https://github.com" + href
        else:
            full = prefix + href
        full = full.split("?")[0]
        if full in seen:
            continue
        seen.add(full)
        name = full.rstrip("/").split("/")[-1]
        found.append({"name": name, "browser_download_url": full, "size": 0})
    return found


def build_download_candidates(url):
    """给定原始下载 URL，返回按优先级排列的候选下载 URL 列表（官方直连优先，镜像兜底）。"""
    if not url:
        return []
    out = [url]
    if url.startswith("https://github.com/"):
        for m in _DOWNLOAD_MIRRORS:
            cand = m + url
            if cand not in out:
                out.append(cand)
    return out


def find_inf_file(files):
    """在解压出的文件里挑 INF（优先 MttVDD / vdd / display 主驱动，排除音频和 USB 附件 INF）。"""
    infs = [f for f in files if f.lower().endswith(".inf")]
    if not infs:
        return None

    def rank(f):
        low = f.lower().replace("\\", "/").split("/")[-1]
        s = 0
        if "mttvdd" in low:
            s += 20
        if "vdd" in low:
            s += 6
        if "display" in low:
            s += 4
        if "driver" in low:
            s += 1
        if "usb" in low:
            s -= 8
        if "audio" in low or "vad" in low or "mic" in low:
            s -= 30
        return (-s, len(f), f)
    return sorted(infs, key=rank)[0]


def quote_windows_args(args):
    """按 Windows C 运行时参数解析规则把参数列表转义为一个命令行参数字符串。"""
    out = []
    for a in args:
        a = str(a)
        if not a:
            out.append('""')
            continue
        if not any(ch in a for ch in (' ', '\t', '"')):
            out.append(a)
            continue
        res = '"'
        bs = 0
        for ch in a:
            if ch == "\\":
                bs += 1
            elif ch == '"':
                res += "\\" * (bs * 2 + 1) + '"'
                bs = 0
            else:
                if bs:
                    res += "\\" * bs
                    bs = 0
                res += ch
        if bs:
            res += "\\" * (bs * 2)
        res += '"'
        out.append(res)
    return " ".join(out)


def _find_main_script():
    main_mod = sys.modules.get("__main__")
    cand = getattr(main_mod, "__file__", None) if main_mod else None
    if cand and cand.lower().endswith(".py") and os.path.isfile(cand):
        return os.path.abspath(cand)
    cand2 = os.path.join(os.path.dirname(os.path.abspath(__file__)), "monitor-lan.py")
    return os.path.abspath(cand2)


def build_elevated_command(job_path, frozen=None, executable=None, main_script=None):
    """构造提权子进程命令：exe 模式启动程序自身；源码模式启动 python.exe monitor-lan.py。

    返回 (exe_path, params_str, full_cmd_list)。
    """
    is_frozen = bool(getattr(sys, "frozen", False)) if frozen is None else bool(frozen)
    exe = executable or sys.executable
    tail = ["--vdisplay-install-worker", os.path.abspath(job_path)]
    if is_frozen:
        full = [exe] + tail
    else:
        script = main_script or _find_main_script()
        full = [exe, script] + tail
    return exe, quote_windows_args(full[1:]), full


def write_json_atomic(path, data):
    """原子写入 JSON 文件（先写临时文件再 os.replace），防止主进程读到半截 JSON。"""
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = "%s.tmp.%d" % (path, os.getpid())
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
        f.flush()
    os.replace(tmp, path)


def default_bundled_driver_zip():
    """返回打包或源码目录中内置的官方驱动 zip 路径（不存在返回 None）。"""
    cands = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        cands.append(os.path.join(meipass, "drivers_vdd", BUNDLED_ZIP_NAME))
    cands.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), "drivers_vdd", BUNDLED_ZIP_NAME))
    for p in cands:
        if p and os.path.isfile(p) and zipfile.is_zipfile(p):
            return os.path.abspath(p)
    return None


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


def default_os_build():
    if sys.platform == "win32":
        try:
            return int(sys.getwindowsversion().build)
        except Exception:
            return 19045
    return 19045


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


class _GUID(ctypes.Structure):
    _fields_ = [("Data1", ctypes.c_uint32), ("Data2", ctypes.c_uint16),
                ("Data3", ctypes.c_uint16), ("Data4", ctypes.c_uint8 * 8)]


class _SP_DEVINFO_DATA(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_uint32), ("ClassGuid", _GUID),
                ("DevInst", ctypes.c_uint32), ("Reserved", ctypes.c_void_p)]


def _display_class_guid():
    # DISPLAY class GUID: {4D36E968-E325-11CE-BFC1-08002BE10318}
    return _GUID(0x4D36E968, 0xE325, 0x11CE,
                 (ctypes.c_uint8 * 8)(0xBF, 0xC1, 0x08, 0x00, 0x2B, 0xE1, 0x03, 0x18))


def default_create_root_devnode(hardware_id):
    """用系统 setupapi.dll 创建根枚举设备节点（微软「Installing a Root-Enumerated Driver」标准步骤）。"""
    if sys.platform != "win32":
        raise InstallError("仅 Windows 支持创建显示设备节点")
    setupapi = ctypes.WinDLL("setupapi", use_last_error=True)

    setupapi.SetupDiCreateDeviceInfoList.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    setupapi.SetupDiCreateDeviceInfoList.restype = ctypes.c_void_p
    setupapi.SetupDiCreateDeviceInfoW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.POINTER(_GUID),
                                                ctypes.c_wchar_p, ctypes.c_void_p, ctypes.c_uint32,
                                                ctypes.POINTER(_SP_DEVINFO_DATA)]
    setupapi.SetupDiCreateDeviceInfoW.restype = wintypes.BOOL
    setupapi.SetupDiSetDeviceRegistryPropertyW.argtypes = [ctypes.c_void_p, ctypes.POINTER(_SP_DEVINFO_DATA),
                                                         wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
    setupapi.SetupDiSetDeviceRegistryPropertyW.restype = wintypes.BOOL
    setupapi.SetupDiCallClassInstaller.argtypes = [wintypes.UINT, ctypes.c_void_p, ctypes.POINTER(_SP_DEVINFO_DATA)]
    setupapi.SetupDiCallClassInstaller.restype = wintypes.BOOL
    setupapi.SetupDiDestroyDeviceInfoList.argtypes = [ctypes.c_void_p]
    setupapi.SetupDiDestroyDeviceInfoList.restype = wintypes.BOOL

    guid = _display_class_guid()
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
        buf = ctypes.create_string_buffer(raw)
        if not setupapi.SetupDiSetDeviceRegistryPropertyW(hdev, ctypes.byref(info), 1, buf, len(raw)):
            raise InstallError("写入硬件 ID 失败 (err=%d)" % ctypes.get_last_error())
        # DIF_REGISTERDEVICE = 0x00000019
        if not setupapi.SetupDiCallClassInstaller(0x00000019, hdev, ctypes.byref(info)):
            raise InstallError("DIF_REGISTERDEVICE 注册设备节点失败 (err=%d)" % ctypes.get_last_error())
    finally:
        setupapi.SetupDiDestroyDeviceInfoList(hdev)
    return True


def _enum_display_hardware_ids():
    """枚举当前系统中 Display 类设备节点的硬件 ID 列表，返回 [(hwid_list, devinst), ...]。仅 Windows 调用。"""
    result = []
    if sys.platform != "win32":
        return result
    setupapi = ctypes.WinDLL("setupapi", use_last_error=True)
    setupapi.SetupDiGetClassDevsW.argtypes = [ctypes.POINTER(_GUID), wintypes.LPCWSTR, wintypes.HWND, wintypes.DWORD]
    setupapi.SetupDiGetClassDevsW.restype = ctypes.c_void_p
    setupapi.SetupDiEnumDeviceInfo.argtypes = [ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_SP_DEVINFO_DATA)]
    setupapi.SetupDiEnumDeviceInfo.restype = wintypes.BOOL
    setupapi.SetupDiGetDeviceRegistryPropertyW.argtypes = [
        ctypes.c_void_p, ctypes.POINTER(_SP_DEVINFO_DATA), wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    setupapi.SetupDiGetDeviceRegistryPropertyW.restype = wintypes.BOOL
    setupapi.SetupDiDestroyDeviceInfoList.argtypes = [ctypes.c_void_p]
    setupapi.SetupDiDestroyDeviceInfoList.restype = wintypes.BOOL

    guid = _display_class_guid()
    DIGCF_PRESENT = 0x00000002
    hdev = setupapi.SetupDiGetClassDevsW(ctypes.byref(guid), None, None, DIGCF_PRESENT)
    invalid = ctypes.c_void_p(-1).value
    if not hdev or hdev == invalid:
        return result
    try:
        idx = 0
        while idx < 128:
            info = _SP_DEVINFO_DATA()
            info.cbSize = ctypes.sizeof(_SP_DEVINFO_DATA)
            if not setupapi.SetupDiEnumDeviceInfo(hdev, idx, ctypes.byref(info)):
                break
            reg_type = wintypes.DWORD(0)
            required = wintypes.DWORD(0)
            buf = ctypes.create_string_buffer(4096)
            ok = setupapi.SetupDiGetDeviceRegistryPropertyW(
                hdev, ctypes.byref(info), 1, ctypes.byref(reg_type), buf, len(buf), ctypes.byref(required))
            hwids = []
            if ok:
                raw = buf.raw[:int(required.value)] if required.value else buf.raw
                txt = raw.decode("utf-16-le", errors="replace")
                hwids = [s for s in txt.split("\x00") if s]
            result.append((hwids, int(info.DevInst)))
            idx += 1
    finally:
        setupapi.SetupDiDestroyDeviceInfoList(hdev)
    return result


def default_find_root_devnode(hardware_id):
    """检查系统里是否已存在指定硬件 ID 的显示设备节点（防止每次重试重复创建一堆坏节点）。"""
    if sys.platform != "win32" or not hardware_id:
        return False
    try:
        target = hardware_id.lower()
        for hwids, _devinst in _enum_display_hardware_ids():
            if any(h.lower() == target for h in hwids):
                return True
    except Exception as e:
        log.warning("枚举显示设备节点失败（视为不存在）: %s", e)
    return False


def default_update_driver_for_hwid(hardware_id, inf_path):
    """调用系统 newdev.dll 的 UpdateDriverForPlugAndPlayDevicesW 主动把驱动绑定到目标硬件 ID。"""
    if sys.platform != "win32":
        return False, "非 Windows 系统"
    try:
        newdev = ctypes.WinDLL("newdev", use_last_error=True)
        newdev.UpdateDriverForPlugAndPlayDevicesW.argtypes = [
            wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(wintypes.BOOL)]
        newdev.UpdateDriverForPlugAndPlayDevicesW.restype = wintypes.BOOL
        reboot = wintypes.BOOL(False)
        INSTALLFLAG_FORCE = 0x00000001
        ok = newdev.UpdateDriverForPlugAndPlayDevicesW(None, hardware_id, os.path.abspath(inf_path),
                                                       INSTALLFLAG_FORCE, ctypes.byref(reboot))
        err = ctypes.get_last_error()
        detail = "ok" if ok else ("UpdateDriverForPlugAndPlayDevicesW 返回错误 0x%08X (%d)" % (err & 0xFFFFFFFF, err))
        return bool(ok), detail
    except Exception as e:
        return False, "调用 newdev 接口异常: %s" % e


def default_driver_device_status(hardware_id):
    """查询目标硬件 ID 的 PnP 设备节点安装健康状态：{found, started, problem}。

    problem == 0 表示设备管理器里没有黄色感叹号（CM_PROB_NONE），即驱动已正常安装加载。
    """
    out = {"found": False, "started": False, "problem": 0}
    if sys.platform != "win32" or not hardware_id:
        return out
    try:
        target = hardware_id.lower()
        matched = None
        for hwids, devinst in _enum_display_hardware_ids():
            if any(h.lower() == target for h in hwids):
                matched = devinst
                break
        if matched is None:
            return out
        out["found"] = True
        cfg = ctypes.WinDLL("cfgmgr32", use_last_error=True)
        cfg.CM_Get_DevNode_Status.argtypes = [
            ctypes.POINTER(wintypes.ULONG), ctypes.POINTER(wintypes.ULONG), wintypes.DWORD, wintypes.ULONG]
        cfg.CM_Get_DevNode_Status.restype = wintypes.DWORD
        status = wintypes.ULONG(0)
        problem = wintypes.ULONG(0)
        rc = cfg.CM_Get_DevNode_Status(ctypes.byref(status), ctypes.byref(problem), matched, 0)
        if rc == 0:  # CR_SUCCESS
            out["started"] = bool(status.value & 0x00000008)  # DN_STARTED
            out["problem"] = int(problem.value)
    except Exception as e:
        log.warning("查询设备状态异常: %s", e)
    return out


def default_run(cmd, timeout=120):
    """静默执行命令行（不弹黑窗口），返回 (returncode, 输出末尾文本)。"""
    kwargs = {"stdout": subprocess.PIPE, "stderr": subprocess.STDOUT,
              "timeout": timeout, "errors": "replace"}
    kwargs["encoding"] = "mbcs" if sys.platform == "win32" else "utf-8"
    if sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        p = subprocess.run(cmd, **kwargs)
        return int(p.returncode), (p.stdout or "")[-2000:]
    except subprocess.TimeoutExpired:
        return -999, "执行超时（%d 秒）" % timeout
    except Exception as e:
        return -998, str(e)


def default_fetch_json(url, timeout=HTTP_TIMEOUT):
    req = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT,
                                               "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def default_fetch_page(url, timeout=HTTP_TIMEOUT):
    """请求网页并跟随重定向，返回 (final_url, html_text)（用于 releases/latest 与 expanded_assets）。"""
    req = urllib.request.Request(url, headers={"User-Agent": _BROWSER_UA,
                                               "Accept": "text/html,application/xhtml+xml,*/*"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read(2 * 1024 * 1024)
        final_url = resp.geturl()
        charset = "utf-8"
        ct = resp.headers.get("Content-Type", "") or ""
        m = re.search(r"charset=([A-Za-z0-9_\-]+)", ct, re.I)
        if m:
            charset = m.group(1)
        return final_url, raw.decode(charset, errors="replace")


def default_download(url, dest_path, timeout=DOWNLOAD_TIMEOUT):
    req = urllib.request.Request(url, headers={"User-Agent": _BROWSER_UA})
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


# ---- Win32 ShellExecuteExW runas 提权接口 ----

class _SHELLEXECUTEINFOW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("fMask", wintypes.ULONG),
        ("hwnd", wintypes.HWND),
        ("lpVerb", wintypes.LPCWSTR),
        ("lpFile", wintypes.LPCWSTR),
        ("lpParameters", wintypes.LPCWSTR),
        ("lpDirectory", wintypes.LPCWSTR),
        ("nShow", ctypes.c_int),
        ("hInstApp", wintypes.HINSTANCE),
        ("lpIDList", ctypes.c_void_p),
        ("lpClass", wintypes.LPCWSTR),
        ("hkeyClass", wintypes.HKEY),
        ("dwHotKey", wintypes.DWORD),
        ("hIcon", ctypes.c_void_p),
        ("hProcess", wintypes.HANDLE),
    ]


def default_launch_runas(exe_path, params_str, work_dir=None):
    """用 ShellExecuteExW lpVerb='runas' 触发系统 UAC 并启动提权进程（不经 PowerShell，无引号拼接坑）。

    返回 (ok, process_handle_or_None, error_code)。
    用户点「否」或关闭 UAC 弹窗时：ok=False, error_code=1223 (ERROR_CANCELLED)。
    """
    if sys.platform != "win32":
        return False, None, -1
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    shell32.ShellExecuteExW.argtypes = [ctypes.POINTER(_SHELLEXECUTEINFOW)]
    shell32.ShellExecuteExW.restype = wintypes.BOOL

    info = _SHELLEXECUTEINFOW()
    info.cbSize = ctypes.sizeof(_SHELLEXECUTEINFOW)
    info.fMask = SEE_MASK_NOCLOSEPROCESS
    info.hwnd = None
    info.lpVerb = "runas"
    info.lpFile = exe_path
    info.lpParameters = params_str
    info.lpDirectory = work_dir if (work_dir and os.path.isdir(work_dir)) else None
    info.nShow = SW_HIDE
    ctypes.set_last_error(0)
    ok = shell32.ShellExecuteExW(ctypes.byref(info))
    err = ctypes.get_last_error()
    if not ok:
        if not err:
            err = int(info.hInstApp or 0)
        return False, None, err
    hproc = info.hProcess
    if not hproc:
        # 极少数 shell 下不返回句柄：视为已启动但只能按超时/状态文件判断
        return True, None, 0
    return True, hproc, 0


def default_wait_process_handle(hprocess, timeout_ms):
    """返回 True 表示进程已退出，False 表示仍在运行。"""
    if not hprocess or sys.platform != "win32":
        return False
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    rc = kernel32.WaitForSingleObject(hprocess, int(timeout_ms))
    return rc == 0x00000000  # WAIT_OBJECT_0


def default_close_handle(hprocess):
    if not hprocess or sys.platform != "win32":
        return
    try:
        ctypes.WinDLL("kernel32", use_last_error=True).CloseHandle(wintypes.HANDLE(hprocess))
    except Exception:
        pass


def _ensure_file_log(log_file):
    """给 vdisplay_setup logger 挂一个独立的 UTF-8 文件日志（幂等），返回是否成功挂上。"""
    try:
        os.makedirs(os.path.dirname(os.path.abspath(log_file)), exist_ok=True)
        abs_target = os.path.abspath(log_file)
        for h in log.handlers:
            if getattr(h, "_pcm_vd_logfile", None) == abs_target:
                return True
        fh = logging.FileHandler(abs_target, encoding="utf-8")
        fh._pcm_vd_logfile = abs_target
        fh.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s"))
        fh.setLevel(logging.INFO)
        log.addHandler(fh)
        if log.level > logging.INFO or log.level == logging.NOTSET:
            log.setLevel(logging.INFO)
        log.propagate = True
        return True
    except Exception as e:
        try:
            logging.getLogger(__name__).warning("无法创建安装日志文件 %s: %s", log_file, e)
        except Exception:
            pass
        return False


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
        self.log_file = ""
        self._listeners = []
        self._current_hwid = ""
        self.work_dir = work_dir or os.path.join(
            os.environ.get("ProgramData", tempfile.gettempdir()), "PhonePCMonitor", "drivers")

    # ---- 查询 ----

    def snapshot(self):
        with self._lock:
            return {
                "type": "vdisplay_install_progress",
                "state": self.state, "stage": self.stage, "message": self.message,
                "percent": int(self.percent), "running": bool(self._running),
                "last_error": self.last_error, "log_file": self.log_file,
            }

    def add_listener(self, fn):
        self._listeners.append(fn)

    def _emit(self, state=None, stage=None, message=None, percent=None, last_error=None, running=None):
        with self._lock:
            if running is not None:
                self._running = bool(running)
            if state is not None:
                self.state = state
            if stage is not None:
                self.stage = stage
            if message is not None:
                self.message = message
                self.logs.append(message)
                self.logs = self.logs[-60:]
            if percent is not None:
                # 进度只允许单调不减（失败后由失败消息说明）
                self.percent = max(int(self.percent), int(percent))
            if last_error is not None:
                self.last_error = last_error
            snap = {
                "type": "vdisplay_install_progress",
                "state": self.state, "stage": self.stage, "message": self.message,
                "percent": int(self.percent), "running": bool(self._running),
                "last_error": self.last_error, "log_file": self.log_file,
            }
        log.info("[虚拟屏驱动安装] %s (%s%%) state=%s stage=%s", snap["message"], snap["percent"],
                 snap["state"], snap["stage"])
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
        try:
            os.makedirs(self.work_dir, exist_ok=True)
            _ensure_file_log(os.path.join(self.work_dir, "install.log"))
            self.log_file = os.path.join(self.work_dir, "install.log")
        except Exception:
            pass
        if self.has_virtual_output():
            self._emit(state="success", stage="done", message="已检测到虚拟显示驱动，无需重复安装",
                       percent=100, last_error="")
            return False, "已经装好驱动了，可以直接启用插槽", False

        admin = self.is_admin()
        if not admin and not allow_uac:
            msg = ("当前电脑端是【普通用户权限】运行，安装驱动需要管理员权限。\n"
                   "方案一（最快）：点下方「弹窗提权安装」，Windows 会在电脑屏幕上弹一次蓝色确认框，点「是」即可（无需重启主程序）；\n"
                   "方案二（推荐以后省心）：在电脑上右键 phone-pc-monitor.exe →「以管理员身份运行」一次，再点这里就能全程静默安装。")
            self._emit(state="need_elevation", stage="check_admin", message=msg, percent=0, last_error="")
            return True, msg, True

        if not admin and allow_uac:
            return self._start_elevated_subprocess(force_zip=force_zip)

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
                self._emit(state="success", stage="done",
                           message=msg or "虚拟屏驱动安装成功！现在可以点击插槽「启用」", percent=100, last_error="", running=False)
            else:
                self._emit(state="failed", stage="failed", message="驱动安装未完成：" + msg, last_error=msg, running=False)
        except Exception as e:
            log.exception("驱动安装异常")
            self._emit(state="failed", stage="failed", message="驱动安装异常：" + str(e), last_error=str(e), running=False)

    def _install_sync(self, force_zip=False, allow_winget=True):
        """同步安装（在 worker 线程或提权 worker 进程里跑）。返回 (ok, msg)。"""
        self._emit(state="running", stage="precheck", message="检查运行环境与系统架构…", percent=2, last_error="")
        import platform
        if self._h("platform_check", lambda: sys.platform)() != "win32":
            return False, "虚拟屏驱动仅支持 Windows 10 1903+ / Windows 11"
        arch_raw = str(self._h("machine", lambda: platform.machine)())
        arch = arch_raw.lower()
        if arch not in ("amd64", "x86_64"):
            return False, "当前 CPU 架构为 %s，自动安装包面向 x64；请到官方页面下载对应架构版本" % arch_raw
        build = int(self._h("os_build", default_os_build)() or 0)
        if build and build < 18362:
            return False, ("当前 Windows 版本过旧（Build %d），IddCx 虚拟显示驱动需要 Windows 10 1903（Build 18362）及以上。"
                           "请升级系统后再使用虚拟屏。" % build)
        log.info("预检通过: platform=win32 arch=%s build=%s frozen=%s", arch_raw, build, getattr(sys, "frozen", False))

        if not force_zip and allow_winget:
            wg = self.find_winget()
            if wg:
                self._emit(stage="winget", message="检测到 winget，正在通过官方源尝试安装（失败会自动换驱动包直装）…", percent=6)
                runner = self._h("run", default_run)
                code, out = runner(winget_install_args(wg), WINGET_TIMEOUT)
                log.info("winget exit=%s out=%s", code, (out or "")[-500:])
                if is_winget_ok_returncode(code):
                    self._emit(stage="verify", message="winget 安装命令执行完成，正在检查虚拟显示器…", percent=35)
                    self._current_hwid = r"Root\MttVDD"
                    if self._poll_virtual_ready(timeout=20):
                        return True, "虚拟显示驱动安装成功（winget 官方源）"
                    self._emit(stage="winget_fallback", message="winget 已执行但虚拟屏尚未就绪，自动改用官方驱动包直接安装…", percent=36)
                else:
                    self._emit(stage="winget_fallback",
                               message="winget 未成功（代码 %s），自动改用官方驱动包直接安装…" % code, percent=36)
            else:
                self._emit(stage="download", message="电脑未安装 winget，使用官方驱动包直接安装（包体很小仅约 0.2MB）…", percent=8)

        # ---- 路径 B：驱动 ZIP + pnputil + SetupAPI + newdev ----
        return self._install_zip_path()

    def _resolve_online_asset(self):
        """多通道解析最新驱动 zip 资产信息。返回 (asset_or_None, diagnostics_list)。"""
        diags = []
        fetch_json_hooked = "fetch_json" in self.hooks
        fetch_page_hooked = "fetch_page" in self.hooks

        # 通道 A：网页发现（releases/latest 重定向 + expanded_assets HTML），绕开 api.github.com 匿名 403 限流。
        # 默认真实环境优先跑；若测试只注入了 fetch_json hook 而未注入 fetch_page，则尊重测试只走 fetch_json。
        if fetch_page_hooked or not fetch_json_hooked:
            fetch_page = self._h("fetch_page", default_fetch_page)
            try:
                final_url, _ = fetch_page(LATEST_WEB_URL, HTTP_TIMEOUT)
                tag = str(final_url or "").rstrip("/").split("/")[-1].strip()
                if tag and tag.lower() != "latest":
                    ea_url = "https://github.com/%s/releases/expanded_assets/%s" % (REPO, tag)
                    _u2, html = fetch_page(ea_url, HTTP_TIMEOUT)
                    assets = parse_assets_from_expanded_html(html, tag)
                    rels = [{"tag_name": tag, "draft": False, "prerelease": False, "assets": assets}]
                    asset = choose_driver_asset(rels)
                    if asset:
                        log.info("网页通道解析到驱动包: tag=%s name=%s url=%s", tag, asset["name"], asset["url"])
                        return asset, diags
                    diags.append("网页通道未在 %s 资产列表中找到 x64 显示驱动 zip（共 %d 个资产）" % (tag, len(assets)))
                else:
                    diags.append("网页通道未从重定向地址解析出版本号: %s" % final_url)
            except Exception as e:
                diags.append("网页通道查询异常: %s" % e)
                log.warning("网页发现通道失败: %s", e)

        # 通道 B：官方 GitHub Releases REST API（或测试注入的 fetch_json hook）
        fetch_json = self._h("fetch_json", default_fetch_json)
        try:
            releases = fetch_json(RELEASES_API, HTTP_TIMEOUT)
            asset = choose_driver_asset(releases)
            if asset:
                log.info("API 通道解析到驱动包: tag=%s name=%s url=%s", asset.get("tag"), asset["name"], asset["url"])
                return asset, diags
            diags.append("API 返回的最新 Release 中未找到 x64 显示驱动 zip")
        except Exception as e:
            diags.append("GitHub API 查询失败: %s" % e)
            log.warning("API 查询通道失败: %s", e)
        return None, diags

    def _install_zip_path(self):
        download = self._h("download", default_download)
        work = self.work_dir
        os.makedirs(work, exist_ok=True)

        self._emit(stage="metadata", message="正在查找官方 x64 驱动包（网页直连优先，不受 API 限流影响）…", percent=15)
        asset, diags = self._resolve_online_asset()
        for d in diags:
            log.info("通道信息: %s", d)

        zip_path = os.path.join(work, "vdd-driver.zip")
        used_source = ""
        download_errors = list(diags)

        if asset:
            urls = build_download_candidates(asset["url"])
            for idx, url in enumerate(urls):
                self._emit(stage="download",
                           message=("正在下载驱动包 %s（官方直连）…" % asset["name"]) if idx == 0
                           else "官方直连下载较慢，尝试加速镜像源下载驱动包…",
                           percent=18 + min(idx, 2) * 4)
                try:
                    size = download(url, zip_path, DOWNLOAD_TIMEOUT if idx == 0 else 60)
                    used_source = asset["name"]
                    log.info("下载成功 from %s (%d bytes)", url, size)
                    break
                except Exception as e:
                    download_errors.append("下载 %s 失败: %s" % (url, e))
                    log.warning("下载失败 url=%s err=%s", url, e)
            else:
                zip_path_ok = False

        if not used_source:
            # 全部在线通道失败 → 回退内置官方签名驱动包离线安装
            bundled = self._h("bundled_zip", default_bundled_driver_zip)()
            if bundled and os.path.isfile(bundled):
                try:
                    size = os.path.getsize(bundled)
                    shutil.copyfile(bundled, zip_path)
                    used_source = "程序内置官方签名驱动包（离线兜底）"
                    self._emit(stage="download",
                               message="在线下载通道暂不可用，已自动启用内置的官方签名驱动包进行离线安装…", percent=48)
                    log.info("启用内置离线驱动包: %s (%d bytes)", bundled, size)
                except Exception as e:
                    download_errors.append("复制内置离线包失败: %s" % e)
                    used_source = ""

        if not used_source:
            detail = "；".join(download_errors[-3:])[-260:]
            return False, ("驱动包下载失败（已尝试官方网页源、GitHub API、加速镜像与内置离线包）：%s\n"
                           "若电脑访问 GitHub 受限，可稍后重试或检查网络。" % (detail or "网络连接异常"))

        size = os.path.getsize(zip_path)
        self._emit(stage="extract", message="驱动包就绪（%.2f MB），正在解压并读取驱动信息…" % (size / 1048576.0), percent=52)
        pkg_dir = os.path.join(work, "pkg")
        # 清空旧的解压目录，避免旧版本文件干扰 find_inf_file
        if os.path.isdir(pkg_dir):
            try:
                shutil.rmtree(pkg_dir)
            except Exception:
                pass
        try:
            files = safe_extract_zip(zip_path, pkg_dir)
        except InstallError as e:
            return False, "驱动包解压安全检查未通过：%s" % e
        except Exception as e:
            return False, "驱动包解压失败：%s" % e
        inf = find_inf_file(files)
        if not inf:
            return False, "下载的压缩包里没有 .inf 驱动文件（可能选到了纯控制面板包）：%s" % used_source
        try:
            inf_text = read_inf_text(inf)
        except Exception as e:
            return False, "读取 INF 文件失败：%s" % e
        hwid = parse_inf_hardware_id(inf_text)
        if not hwid:
            return False, "未能从 INF 文件解析出显示驱动硬件 ID（文件 %s）" % os.path.basename(inf)
        self._current_hwid = hwid
        log.info("选用 INF=%s hwid=%s", inf, hwid)

        return self._install_driver_with_inf(inf, hwid, used_source)

    def _install_driver_with_inf(self, inf, hwid, source_label):
        runner = self._h("run", default_run)
        pnputil = self._h("pnputil", default_pnputil)()

        # 1) 先把签名驱动包发布进系统 Driver Store（Windows 会自动校验 .cat 签名）
        self._emit(stage="pnputil", message="正在将驱动包注册到系统驱动库（Windows 校验数字签名）…", percent=62)
        code_add, out_add = runner(pnputil_add_only_args(pnputil, inf), PNPUTIL_TIMEOUT)
        log.info("pnputil add-driver exit=%s out=%s", code_add, (out_add or "")[-400:])
        sig_hint = ""
        low_out = (out_add or "").lower()
        if any(k in low_out for k in ("0xe0000247", "signature", "签名")) and code_add != 0:
            sig_hint = "（注意：系统返回驱动签名相关提示）"

        # 2) 检查并创建设备节点（已存在则复用，避免每次重试多出一个黄色感叹号幽灵设备）
        exists = False
        try:
            exists = bool(self._h("find_devnode", default_find_root_devnode)(hwid))
        except Exception as e:
            log.warning("find_devnode 异常: %s", e)
        if exists:
            self._emit(stage="devnode", message="系统中已存在虚拟显示设备节点，直接复用并更新驱动…", percent=68)
        else:
            self._emit(stage="devnode", message="正在创建虚拟显示设备节点（%s）…" % hwid, percent=68)
            try:
                self._h("create_devnode", default_create_root_devnode)(hwid)
            except Exception as e:
                return False, "创建设备节点失败（请确认提权安装时点了「是」，或以管理员身份运行主程序）：%s" % e

        # 3) 绑定驱动：newdev UpdateDriverForPlugAndPlayDevicesW + pnputil /install + 总线扫描
        self._emit(stage="pnputil", message="正在绑定并安装虚拟显示驱动…", percent=78)
        try:
            bind_ok, bind_detail = self._h("bind_driver", default_update_driver_for_hwid)(hwid, inf)
            log.info("bind_driver ok=%s detail=%s", bind_ok, bind_detail)
        except Exception as e:
            bind_ok, bind_detail = False, str(e)
            log.warning("bind_driver 异常: %s", e)

        code, out = runner(pnputil_install_args(pnputil, inf), PNPUTIL_TIMEOUT)
        log.info("pnputil /install exit=%s out=%s", code, (out or "")[-400:])
        if code != 0 and not bind_ok:
            log.warning("pnputil /install 非零且 bind 未成功，继续触发总线扫描并检查设备状态")
        try:
            runner(pnputil_scan_args(pnputil), 60)
        except Exception:
            pass

        # 4) 验收：GDI 虚拟显示器出现，或 PnP 设备已健康就绪（必要时主动挂载桌面）
        self._emit(stage="verify", message="正在确认虚拟显示器已被系统识别…", percent=90)
        if self._poll_virtual_ready(timeout=30):
            if self.has_virtual_output():
                return True, "虚拟显示驱动安装成功（已识别到虚拟显示器，来源：%s）！现在可点击下方插槽「启用」" % source_label
            # PnP 驱动健康但尚未挂上桌面：尝试主动挂载一次后回报成功
            if self._activate_pending_virtual_outputs():
                return True, "虚拟显示驱动安装成功并已挂载桌面！现在可点击下方插槽「启用」"
            return True, ("虚拟显示驱动已安装到系统（设备管理器状态正常），但桌面尚未自动挂载。"
                          "请直接点击下方插槽「启用」即可拉起；若提示找不到设备，重启一次电脑即可生效。")

        # 失败详情：检查是否 PnP 设备存在但带错误码
        st = self._driver_status(hwid)
        hint_tail = ("\n详细安装日志位置：%s（如仍失败可将此日志发给开发者排查）" % self.log_file) if self.log_file else ""
        if st.get("found"):
            prob = int(st.get("problem", 0) or 0)
            cn = _describe_problem_code(prob)
            return False, ("驱动文件已写入，但设备尚未正常工作（设备问题代码 %d：%s）。%s%s" % (prob, cn, sig_hint, hint_tail))
        if code != 0:
            return False, ("驱动安装命令返回错误码 %d：%s。%s%s" % (
                code, (out or "").strip()[-180:], sig_hint, hint_tail))
        return False, ("驱动已写入系统，但系统暂未识别到可用的虚拟显示器。建议右键主程序「以管理员身份运行」后重试一次，"
                       "或重启一次电脑后再查看。%s%s" % (sig_hint, hint_tail))

    def _driver_status(self, hwid):
        try:
            return self._h("driver_status", default_driver_device_status)(hwid or self._current_hwid or r"Root\MttVDD") or {}
        except Exception:
            return {}

    def _poll_virtual_ready(self, timeout=20):
        """轮询等待虚拟屏就绪：优先 GDI 拓扑出现虚拟显示器；若 PnP 设备已健康（problem==0）也认可。"""
        deadline = time.time() + max(1, int(timeout))
        pnp_since = None
        while time.time() < deadline:
            if self.has_virtual_output():
                return True
            st = self._driver_status(self._current_hwid)
            if st.get("found") and int(st.get("problem", 0) or 0) == 0:
                if pnp_since is None:
                    pnp_since = time.time()
                elif time.time() - pnp_since >= 4:
                    # 设备已健康安装但桌面还没自动 attach，给 4 秒缓冲后即可交由后续激活逻辑处理
                    return True
            time.sleep(1.0)
        return self.has_virtual_output()

    def _activate_pending_virtual_outputs(self):
        """对驱动已就绪但未激活的虚拟屏调用 apply_mode 挂载到桌面右侧。"""
        try:
            outs = self.backend.list_outputs() if self.backend else []
        except Exception:
            outs = []
        changed = False
        for o in outs:
            if o.get("is_virtual") and not o.get("active") and o.get("name"):
                try:
                    ok, msg = self.backend.apply_mode(o["name"], 1920, 1080, 60)
                    log.info("激活虚拟屏 %s -> %s (%s)", o["name"], ok, msg)
                    changed = True
                except Exception as e:
                    log.warning("激活虚拟屏失败: %s", e)
        if changed:
            time.sleep(2.0)
        return self.has_virtual_output()

    # ---- 提权安装（ShellExecuteExW runas 拉起自身 worker） ----

    def _start_elevated_subprocess(self, force_zip=False):
        """非管理员 + 用户同意弹 UAC：通过 ShellExecuteExW('runas') 启动自身程序并传 --vdisplay-install-worker。

        兼容打包 exe（sys.executable 就是 phone-pc-monitor.exe）与源码运行（python monitor-lan.py）。
        """
        if self._h("platform_check", lambda: sys.platform)() != "win32":
            return False, "仅 Windows 支持 UAC 提权", False
        try:
            os.makedirs(self.work_dir, exist_ok=True)
        except Exception as e:
            return False, "无法创建安装工作目录：%s" % e, False

        uniq = "%d_%d" % (os.getpid(), int(time.time() * 1000))
        status_file = os.path.join(self.work_dir, "install_status_%s.json" % uniq)
        job_path = os.path.join(self.work_dir, "install_job_%s.json" % uniq)
        log_file = os.path.join(self.work_dir, "install.log")
        self.log_file = log_file
        _ensure_file_log(log_file)
        try:
            write_json_atomic(job_path, {
                "status_file": status_file,
                "log_file": log_file,
                "force_zip": bool(force_zip),
                "allow_winget": True,
            })
        except Exception as e:
            self._emit(state="failed", stage="failed", message="准备提权任务文件失败：%s" % e, percent=self.percent)
            return False, "准备提权任务文件失败：%s" % e, False

        exe_path, params_str, full_cmd = build_elevated_command(job_path)
        log.info("准备发起 UAC 提权: exe=%s params=%s", exe_path, params_str)
        return self._run_elevated_wrapper(exe_path, params_str, status_file, log_file,
                                          work_dir=self.work_dir, job_path=job_path)

    def _run_elevated_wrapper(self, exe_path, params_str, status_file, log_file, work_dir=None, job_path=None):
        launch_fn = self._h("launch_runas", default_launch_runas)
        wait_fn = self._h("wait_process", default_wait_process_handle)
        close_fn = self._h("close_process", default_close_handle)
        timeout_sec = int(self.hooks.get("elevated_timeout", ELEVATED_TIMEOUT_SEC) or ELEVATED_TIMEOUT_SEC)

        def read_status():
            try:
                if os.path.isfile(status_file):
                    with open(status_file, "r", encoding="utf-8") as f:
                        return json.loads(f.read())
            except Exception:
                return None
            return None

        def worker():
            try:
                ok, hproc, err = launch_fn(exe_path, params_str, work_dir or self.work_dir)
            except TypeError:
                # 兼容只有两个参数的测试桩
                try:
                    ok, hproc, err = launch_fn(exe_path, params_str)
                except Exception as e:
                    ok, hproc, err = False, None, str(e)
            except Exception as e:
                ok, hproc, err = False, None, str(e)

            if not ok:
                code_int = err if isinstance(err, int) else -1
                log.warning("UAC 提权启动失败 err=%s", err)
                if code_int == ERROR_CANCELLED or err == str(ERROR_CANCELLED):
                    msg = ("你在电脑屏幕的 UAC 弹窗里点了「否」或关闭了窗口，本次安装没有执行。\n"
                           "如果是误点，请直接再点下方「弹窗提权安装」并在弹出后点「是」。")
                    self._emit(state="need_elevation", stage="uac_cancelled", message=msg,
                               percent=0, last_error="UAC cancelled (error 1223)", running=False)
                else:
                    msg = ("请求管理员权限失败（Windows 错误码 %s）。\n"
                           "备选办法：在电脑上右键 phone-pc-monitor.exe →「以管理员身份运行」启动本程序后，再点安装即可免弹窗。" % err)
                    self._emit(state="failed", stage="failed", message=msg, percent=0,
                               last_error="ShellExecuteEx runas failed: %s" % err, running=False)
                self._cleanup_temp_files(job_path, status_file)
                return

            # 子进程已拉起：轮询等待句柄退出并读取原子状态文件转发进度
            deadline = time.time() + timeout_sec
            last_key = None
            exited = (hproc is None)  # 无句柄时退化为按状态文件终态判断
            try:
                while time.time() < deadline:
                    if hproc is not None:
                        try:
                            exited = bool(wait_fn(hproc, 500))
                        except Exception:
                            exited = True
                    else:
                        time.sleep(0.8)
                        # 无句柄模式兜底：超时判定在循环尾部
                    d = read_status()
                    if d:
                        key = (d.get("stage"), d.get("percent"), d.get("state"), d.get("message"))
                        if key != last_key and d.get("state") != "success":
                            last_key = key
                            st = d.get("state", "running")
                            if st not in ("running", "need_elevation"):
                                st = "running"
                            self._emit(state=st, stage=d.get("stage") or "running",
                                       message=d.get("message") or "正在安装驱动…",
                                       percent=d.get("percent"), last_error="")
                    if hproc is None:
                        # 无句柄时：若状态文件已给出终态且连续稳定，退出循环
                        if d and d.get("state") in ("success", "failed"):
                            time.sleep(0.5)
                            exited = True
                    if exited:
                        break
                else:
                    log.warning("提权安装等待超时 (%d 秒)", timeout_sec)
            finally:
                if hproc is not None:
                    try:
                        close_fn(hproc)
                    except Exception:
                        pass

            # 进程已结束：读取最终落盘的状态文件（子进程在退出前写完）
            d = read_status()
            if d:
                ok_fin = (d.get("state") == "success")
                msg_fin = d.get("message") or ("虚拟显示驱动安装成功！" if ok_fin else "安装未完成")
                self._emit(state="success" if ok_fin else "failed",
                           stage="done" if ok_fin else "failed",
                           message=msg_fin,
                           percent=100 if ok_fin else max(self.percent, 10),
                           last_error="" if ok_fin else (d.get("last_error") or msg_fin), running=False)
            elif self.has_virtual_output():
                self._emit(state="success", stage="done", message="管理员安装完成，已检测到虚拟显示器！",
                           percent=100, last_error="", running=False)
            else:
                self._emit(state="failed", stage="failed",
                           message=("提权安装进程异常退出且未生成结果文件（未能正常进入安装流程）。\n"
                                    "建议：在电脑上右键 phone-pc-monitor.exe →「以管理员身份运行」启动本程序后再点安装；"
                                    "或将安装日志 %s 发给开发者排查。" % log_file),
                           percent=self.percent, last_error="elevated worker exited without status file", running=False)
            self._cleanup_temp_files(job_path, status_file)

        # 在主线程同步置运行态并广播初始状态，避免 start() 返回后子线程尚未调度导致 _running=False 假空闲（重复点击竞态）
        self._emit(state="running", stage="uac_wait",
                   message="正在请求管理员权限：请到电脑屏幕弹出的 UAC 窗口点「是」（手机点不到该窗口）。点「是」后这里会自动继续。",
                   percent=5, last_error="", running=True)
        threading.Thread(target=worker, daemon=True).start()
        return True, "正在请求管理员权限：请到电脑屏幕点击 UAC「是」（如果没有看到弹窗，请查看任务栏是否有闪烁的盾牌图标）", False

    def _cleanup_temp_files(self, job_path, status_file):
        # 当前任务的 job 文件立即清理；历史遗留的临时状态文件超过 24 小时自动清理
        for fp in (job_path,):
            try:
                if fp and os.path.isfile(fp):
                    os.remove(fp)
            except Exception:
                pass
        try:
            now = time.time()
            for f in os.listdir(self.work_dir):
                if f.startswith("install_status_") and f.endswith(".json"):
                    fp = os.path.join(self.work_dir, f)
                    if now - os.path.getmtime(fp) > 86400:
                        os.remove(fp)
        except Exception:
            pass


def _describe_problem_code(prob):
    table = {
        0: "正常",
        1: "设备配置不正确",
        10: "设备无法启动",
        22: "设备已被停用",
        28: "未安装合适的驱动程序（驱动未成功绑定）",
        31: "驱动加载失败",
        43: "驱动报告设备故障",
        52: "驱动数字签名验证未通过（可能被系统内核隔离/签名策略拦截）",
    }
    return table.get(int(prob), "参见设备管理器中的设备状态说明")


def run_worker_job(job_path, list_monitors_fn=None):
    """提权子进程入口（由 monitor-lan.py 的 __main__ 最开头调用）。

    在已获 UAC 管理员授权的独立进程中执行安装，实时把进度原子写入 job 指定的 status_file。
    返回进程退出码：0 成功，非 0 失败。
    """
    status_file = ""
    try:
        with open(job_path, "r", encoding="utf-8") as f:
            job = json.load(f)
        status_file = job["status_file"]
        log_file = job.get("log_file") or os.path.join(os.path.dirname(status_file), "install.log")
    except Exception as e:
        log.error("读取安装任务文件失败 %s: %s", job_path, e)
        return 2

    _ensure_file_log(log_file)
    log.info("=== 提权安装 worker 启动 pid=%d admin=%s frozen=%s job=%s ===",
             os.getpid(), default_is_admin(), getattr(sys, "frozen", False), job_path)

    def write_state(d):
        payload = {
            "type": "vdisplay_install_progress",
            "state": d.get("state", "running"),
            "stage": d.get("stage", "running"),
            "message": d.get("message", ""),
            "percent": int(d.get("percent", 0) or 0),
            "running": bool(d.get("running", False)),
            "last_error": d.get("last_error", ""),
            "log_file": log_file,
        }
        try:
            write_json_atomic(status_file, payload)
        except Exception as e:
            log.warning("写入状态文件失败: %s", e)

    try:
        import vdisplay
        be = vdisplay.create_backend(list_monitors_fn=list_monitors_fn)
        inst = DriverInstaller(be, work_dir=os.path.dirname(os.path.abspath(status_file)))
        inst.log_file = log_file
        inst._running = True
        inst.add_listener(write_state)
        # 立刻写第一份「已通过 UAC」状态，让主进程 0.5 秒内看到进度已启动
        write_state({"state": "running", "stage": "precheck",
                     "message": "已获得管理员权限，提权安装进程已启动，开始准备驱动安装…", "percent": 4, "running": True})

        ok, msg = inst._install_sync(force_zip=bool(job.get("force_zip", False)),
                                     allow_winget=bool(job.get("allow_winget", True)))
        inst._running = False
        final_state = "success" if ok else "failed"
        write_state({
            "state": final_state,
            "stage": "done" if ok else "failed",
            "message": msg if ok else ("驱动安装未完成：" + msg),
            "percent": 100 if ok else inst.percent,
            "running": False,
            "last_error": "" if ok else msg,
        })
        log.info("=== 提权安装 worker 结束 ok=%s msg=%s ===", ok, msg)
        return 0 if ok else 1
    except Exception as e:
        log.exception("提权安装 worker 未捕获异常")
        write_state({
            "state": "failed", "stage": "failed",
            "message": "提权安装内部异常：%s（详见日志 %s）" % (e, log_file),
            "percent": 0, "running": False, "last_error": str(e),
        })
        return 3


# CLI 独立调试入口（仅源码环境手动调试用；正式提权流程使用 monitor-lan.py --vdisplay-install-worker）
if __name__ == "__main__":
    import vdisplay as _vd
    be = _vd.create_backend()
    ins = DriverInstaller(be)
    ok, msg = ins._install_sync(force_zip="--zip" in sys.argv)
    sys.stdout.write(("OK " if ok else "FAIL ") + msg + "\n")
    sys.exit(0 if ok else 1)
