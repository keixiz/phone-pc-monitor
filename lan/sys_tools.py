"""系统与诊断工具模块（契约 §4.1）。

纯标准库 + 可选 ctypes / subprocess / 第三方探测，**绝不 import `monitor-lan`**。

对外函数：
- ``collect_diagnostics(cfg, base_dir, check_server_health=True) -> dict``
- ``format_diag_text(diag, logs_tail=None) -> str``
- ``fnv1a_64(text: str) -> str``
- ``validate_clip_text(text, max_len=65536) -> tuple[bool, str]``
- ``list_windows() -> list[dict]``
- ``focus_window(win_id) -> tuple[bool, str]``

设计原则：任何单点异常都被捕获并写入降级字段，诊断流程整体不抛异常；
所有网络探测超时 ≤ 2s；诊断报告中绝不回显完整 token。
"""

import importlib.util
import os
import platform
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

__all__ = [
    "collect_diagnostics",
    "format_diag_text",
    "fnv1a_64",
    "validate_clip_text",
    "list_windows",
    "focus_window",
]

# ---------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------

_DEPS = ("aiohttp", "mss", "PIL", "pynput", "cv2", "psutil", "soundcard", "qrcode")

_PROXY_ENV_VARS = (
    "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY",
    "http_proxy", "https_proxy", "all_proxy",
)

_TOKEN_RE = re.compile(r"token=[^&\s\"']+")

_WS_DEFAULT_PORT = 80
_WSS_DEFAULT_PORT = 443

# 桌面壳类名（Windows 上过滤掉，避免列进窗口清单）
_SHELL_CLASS_NAMES = {"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd",
                     "MSCTFIMEUI", "IME"}

# FNV-1a 64bit
_FNV_OFFSET = 0xCBF29CE484222325
_FNV_PRIME = 0x100000001B3
_FNV_MASK = 0xFFFFFFFFFFFFFFFF


# ---------------------------------------------------------------------------
# 基础算法
# ---------------------------------------------------------------------------

def fnv1a_64(text: str) -> str:
    """FNV-1a 64bit，返回固定 16 位小写 hex。"""
    h = _FNV_OFFSET
    try:
        for b in str(text).encode("utf-8"):
            h ^= b
            h = (h * _FNV_PRIME) & _FNV_MASK
    except Exception:
        return format(_FNV_OFFSET, "016x")
    return format(h, "016x")


def validate_clip_text(text, max_len=65536) -> tuple[bool, str]:
    """校验剪贴板文本：类型 / 空 / NUL / 长度（字符数与 UTF-8 字节数均不超过 max_len）。"""
    if not isinstance(text, str) or len(text) == 0:
        return False, "剪贴板文本为空"
    if "\x00" in text:
        return False, "剪贴板文本包含非法 NUL 字符"
    if len(text) > max_len or len(text.encode("utf-8")) > max_len:
        return False, "剪贴板文本超过 64KB 大小上限"
    return True, ""


# ---------------------------------------------------------------------------
# 诊断：辅助
# ---------------------------------------------------------------------------

def _as_dict(cfg) -> dict:
    return cfg if isinstance(cfg, dict) else {}


def _parse_port(value) -> int:
    try:
        p = int(value)
        if 1 <= p <= 65535:
            return p
    except Exception:
        pass
    return 8000


def _find_dep(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except Exception:
        return False


def _collect_ips(family: int) -> list:
    addrs = []
    seen = set()

    def _add(addr):
        if addr and addr not in seen:
            seen.add(addr)
            addrs.append(addr)

    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, family):
            _add(info[4][0])
    except Exception:
        pass

    # UDP connect 不发包，取出口 IP
    sock = None
    try:
        sock = socket.socket(family, socket.SOCK_DGRAM)
        sock.settimeout(1.0)
        target = ("8.8.8.8", 80) if family == socket.AF_INET else ("2001:4860:4860::8888", 80)
        sock.connect(target)
        _add(sock.getsockname()[0])
    except Exception:
        pass
    finally:
        if sock is not None:
            try:
                sock.close()
            except Exception:
                pass
    return addrs


def _resolve_ms(host: str):
    """getaddrinfo 计时（ms，round 1 位）；失败返回 None。"""
    old_timeout = socket.getdefaulttimeout()
    try:
        socket.setdefaulttimeout(2.0)
        t0 = time.monotonic()
        socket.getaddrinfo(host, None)
        return round((time.monotonic() - t0) * 1000, 1)
    except Exception:
        return None
    finally:
        try:
            socket.setdefaulttimeout(old_timeout)
        except Exception:
            pass


def _probe_port_in_use(port: int) -> bool:
    sock = None
    try:
        sock = socket.create_connection(("127.0.0.1", port), timeout=1.5)
        return True
    except Exception:
        return False
    finally:
        if sock is not None:
            try:
                sock.close()
            except Exception:
                pass


def _parse_tunnel(raw: str):
    """解析 ws(s)://host:port/path，返回 (host, port, scheme, sanitized_url)。"""
    scheme = "ws"
    rest = raw
    if "://" in raw:
        scheme, rest = raw.split("://", 1)
        scheme = scheme.lower()

    hostport = rest.split("/", 1)[0]
    path = ""
    if "/" in rest:
        path = "/" + rest.split("/", 1)[1]
        # 去掉 query 里可能的 token
        path = path.split("?", 1)[0]

    if ":" in hostport:
        host, pstr = hostport.rsplit(":", 1)
        try:
            port = int(pstr)
            if not (1 <= port <= 65535):
                raise ValueError
        except Exception:
            port = _WSS_DEFAULT_PORT if scheme == "wss" else _WS_DEFAULT_PORT
    else:
        host = hostport
        port = _WSS_DEFAULT_PORT if scheme == "wss" else _WS_DEFAULT_PORT

    sanitized = f"{scheme}://{hostport}{path}"
    return host, port, scheme, sanitized


def _probe_tunnel(raw: str) -> dict:
    host, port, _scheme, sanitized_url = _parse_tunnel(raw)
    result = {"url": sanitized_url, "ok": False, "rtt_ms": 0.0, "error": ""}
    sock = None
    t0 = time.monotonic()
    try:
        sock = socket.create_connection((host, port), timeout=2.0)
        result["ok"] = True
        result["rtt_ms"] = round((time.monotonic() - t0) * 1000, 1)
    except Exception as exc:
        result["error"] = f"中转连接失败: {exc}"
    finally:
        if sock is not None:
            try:
                sock.close()
            except Exception:
                pass
    return result


def _probe_local_health(port: int, token: str) -> dict:
    url = f"http://127.0.0.1:{port}/health?token={urllib.parse.quote(token)}"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    t0 = time.monotonic()
    ms = 0.0
    try:
        with opener.open(url, timeout=2.0) as resp:
            status = getattr(resp, "status", 0) or 0
            body = resp.read(4096).decode("utf-8", "replace")
        ms = round((time.monotonic() - t0) * 1000, 1)
        summary = body.strip()[:200] or "ok"
        return {"ok": True, "ms": ms, "status": int(status), "summary": summary}
    except urllib.error.HTTPError as exc:
        ms = round((time.monotonic() - t0) * 1000, 1)
        return {"ok": False, "ms": ms, "status": int(exc.code or 0),
                "summary": f"HTTP {exc.code}"}
    except Exception as exc:
        ms = round((time.monotonic() - t0) * 1000, 1)
        return {"ok": False, "ms": ms, "status": 0, "summary": f"连接失败: {exc}"}


# ---------------------------------------------------------------------------
# 诊断：主入口
# ---------------------------------------------------------------------------

def collect_diagnostics(cfg: dict, base_dir: str, check_server_health=True) -> dict:
    """收集本机环境诊断信息；任何单点异常降级，整体不抛异常。"""
    diag: dict = {}
    try:
        cfg = _as_dict(cfg)

        # 基础信息
        diag["time"] = time.strftime("%Y-%m-%d %H:%M:%S")
        try:
            diag["platform"] = platform.platform()
        except Exception:
            diag["platform"] = sys.platform
        try:
            diag["python"] = platform.python_version()
        except Exception:
            diag["python"] = sys.version.split()[0] if sys.version.split() else "unknown"
        diag["pid"] = int(os.getpid())

        # 依赖探测
        deps = {name: _find_dep(name) for name in _DEPS}
        diag["deps"] = deps

        # 配置摘要（不含完整 token）
        host = str(cfg.get("host", "0.0.0.0"))
        port = _parse_port(cfg.get("port", 8000))
        allow_commands = bool(cfg.get("allow_commands", False))
        token_len = len(str(cfg.get("token", "") or ""))
        try:
            base_dir_path = base_dir if base_dir else "."
            base_dir_writable = bool(
                os.path.isdir(base_dir_path) and os.access(base_dir_path, os.W_OK)
            )
        except Exception:
            base_dir_writable = False
        try:
            camera_index = int(cfg.get("camera_index", 0) or 0)
        except Exception:
            camera_index = 0
        diag["config"] = {
            "host": host,
            "port": port,
            "allow_commands": allow_commands,
            "token_len": token_len,
            "base_dir_writable": base_dir_writable,
            "camera_index": camera_index,
            "camera_auto_scan": bool(cfg.get("camera_auto_scan", False)),
        }

        # 端口占用
        port_in_use = _probe_port_in_use(port)
        diag["port_in_use"] = port_in_use

        # 本机地址
        try:
            diag["ipv4"] = _collect_ips(socket.AF_INET)
        except Exception:
            diag["ipv4"] = []
        try:
            diag["ipv6"] = _collect_ips(socket.AF_INET6)
        except Exception:
            diag["ipv6"] = []

        # DNS
        baidu_ms = _resolve_ms("baidu.com")
        github_ms = _resolve_ms("github.com")
        diag["dns"] = {
            "baidu_ms": baidu_ms,
            "github_ms": github_ms,
            "ok": baidu_ms is not None or github_ms is not None,
        }

        # 代理环境变量（只记录变量名，不记录 URL / 密码）
        proxy_vars = [v for v in _PROXY_ENV_VARS if str(os.environ.get(v, "") or "").strip()]
        diag["vpn_or_proxy"] = {"proxy_env": bool(proxy_vars), "vars": proxy_vars}

        # 中转
        tunnel_raw = str(cfg.get("tunnel_client", "") or "").strip()
        if tunnel_raw:
            try:
                diag["tunnel"] = _probe_tunnel(tunnel_raw)
            except Exception as exc:
                diag["tunnel"] = {"url": tunnel_raw, "ok": False, "rtt_ms": 0.0,
                                  "error": f"中转解析失败: {exc}"}
        else:
            diag["tunnel"] = None

        # 本地健康检查
        local_health = None
        if check_server_health and port_in_use:
            local_health = _probe_local_health(port, str(cfg.get("token", "") or ""))
        diag["local_health"] = local_health

        # 问题汇总
        issues = []

        if not deps.get("aiohttp"):
            issues.append("缺少 aiohttp：服务端网络组件不可用")
        if not deps.get("mss"):
            issues.append("缺少 mss：屏幕截图功能不可用")
        if not deps.get("PIL"):
            issues.append("缺少 PIL：图像处理 / 截图编码不可用")
        if not deps.get("pynput"):
            issues.append("缺少 pynput 将不能注入键鼠")
        if not deps.get("cv2"):
            issues.append("缺少 cv2：摄像头采集 / 部分截图不可用")
        if not deps.get("soundcard"):
            issues.append("缺少 soundcard：音频回采不可用")
        if not deps.get("qrcode"):
            issues.append("缺少 qrcode：二维码生成不可用")

        if not allow_commands:
            issues.append("allow_commands=false，远程执行命令（--exec / run_command）不可用")

        if not port_in_use:
            issues.append(f"本地端口 {port} 未监听（服务可能未启动或端口被改）")

        if baidu_ms is None:
            issues.append("DNS 解析 baidu.com 失败")
        if github_ms is None:
            issues.append("DNS 解析 github.com 失败")

        if local_health is not None and not local_health.get("ok"):
            issues.append(f"本地健康检查失败：{local_health.get('summary', '未知原因')}")

        if diag["tunnel"] is not None and not diag["tunnel"].get("ok"):
            issues.append(f"中转不可达：{diag['tunnel'].get('error', '未知原因')}")

        diag["issues"] = issues

        # 一句话结论
        if not issues:
            if local_health is None:
                diag["summary"] = "环境自检基本正常（本地服务未启动或未做健康检查）。"
            elif local_health.get("ok"):
                diag["summary"] = "环境自检基本正常，依赖、网络与本地服务均可用。"
            else:
                diag["summary"] = "依赖与网络基本正常，但本地健康检查未通过。"
        else:
            diag["summary"] = f"发现 {len(issues)} 项需要关注的情况：{issues[0]}"
    except Exception as exc:  # 最外层兜底，保证 doctor 不崩溃
        diag = {
            "time": time.strftime("%Y-%m-%d %H:%M:%S"),
            "platform": sys.platform,
            "python": sys.version.split()[0] if sys.version.split() else "unknown",
            "pid": int(os.getpid()),
            "deps": {name: False for name in _DEPS},
            "config": {"host": "0.0.0.0", "port": 8000, "allow_commands": False,
                       "token_len": 0, "base_dir_writable": False},
            "port_in_use": False,
            "ipv4": [],
            "ipv6": [],
            "dns": {"baidu_ms": None, "github_ms": None, "ok": False},
            "vpn_or_proxy": {"proxy_env": False, "vars": []},
            "tunnel": None,
            "local_health": None,
            "issues": [f"诊断过程发生未预期异常: {exc}"],
            "summary": "诊断未能完整完成，存在未预期异常。",
        }
    return diag


# ---------------------------------------------------------------------------
# 诊断报告渲染
# ---------------------------------------------------------------------------

def _redact_line(line: str) -> str:
    return _TOKEN_RE.sub("token=***", line)


def format_diag_text(diag: dict, logs_tail=None) -> str:
    """生成中文 Markdown 纯文本报告；日志尾部最多 120 行并脱敏。"""
    diag = diag if isinstance(diag, dict) else {}
    lines: list = []

    lines.append("# Phone-PC-Monitor 诊断报告")
    lines.append("")

    # 时间与环境
    lines.append(f"- 时间：{diag.get('time', '未知')}")
    env_bits = []
    if diag.get("platform"):
        env_bits.append(str(diag["platform"]))
    if diag.get("python"):
        env_bits.append(f"Python {diag['python']}")
    if diag.get("pid") is not None:
        env_bits.append(f"PID {diag['pid']}")
    if env_bits:
        lines.append("- 运行环境：" + "，".join(env_bits))
    lines.append("")

    # 依赖清单
    lines.append("## 依赖检查")
    deps = diag.get("deps") or {}
    for name in _DEPS:
        ok = bool(deps.get(name, False))
        lines.append(f"- {'✅' if ok else '❌'} {name}")
    lines.append("")

    # 网络
    lines.append("## 网络")
    ipv4 = diag.get("ipv4") or []
    ipv6 = diag.get("ipv6") or []
    lines.append(f"- IPv4：{', '.join(ipv4) if ipv4 else '未获取到'}")
    lines.append(f"- IPv6：{', '.join(ipv6) if ipv6 else '未获取到'}")

    dns = diag.get("dns") or {}
    baidu_ms = dns.get("baidu_ms")
    github_ms = dns.get("github_ms")
    lines.append(
        f"- DNS：baidu.com {baidu_ms if baidu_ms is not None else '解析失败'} ms，"
        f"github.com {github_ms if github_ms is not None else '解析失败'} ms"
    )

    proxy = diag.get("vpn_or_proxy") or {}
    if proxy.get("proxy_env"):
        lines.append(f"- 代理环境变量：{', '.join(proxy.get('vars') or [])}（已设置）")
    else:
        lines.append("- 代理环境变量：未检测到")

    tunnel = diag.get("tunnel")
    if tunnel is None:
        lines.append("- 中转：未配置")
    else:
        t_status = "可达" if tunnel.get("ok") else "不可达"
        t_line = f"- 中转：{t_status}，{tunnel.get('url', '')}，{tunnel.get('rtt_ms', 0.0)} ms"
        if tunnel.get("error"):
            t_line += f"，{tunnel['error']}"
        lines.append(t_line)

    health = diag.get("local_health")
    if health is None:
        lines.append("- 本地健康：未检查（端口未监听或已跳过）")
    else:
        h_status = "正常" if health.get("ok") else "异常"
        lines.append(
            f"- 本地健康：{h_status}，HTTP {health.get('status', 0)}，"
            f"{health.get('ms', 0.0)} ms，{health.get('summary', '')}"
        )
    lines.append("")

    # 配置摘要（不回显完整 token）
    lines.append("## 配置摘要")
    cfg = diag.get("config") or {}
    lines.append(f"- 监听地址：{cfg.get('host', '0.0.0.0')}:{cfg.get('port', 8000)}")
    lines.append(f"- 允许远程命令：{'是' if cfg.get('allow_commands') else '否'}")
    lines.append(f"- Token 长度：{cfg.get('token_len', 0)}（报告不展示明文）")
    lines.append(f"- 工作目录可写：{'是' if cfg.get('base_dir_writable') else '否'}")
    if "camera_index" in cfg:
        lines.append(f"- 摄像头配置编号：{cfg.get('camera_index')}（自动寻找实体摄像头：{'是' if cfg.get('camera_auto_scan') else '否'}）")
    lines.append("")

    cam_rt = diag.get("camera_runtime")
    if cam_rt:
        lines.append("## 摄像头运行状态")
        src_cn = "摄像头" if cam_rt.get("source") == "camera" else "电脑屏幕"
        lines.append(f"- 当前推流画面源：{src_cn}（{cam_rt.get('source', '')}）")
        lines.append(f"- 采集状态：{cam_rt.get('state', '未知')}，实际打开编号：{cam_rt.get('used_index')}"
                     f"，后端：{cam_rt.get('backend') or '未打开'}")
        ago = cam_rt.get("last_frame_ago_sec")
        lines.append(f"- 最近一次出帧距今：{str(ago) + ' 秒' if ago is not None else '尚未出帧'}")
        if cam_rt.get("placeholder_suspect"):
            lines.append("- 注意：画面长时间完全静止，若显示的是「请切换至实体摄像头」等提示图，请在画面页切换摄像头编号")
        msg = cam_rt.get("message")
        if msg and msg != "无":
            lines.append(f"- 最近提示/原因：{msg}")
        lines.append("")

    # 问题提示
    lines.append("## 问题提示")
    issues = diag.get("issues") or []
    if issues:
        for item in issues:
            lines.append(f"- {item}")
    else:
        lines.append("- 未发现问题")
    lines.append("")

    # 日志尾部
    if logs_tail is not None:
        if isinstance(logs_tail, str):
            raw_lines = logs_tail.splitlines()
        elif isinstance(logs_tail, list):
            raw_lines = [str(x) for x in logs_tail]
        else:
            raw_lines = []
        raw_lines = raw_lines[-120:]
        lines.append("## 日志尾部（最近 120 行，已脱敏）")
        if raw_lines:
            for ln in raw_lines:
                lines.append(_redact_line(ln))
        else:
            lines.append("（无日志内容）")
        lines.append("")

    summary = diag.get("summary")
    if summary:
        lines.append(f"> 结论：{summary}")

    return "\n".join(lines).rstrip() + "\n"


# ---------------------------------------------------------------------------
# 窗口清单 / 窗口置前
# ---------------------------------------------------------------------------

def _windows_windows() -> list:
    """Windows 分支：ctypes EnumWindows。"""
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32

    WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    results: list = []
    pid_map = {}

    # 一次构建 pid -> 进程名映射，避免每窗口起子进程
    try:
        import psutil
        for proc in psutil.process_iter(["pid", "name"]):
            try:
                pid_map[proc.pid] = proc.info.get("name") or str(proc.pid)
            except Exception:
                continue
    except Exception:
        pid_map = {}

    def _app_name(pid: int) -> str:
        if pid in pid_map and pid_map[pid]:
            return str(pid_map[pid])
        return str(pid)

    @WNDENUMPROC
    def _enum_callback(hwnd, _lparam):
        try:
            if not user32.IsWindowVisible(hwnd):
                return True
            length = user32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return True
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            title = buf.value
            if not title.strip():
                return True

            class_buf = ctypes.create_unicode_buffer(256)
            user32.GetClassNameW(hwnd, class_buf, 256)
            if class_buf.value in _SHELL_CLASS_NAMES:
                return True

            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            results.append({
                "id": int(hwnd),
                "title": title,
                "app": _app_name(int(pid.value)),
            })
        except Exception:
            pass
        return True

    user32.EnumWindows(_enum_callback, 0)
    return results


def _windows_macos() -> list:
    """macOS 分支：osascript 取可见进程清单。"""
    script = (
        'tell application "System Events" to get name of every process whose '
        'background only is false'
    )
    try:
        proc = subprocess.run(
            ["osascript", "-e", script],
            capture_output=True, text=True, timeout=5,
        )
        names = [n.strip() for n in proc.stdout.split(",") if n.strip()]
        out = []
        for i, name in enumerate(names[:80]):
            out.append({"id": i, "title": name, "app": name})
        return out
    except Exception:
        return []


def _windows_linux() -> list:
    """Linux 分支：wmctrl 优先，其次 xdotool；都没有返回 []。"""
    wmctrl = shutil.which("wmctrl")
    xdotool = shutil.which("xdotool")

    out: list = []
    if wmctrl:
        try:
            proc = subprocess.run([wmctrl, "-lp"], capture_output=True, text=True, timeout=3)
            for raw in proc.stdout.splitlines():
                parts = raw.split(None, 3)
                if len(parts) < 4:
                    continue
                try:
                    win_id = int(parts[0], 16)
                except Exception:
                    continue
                pid = parts[2]
                title = parts[3].strip()
                if not title:
                    continue
                out.append({"id": win_id, "title": title, "app": pid})
                if len(out) >= 80:
                    break
            return out
        except Exception:
            out = []

    if xdotool:
        try:
            proc = subprocess.run(
                [xdotool, "search", "--onlyvisible", "--name", "."],
                capture_output=True, text=True, timeout=3,
            )
            ids = [x for x in proc.stdout.split() if x.strip()]
            for win_id in ids[:80]:
                try:
                    wid = int(win_id)
                    t_proc = subprocess.run(
                        [xdotool, "getwindowname", win_id],
                        capture_output=True, text=True, timeout=1,
                    )
                    title = t_proc.stdout.strip() or win_id
                    out.append({"id": wid, "title": title, "app": title})
                except Exception:
                    continue
            return out
        except Exception:
            return []
    return out


def list_windows() -> list:
    """返回可见窗口清单，最多 80 个，按 app / title 排序。任何异常返回 []。"""
    try:
        if sys.platform == "win32":
            wins = _windows_windows()
        elif sys.platform == "darwin":
            wins = _windows_macos()
        else:
            wins = _windows_linux()
    except Exception:
        wins = []

    try:
        wins = [w for w in wins if isinstance(w, dict) and w.get("title")]
        wins.sort(key=lambda w: (str(w.get("app", "")), str(w.get("title", ""))))
        wins = wins[:80]
    except Exception:
        wins = []
    return wins


def _focus_windows(win_id: int) -> tuple[bool, str]:
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32

    if not user32.IsWindow(win_id):
        return False, "窗口不存在或已关闭"

    title_buf = ctypes.create_unicode_buffer(256)
    user32.GetWindowTextW(win_id, title_buf, 256)
    title = title_buf.value

    try:
        if user32.IsIconic(win_id):
            user32.ShowWindow(win_id, 9)  # SW_RESTORE

        foreground_hwnd = user32.GetForegroundWindow()
        target_tid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(foreground_hwnd, ctypes.byref(target_tid))
        current_tid = ctypes.windll.kernel32.GetCurrentThreadId()

        attached = False
        if target_tid.value != current_tid:
            attached = bool(user32.AttachThreadInput(current_tid, target_tid.value, True))

        try:
            user32.BringWindowToTop(win_id)
            user32.SetForegroundWindow(win_id)
        finally:
            if attached:
                user32.AttachThreadInput(current_tid, target_tid.value, False)

        if user32.IsWindowVisible(win_id):
            return True, title or f"窗口 {win_id}"
        return False, "窗口置前失败：目标窗口不可见"
    except Exception as exc:
        return False, f"窗口置前失败: {exc}"


def _focus_linux(win_id: int) -> tuple[bool, str]:
    wmctrl = shutil.which("wmctrl")
    xdotool = shutil.which("xdotool")
    try:
        if wmctrl:
            subprocess.run([wmctrl, "-ia", str(win_id)], capture_output=True, timeout=3)
            return True, str(win_id)
        if xdotool:
            subprocess.run([xdotool, "windowactivate", str(win_id)],
                           capture_output=True, timeout=3)
            return True, str(win_id)
    except Exception:
        pass
    return False, "当前平台不支持窗口置前"


def focus_window(win_id) -> tuple[bool, str]:
    """把指定窗口置前；返回 (是否成功, 标题或中文原因)。"""
    try:
        if win_id is None:
            return False, "窗口标识无效"
        try:
            target_id = int(win_id)
        except Exception:
            return False, "窗口标识无效"
        if target_id < 0:
            return False, "窗口标识无效"

        if sys.platform == "win32":
            return _focus_windows(target_id)
        if sys.platform == "darwin":
            # macOS 尽力：通过 osascript 激活当前前台进程的能力有限，直接返回不支持
            return False, "当前平台不支持窗口置前"
        return _focus_linux(target_id)
    except Exception as exc:
        return False, f"窗口置前失败: {exc}"
