#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
monitor-lan.py — 手机监控电脑 · 局域网一体版
=================================================
一台电脑上同时跑「服务器 + 本机采集/控制」，手机连上同一个热点（或局域网）
用浏览器打开电脑 IP 即可远程查看和控制，不需要公网、不需要额外的 Linux 服务器。

特点：
  1. 单文件单进程：aiohttp 服务器 + 本机屏幕采集/摄像头/键鼠控制合体
  2. 首次运行自动生成随机 token 和 config.json，并写出「访问地址.txt」
  3. 纯局域网 HTTP/WS，无外网依赖，手机连电脑热点也能用
  4. 保留原远程中继能力：别的电脑上的 agent 也可以连进来（可选）

用法：
  python monitor-lan.py                 # 按 config.json 启动
  python monitor-lan.py --port 8080     # 临时换端口
  python monitor-lan.py --demo          # 合成画面（无屏幕环境自测）
  python monitor-lan.py --no-agent      # 只跑服务器，不采集本机

依赖：pip install -r requirements.txt
配置：同目录 config.json（首次运行自动创建）
"""
import argparse
import asyncio
import base64
import concurrent.futures
import io
import datetime
import gzip
import hashlib
import ipaddress
import json
import logging
import os
import platform
import re
import secrets
import shutil
import socket
import ssl
import subprocess
import sys
import zipfile
import threading
import time
from urllib.parse import quote, unquote

import aiohttp
from aiohttp import web, WSMsgType

# 虚拟屏管理器（独立模块；缺失或导入失败不影响主程序其它功能）
_VD_DIR = os.path.dirname(os.path.abspath(__file__))
if _VD_DIR not in sys.path:
    sys.path.insert(0, _VD_DIR)
try:
    import vdisplay as _vd
except Exception as _vd_import_err:
    _vd = None
try:
    import vdisplay_setup as _vds
except Exception as _vds_import_err:
    _vds = None
try:
    import ink_trace as _ink_mod
except Exception:
    _ink_mod = None
try:
    import screen_notice as _sn
except Exception as _sn_import_err:
    _sn = None


# Windows 控制台偶尔不是 UTF-8，中文日志别把程序整崩
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass


# ---------- 路径（支持 PyInstaller 单文件 exe） ----------

FROZEN = getattr(sys, "frozen", False)


def clean_pyinstaller_env(env=None):
    """清理 PyInstaller onefile 的环境变量。

    否则子进程/更新后的新 exe 会复用已删除的 _MEI 临时目录，启动时报
    "Failed to load Python DLL ... python312.dll 找不到指定的模块"。
    """
    e = dict(os.environ if env is None else env)
    for k in ("_PYI_APPLICATION_HOME_DIR", "_PYI_PARENT_PROCESS_LEVEL",
              "_MEIPASS2", "_MEIPASS", "PYINSTALLER_RESET_ENVIRONMENT"):
        e.pop(k, None)
    return e
if FROZEN:
    BASE_DIR = os.path.dirname(os.path.abspath(sys.executable))
    RESOURCE_DIR = getattr(sys, "_MEIPASS", BASE_DIR)
else:
    BASE_DIR = os.path.dirname(os.path.abspath(__file__))
    RESOURCE_DIR = BASE_DIR

CONFIG_PATH = os.path.join(BASE_DIR, "config.json")
EXAMPLE_CONFIG = os.path.join(RESOURCE_DIR, "config.example.json")
STATIC_DIR = os.path.join(RESOURCE_DIR, "static")
PROOF_DIR = os.path.join(BASE_DIR, "proof")
AUDIO_DIR = os.path.join(BASE_DIR, "audio")
RECORDINGS_DIR_DEFAULT = os.path.join(BASE_DIR, "recordings")
SYNC_DIR_DEFAULT = os.path.join(BASE_DIR, "sync")
ACCESS_FILE = os.path.join(BASE_DIR, "访问地址.txt")
LOG_FILE = os.path.join(BASE_DIR, "monitor-lan.log")
GUARDIAN_LOG = os.path.join(BASE_DIR, "guardian.log")
HEARTBEAT_FILE = os.path.join(BASE_DIR, "monitor-heartbeat.json")
UPDATES_DIR = os.path.join(BASE_DIR, "updates")
STATIC_OVERRIDE_DIR = os.path.join(BASE_DIR, "static")   # 热更新后的页面放这里，优先于 exe 内置页面
APP_VERSION = "4.19"


# 在 Linux/类 Unix 上，Tk 弹窗线程与 mss 屏幕采集线程会并发访问 libX11；
# 若不在任何 X11 调用前初始化 XInitThreads()，xcb 会直接 SIGABRT 杀掉整个主程序（曾实测弹气泡后 0.5s 进程 -6 退出）。
_X11_THREADS_READY = False
if os.name != "nt":
    try:
        import ctypes as _ctypes_x11
        _x11_lib = _ctypes_x11.CDLL("libX11.so.6")
        _X11_THREADS_READY = bool(_x11_lib.XInitThreads())
    except Exception:
        _X11_THREADS_READY = False
UPDATE_MAX_BYTES = 250 * 1024 * 1024
UPLOAD_MAX_BYTES = 200 * 1024 * 1024       # 手机→电脑 单次上传总量上限
UPLOAD_MAX_FILES = 20
UPLOAD_CHUNK_MAX_BYTES = 2 * 1024 * 1024 * 1024   # 断点续传单文件上限 2GB
UPDATE_PAYLOAD_EXTS = (".exe", ".py")
UPDATE_STATIC_EXTS = (".html", ".js", ".css", ".svg", ".png", ".ico", ".woff2", ".json", ".txt")


# ---------- 日志（pythonw / exe 无窗口时写文件，否则看不到任何报错） ----------

def _setup_logging():
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s")
    if sys.stderr is not None:
        handler = logging.StreamHandler(sys.stderr)
    else:
        try:
            # 超过 2MB 就滚动一次，避免长期后台运行撑爆磁盘
            if os.path.exists(LOG_FILE) and os.path.getsize(LOG_FILE) > 2 * 1024 * 1024:
                try:
                    os.replace(LOG_FILE, LOG_FILE + ".1")
                except Exception:
                    pass
            handler = logging.FileHandler(LOG_FILE, encoding="utf-8")
        except Exception:
            handler = logging.NullHandler()
    handler.setFormatter(fmt)
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.addHandler(handler)


_setup_logging()
log = logging.getLogger("monitor-lan")


# ---------- 配置 ----------

DEFAULT_CONFIG = {
    "host": "0.0.0.0",
    "port": 8000,
    "token": "",              # 留空则首次运行自动生成
    "name": "",               # 设备名，留空用电脑主机名
    "source": "screen",       # 启动时采集源：screen / camera
    "fps": 3,
    "camera_index": 0,            # 实体摄像头编号（0~9）；-1 = 自动寻找实体摄像头（跳过静态占位设备）
    "camera_auto_scan": False,    # False：打不开指定编号时绝不擅自跳到其它编号（防止误开虚拟摄像头占位画面）
    "camera_mjpg": True,          # DirectShow 下优先使用 MJPG 编码，缓解高分辨率 YUY2 USB 带宽不足导致“灯亮不出图”
    "camera_width": 1280,         # 请求预览宽度（不支持时摄像头自动就近协商）
    "camera_height": 720,         # 请求预览高度
    "monitor_index": 1,        # 屏幕采集用哪块显示器（mss 编号：0=全部合并，1=主显示器，2+ 其他）
    "vdisplay_grace_seconds": 30,     # 手机端全断开后，虚拟屏保留多少秒再回收（0=立即回收）
    "adaptive_stream": True,          # 画质自适应闭环（带宽/延迟/帧率滑窗联合调节 fps/JPEG质量/边长）
    "clipboard_auto_sync": False,     # 剪贴板自动双向同步（默认关，开启后电脑新剪贴板自动推给手机）
    "privacy_auto_blackout": False,   # 有手机连接时自动开启黑遮罩（按 Esc 可解除）
    "privacy_lock_disconnect": False, # 最后一个手机断开后自动系统锁屏
    "vdisplay_auto_reclaim": True,    # 断线宽限后自动回收虚拟屏并恢复物理屏拓扑
    "vdisplay_disconnect_physical": False,  # 启用虚拟屏时拓扑级断开物理屏（物理屏真黑，鼠标移不醒）
    "jpeg_quality": 70,
    "video_codec": "h264",       # 画面编码：h264 视频流（内嵌 PyAV H.264 编码，省流高清低延迟）/ jpeg 兼容图片流
    "motion_threshold": 8.0,
    "skip_still_frames": False,       # 屏幕画面不变时是否跳过发送（默认关：保证画面持续刷新）
    "frame_keepalive_seconds": 1.0,   # 开启跳帧时，静止画面最多隔多少秒补一帧
    "show_cursor": True,              # Windows 截屏叠画鼠标指针（mss 默认不抓光标）
    "proof_retention_days": 7,   # 存证/音频/更新文件保留天数（0=不自动清理）
    "recordings_dir": "",     # 屏幕录制保存目录（留空=程序目录/recordings）
    "record_max_minutes": 60,  # 单次录制最长分钟数（0=不限，建议别超 120）
    "sync_dir": "",           # 文件双向同步的电脑端基准目录（留空=程序目录/sync）
    "sync_delete": False,     # 同步时是否允许删对方文件（默认 False，只同步新增和修改）
    "audio_loopback": False,  # 电脑系统声音推流总开关（默认关，手机端手动打开才推）
    "audio_loopback_volume": 80,  # 声音推流默认音量 0-100（手机端可调）
    "record_with_audio": True,    # 屏幕录制默认混入电脑系统声音（需 ffmpeg 合成 AAC 音轨，无 ffmpeg 保留无声）
    "quality": {"res": "auto", "fps": 0, "mbps": 0, "yuv444": False},  # 四维画质默认偏好（按设备记忆覆盖）
    "quick_apps": {           # 快捷指令：打开常用软件（名字 -> 网址或程序路径/命令）
        "浏览器": "https://www.bing.com",
        "记事本": "notepad.exe",
        "文件资源管理器": "explorer.exe",
        "计算器": "calc.exe",
    },
    "allow_commands": False,  # 允许手机执行电脑命令（默认关闭；开启后仅 token 持有者可用）
    "demo": False,            # 合成画面（调试用）
    "https": False,           # 自签 HTTPS（手机麦克风/按住说话需要）
    "upload_dir": "",          # 手机上传文件默认保存目录（留空=用户下载/桌面等）
    "tunnel_server": False,    # 公网机模式：只做反向隧道（与 --tunnel-server 等价）
    "tunnel_client": "",       # 电脑端公网隧道地址，如 wss://公网IP:7001（留空=不启用）
    "tunnel_token": "",        # 隧道鉴权 token（留空=用上面的 token）
    "tunnel_control_port": 7001,
    "tunnel_public_port": 8000,
    "tunnel_bind": "0.0.0.0",  # 公网机监听地址
    "tunnel_cert": "",         # 公网机可选 TLS 证书（wss 用）
    "tunnel_key": "",          # 公网机可选 TLS 私钥
    "tunnel_insecure": False,  # 电脑端连 wss 自签证书时跳过校验
    "notify": {               # 锁屏推送（局域网一般用不到，默认关闭）
        "channel": "off",     # off / ntfy / serverchan
        "topic": "",
        "server": "https://ntfy.sh",
        "sendkey": "",
    },
}

_PLACEHOLDER_TOKENS = {"", "CHANGE_ME_STRONG_TOKEN", "改成一段很长的随机字符串", "和服务器 config.json 保持一致"}


def _load_json_file(path):
    with open(path, encoding="utf-8-sig") as f:
        return json.load(f)


def save_config(cfg):
    try:
        tmp = CONFIG_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
        os.replace(tmp, CONFIG_PATH)
    except Exception as e:
        log.error("写入 config.json 失败: %s", e)


def _persist_camera_index(idx):
    """只把 camera_index 写回磁盘 config.json，避免把内存临时状态写进配置文件。"""
    disk = {}
    try:
        if os.path.isfile(CONFIG_PATH):
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                disk = json.load(f) or {}
            if not isinstance(disk, dict):
                disk = {}
    except Exception as e:
        log.warning("读取 config.json 以保存摄像头编号失败，使用内存副本: %s", e)
        disk = {k: v for k, v in CFG.items() if not str(k).startswith("_")}
    disk["camera_index"] = int(idx)
    save_config(disk)


def _persist_cfg_key(key, value):
    """只把单个配置键写回磁盘 config.json，保留用户在磁盘上的其它设置。"""
    disk = {}
    try:
        if os.path.isfile(CONFIG_PATH):
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                disk = json.load(f) or {}
            if not isinstance(disk, dict):
                disk = {}
    except Exception:
        disk = {k: v for k, v in CFG.items() if not str(k).startswith("_")}
    disk[key] = value
    save_config(disk)


def _validate_config(cfg, user_keys=()):
    """校验数值型配置：越界值报错并夹到合法范围，而不是静默用默认值。

    未知键只警告不断言（给以后加配置留口子）。token/host 等字符串型配置不在此校验。
    返回 (修正后的 cfg, 警告列表)，调用方负责把警告记日志。
    """
    warnings = []
    for key in user_keys:
        if key not in DEFAULT_CONFIG and key != "notify":
            warnings.append("config.json 里有未知配置项 %r，已忽略" % key)
    int_ranges = {
        "port": (1, 65535),
        "fps": (1, 10),
        "jpeg_quality": (10, 95),
        "camera_index": (-1, 9),
        "camera_width": (160, 3840),
        "camera_height": (120, 2160),
        "monitor_index": (0, 9),
        "vdisplay_grace_seconds": (0, 600),
        "proof_retention_days": (0, 365),
        "record_max_minutes": (0, 600),
        "audio_loopback_volume": (0, 100),
        "frame_keepalive_seconds": (0.2, 10.0),
        "tunnel_control_port": (1, 65535),
        "tunnel_public_port": (1, 65535),
    }
    for key, (lo, hi) in int_ranges.items():
        try:
            v = int(cfg.get(key))
        except Exception:
            warnings.append("配置 %s=%r 不是整数，已改回默认值 %s"
                            % (key, cfg.get(key), DEFAULT_CONFIG[key]))
            cfg[key] = DEFAULT_CONFIG[key]
            continue
        if v < lo or v > hi:
            warnings.append("配置 %s=%s 超出合法范围 %d-%d，已夹到 %d"
                            % (key, v, lo, hi, min(max(v, lo), hi)))
            cfg[key] = min(max(v, lo), hi)
        else:
            cfg[key] = v
    try:
        v = float(cfg.get("motion_threshold"))
    except Exception:
        warnings.append("配置 motion_threshold=%r 不是数字，已改回默认值 %s"
                        % (cfg.get("motion_threshold"), DEFAULT_CONFIG["motion_threshold"]))
        cfg["motion_threshold"] = DEFAULT_CONFIG["motion_threshold"]
    else:
        if v < 0 or v > 100:
            warnings.append("配置 motion_threshold=%s 超出合法范围 0-100，已夹到 %s"
                            % (v, min(max(v, 0.0), 100.0)))
            cfg["motion_threshold"] = min(max(v, 0.0), 100.0)
        else:
            cfg["motion_threshold"] = v
    # 布尔型：sync_delete 写成字符串 "true"/"false" 也认；quick_apps 必须是
    # 名字->目标 的字典，不是字典就回退默认（打开软件的路径在里面配）。
    if isinstance(cfg.get("sync_delete"), str):
        cfg["sync_delete"] = cfg["sync_delete"].strip().lower() in ("1", "true", "yes", "on")
    if not isinstance(cfg.get("sync_delete"), bool):
        cfg["sync_delete"] = bool(DEFAULT_CONFIG["sync_delete"])
    if isinstance(cfg.get("allow_commands"), str):
        cfg["allow_commands"] = cfg["allow_commands"].strip().lower() in ("1", "true", "yes", "on")
    if not isinstance(cfg.get("allow_commands"), bool):
        cfg["allow_commands"] = False
    for _bk in ("skip_still_frames", "show_cursor", "vdisplay_auto_reclaim", "vdisplay_disconnect_physical",
                "record_with_audio"):
        if isinstance(cfg.get(_bk), str):
            cfg[_bk] = cfg[_bk].strip().lower() in ("1", "true", "yes", "on")
        else:
            cfg[_bk] = bool(cfg.get(_bk))
    for _bk2 in ("adaptive_stream", "clipboard_auto_sync", "privacy_auto_blackout", "privacy_lock_disconnect"):
        if isinstance(cfg.get(_bk2), str):
            cfg[_bk2] = cfg[_bk2].strip().lower() in ("1", "true", "yes", "on")
        elif cfg.get(_bk2) is None:
            cfg[_bk2] = bool(DEFAULT_CONFIG[_bk2])
        else:
            cfg[_bk2] = bool(cfg[_bk2])
    if isinstance(cfg.get("tunnel_server"), str):
        cfg["tunnel_server"] = cfg["tunnel_server"].strip().lower() in ("1", "true", "yes", "on")
    else:
        cfg["tunnel_server"] = bool(cfg.get("tunnel_server"))
    qa = cfg.get("quick_apps")
    if not isinstance(qa, dict) or not qa:
        cfg["quick_apps"] = dict(DEFAULT_CONFIG["quick_apps"])
    else:
        cfg["quick_apps"] = {str(k): str(v) for k, v in qa.items() if str(v).strip()}
    if not isinstance(cfg.get("quality"), dict):
        cfg["quality"] = {"res": "auto", "fps": 0, "mbps": 0, "yuv444": False}
    return cfg, warnings


def load_config():
    """读取/创建 config.json；token 缺失时自动生成并落盘。"""
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))  # 深拷贝
    created = not os.path.exists(CONFIG_PATH)
    user_keys = ()
    if created:
        # 首次运行：优先用 exe 旁的 config.default.json（可预设端口/token），
        # 没有再用 config.example.json / 内置默认值
        preset = os.path.join(BASE_DIR, "config.default.json")
        src = preset if os.path.exists(preset) else (
            EXAMPLE_CONFIG if os.path.exists(EXAMPLE_CONFIG) else None)
        if src:
            try:
                preset_cfg = _load_json_file(src)
                user_keys = tuple(preset_cfg.keys())
                cfg.update(preset_cfg)
                log.info("未找到 config.json，已按 %s 创建", os.path.basename(src))
            except Exception as e:
                log.error("读取预设配置 %s 失败: %s", src, e)
    elif os.path.exists(CONFIG_PATH):
        try:
            user = _load_json_file(CONFIG_PATH)
            user_keys = tuple(user.keys())
            notify = user.pop("notify", None)
            if isinstance(notify, dict):
                cfg["notify"].update(notify)
            cfg.update(user)
        except Exception as e:
            log.error("读取 config.json 失败（使用默认配置）: %s", e)
            try:
                shutil.copyfile(CONFIG_PATH, CONFIG_PATH + ".bad")
                log.warning("原文件已备份为 config.json.bad")
            except Exception:
                pass

    cfg, _cfg_warnings = _validate_config(cfg, user_keys)
    for _w in _cfg_warnings:
        log.warning("配置校验: %s", _w)
    need_save = created
    if str(cfg.get("token") or "").strip() in _PLACEHOLDER_TOKENS:
        cfg["token"] = secrets.token_urlsafe(18)
        need_save = True
        log.info("已生成随机访问令牌，并写入 config.json")
    if str(cfg.get("token") or "") == "CHANGE_ME_STRONG_TOKEN":
        cfg["token"] = secrets.token_urlsafe(18)
        need_save = True
    if need_save:
        save_config(cfg)
    return cfg


CONFIG = load_config()
CFG = CONFIG          # 本机采集部分沿用 agent 里的 CFG 命名

# ---------- 推流运行参数（与 config.json 的基准值分开） ----------
# 采集侧（截屏 / 摄像头 / demo）从这里读当前画质和最大边长。
# 自适应降级只改 STREAM，不回写 CFG —— 否则一次网络抖动就把降级后的画质
# 变成新基准，用户再切一次“均衡”档会发现比原来更糊（越切越糊）。
STREAM = {
    "quality": int(CFG.get("jpeg_quality", 70) or 70),
    "max_dim": int(CFG.get("stream_max_dim", 0) or 0),
    # 四维画质运行参数（target_w/h 为 0 时回退旧 max_dim 长边缩放，保持旧档位完全兼容）
    "target_w": 0,
    "target_h": 0,
    "subsampling": 2,     # JPEG 色度采样：2=4:2:0 省流，0=4:4:4 文字清晰
    "yuv444": False,
}
# config.json 里的基准值：切档位时从这里复位，永远不受自适应影响。
STREAM_BASE = {
    "fps": max(1, int(CFG.get("fps", 3) or 3)),
    "quality": int(CFG.get("jpeg_quality", 70) or 70),
}


def stream_quality(default=70):
    """采集侧读当前 JPEG 画质（自适应后的运行值，不是配置值）"""
    return int(STREAM.get("quality") or default)


def stream_max_dim():
    """采集侧读当前最大边长（0 表示不缩放）"""
    return int(STREAM.get("max_dim") or 0)


# ---------- 差距清单第二批：自适应闭环 / 统计 / 台账 / 剪贴板同步 / 隐私联动 / 诊断与 CLI ----------

_EXT_MODS = {}


def _ext_mod(name):
    """加载新增独立模块（优先常规/PyInstaller 包内导入，兼容测试临时目录副本文件加载）。"""
    if name in _EXT_MODS:
        return _EXT_MODS[name]
    m = sys.modules.get(name)
    if m is None:
        try:
            import importlib
            m = importlib.import_module(name)
        except Exception:
            import importlib.util
            cands = [
                os.path.join(os.path.dirname(os.path.abspath(__file__)), name + ".py"),
                os.path.join(BASE_DIR, name + ".py"),
                os.path.join(RESOURCE_DIR, name + ".py"),
            ]
            path = next((p for p in cands if os.path.isfile(p)), None)
            if not path:
                raise ImportError("找不到扩展模块 %s.py（搜索路径：%s）" % (name, ", ".join(cands)))
            spec = importlib.util.spec_from_file_location(name, path)
            m = importlib.util.module_from_spec(spec)
            sys.modules[name] = m
            try:
                spec.loader.exec_module(m)
            except Exception:
                sys.modules.pop(name, None)
                raise
    _EXT_MODS[name] = m
    return m


def _to_bool(v, default=False):
    if v is None:
        return bool(default)
    if isinstance(v, str):
        return v.strip().lower() in ("1", "true", "yes", "on")
    return bool(v)


_LEDGER_SINGLETON = None


def _get_ledger():
    global _LEDGER_SINGLETON
    if _LEDGER_SINGLETON is None:
        led = _ext_mod("ledger").DeviceLedger(os.path.join(BASE_DIR, "device_ledger.json"))
        try:
            led.save()
        except Exception:
            pass
        _LEDGER_SINGLETON = led
    return _LEDGER_SINGLETON


def _ledger_payload():
    online = set(hub.agents.keys()) if "hub" in globals() and hub is not None else set()
    return {"type": "device_ledger", "items": _get_ledger().list_items(online_names=online)}


async def _broadcast_ledger():
    if "hub" not in globals() or hub is None:
        return
    payload = _ledger_payload()
    for v in list(hub.viewers):
        try:
            await send_viewer_json(v, payload)
        except Exception:
            pass


_ADAPT_CTRL = None
_STREAM_STATS = None


def _get_adapt_ctrl(state=None):
    global _ADAPT_CTRL
    if _ADAPT_CTRL is None:
        st = state or {}
        _ADAPT_CTRL = _ext_mod("adaptive").AdaptiveController(
            base_fps=int(st.get("base_fps", STREAM_BASE["fps"])),
            base_quality=int(st.get("base_quality", STREAM_BASE["quality"])),
            base_max_dim=int(st.get("max_dim", STREAM_MODES["balanced"]["max_dim"])),
            enabled=_to_bool(CFG.get("adaptive_stream"), True))
    return _ADAPT_CTRL


def _get_stream_stats():
    global _STREAM_STATS
    if _STREAM_STATS is None:
        _STREAM_STATS = _ext_mod("adaptive").StreamStats(window=120)
    return _STREAM_STATS


def _apply_adaptive_v2(state, data):
    """画-5 闭环反馈入口：记录手机实测 rtt/收帧fps/码率，按滑窗压力半档调节运行参数。

    只改内存运行值（state + STREAM），不污染 config.json 的基准配置。
    """
    rtt = data.get("rtt")
    ctrl = _get_adapt_ctrl(state)
    ctrl.set_enabled(_to_bool(CFG.get("adaptive_stream"), True))
    stats = _get_stream_stats()
    try:
        rtt_f = float(rtt)
        if rtt_f >= 0:
            ctrl.update_feedback(rtt_f, recv_fps=data.get("recv_fps"), kbps=data.get("kbps"))
            stats.record_rtt(rtt_f)
    except Exception:
        pass
    try:
        if data.get("recv_fps") is not None:
            stats.set_recv(data.get("recv_fps"))
    except Exception:
        pass
    try:
        res = ctrl.tick()
        # level 对外语义为「降档深度」（0=基准未降档，0.5~6=累计降档数），模块内部 score_q 为负数
        state["adaptive_v2_level"] = max(0.0, -float(res.get("level") or 0))
    except Exception as e:
        log.warning("自适应控制器 tick 异常: %s", e)
        return
    if res.get("changed"):
        fps = max(1, int(res.get("fps", state.get("stream_fps", 3))))
        quality = max(30, min(95, int(res.get("quality", state.get("stream_quality", 70)))))
        max_dim = max(320, int(res.get("max_dim", state.get("stream_max_dim", 1280))))
        state["stream_fps"] = fps
        state["stream_quality"] = quality
        state["stream_max_dim"] = max_dim
        STREAM["quality"] = quality
        STREAM["max_dim"] = max_dim
        log.info("画质自适应闭环调节: fps=%d, quality=%d, max_dim=%d (level=%s, rtt_p95=%s)",
                 fps, quality, max_dim, res.get("level"), res.get("rtt_p95"))


def _build_stream_stats_payload(state):
    stats = _get_stream_stats()
    ad = _ext_mod("adaptive")
    target_fps = int(state.get("stream_fps", CFG.get("fps", 3)) or 3)
    quality = int(state.get("stream_quality", STREAM.get("quality", 70)) or 70)
    max_dim = int(state.get("stream_max_dim", STREAM.get("max_dim", 1280)) or 1280)
    snap = stats.snapshot(target_fps=target_fps, quality=quality, max_dim=max_dim)
    hint, hint_level = "推流链路正常", "ok"
    try:
        # 静态桌面哈希跳帧/刚建连 0 帧时不报「出帧低于目标」误报，聚焦真正的 RTT 与出帧耗时异常
        _diag_target = 0 if (snap.get("skipped", 0) > 0 or snap.get("fps", 0) <= 0) else target_fps
        hint, hint_level = ad.diagnose_advice(dict(snap, target_fps=_diag_target))
    except Exception:
        pass
    return {
        "type": "stream_stats",
        "fps": snap.get("fps", 0), "target_fps": target_fps, "recv_fps": snap.get("recv_fps", 0),
        "kbps": snap.get("kbps", 0), "skipped": snap.get("skipped", 0), "dropped": snap.get("dropped", 0),
        "rtt_p50": snap.get("rtt_p50", 0), "rtt_p95": snap.get("rtt_p95", 0),
        "cap_ms_p50": snap.get("cap_ms_p50", 0), "cap_ms_p95": snap.get("cap_ms_p95", 0),
        "quality": quality, "max_dim": max_dim,
        "width": int(state.get("stream_width", 0) or 0), "height": int(state.get("stream_height", 0) or 0),
        "adaptive": _to_bool(CFG.get("adaptive_stream"), True),
        "mode": state.get("stream_mode", "balanced"),
        "level": state.get("adaptive_v2_level", 0) or 0,
        "hint": hint, "hint_level": hint_level,
        "max_kbps": int(_QENG.get("max_kbps", 0) or 0) if _QENG.get("v2") else 0,
        "yuv444": bool(STREAM.get("yuv444", False)),
        "can444": True,
        "short": int(min(state.get("stream_width") or _QENG.get("target_w") or 0,
                         state.get("stream_height") or _QENG.get("target_h") or 0) or 0),
    }


async def _maybe_push_stream_stats(link, state, min_interval=1.5):
    now = time.time()
    box = getattr(link, "_stream_stats_last_push", None)
    if box is not None and (now - box) < min_interval:
        return
    try:
        setattr(link, "_stream_stats_last_push", now)
    except Exception:
        pass
    try:
        await link_send(link, _build_stream_stats_payload(state))
    except Exception as e:
        log.debug("推送 stream_stats 失败: %s", e)


_CLIP_SYNC = {"last_sent_hash": "", "last_applied_hash": "", "seq": 0, "last_text": "", "last_apply_ts": 0.0}
_CLIP_POLL_TASK = None


def _win32_read_clipboard_text():
    """纯 ctypes 读 CF_UNICODETEXT：零子进程、不闪黑框、毫秒级返回，供自动轮询使用。"""
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes
    CF_UNICODETEXT = 13
    u32 = ctypes.windll.user32
    k32 = ctypes.windll.kernel32
    k32.GlobalLock.argtypes = [wintypes.HANDLE]
    k32.GlobalLock.restype = ctypes.c_void_p
    k32.GlobalUnlock.argtypes = [wintypes.HANDLE]
    if not u32.OpenClipboard(None):
        return None
    try:
        h = u32.GetClipboardData(CF_UNICODETEXT)
        if not h:
            return ""
        ptr = k32.GlobalLock(h)
        if not ptr:
            return ""
        try:
            return ctypes.wstring_at(ptr)
        finally:
            k32.GlobalUnlock(h)
    finally:
        u32.CloseClipboard()


def _read_clipboard_for_poll():
    if sys.platform == "win32":
        try:
            txt = _win32_read_clipboard_text()
            if txt is not None:
                return txt
        except Exception:
            pass
    return read_clipboard()


async def _clipboard_poll_once(link):
    """执行一轮剪贴板轮询：仅在开启自动同步且电脑本地出现新文本时推送。"""
    if not _to_bool(CFG.get("clipboard_auto_sync"), False):
        return False
    # 刚由手机指令写入的 2.5s 落盘宽限期内不反推，规避异步 set_clipboard 尚未生效
    if time.monotonic() - _CLIP_SYNC.get("last_apply_ts", 0.0) < 2.5:
        return False
    text = await run_blocking(_read_clipboard_for_poll)
    if not text:
        return False
    st = _ext_mod("sys_tools")
    ok, _ = st.validate_clip_text(text)
    if not ok:
        return False
    h = st.fnv1a_64(text)
    if h == _CLIP_SYNC["last_sent_hash"] or h == _CLIP_SYNC["last_applied_hash"]:
        # 已同步/已对齐：同步 last_sent_hash 指针，确保用户之后复制回旧文本仍能识别为新变化
        _CLIP_SYNC["last_sent_hash"] = h
        return False
    _CLIP_SYNC["last_sent_hash"] = h
    _CLIP_SYNC["last_text"] = text
    _CLIP_SYNC["seq"] += 1
    await link_send(link, {"type": "clipboard_sync", "text": text, "hash": h,
                           "seq": _CLIP_SYNC["seq"]})
    return True


async def _clipboard_poll_loop(link):
    """文-15/17：开启自动同步时，周期性检测电脑剪贴板变化并推送，指纹去重防回环。"""
    while True:
        try:
            await asyncio.sleep(1.5)
            await _clipboard_poll_once(link)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.debug("剪贴板自动同步轮询异常: %s", e)
            await asyncio.sleep(2.0)


def _ensure_clip_poll_task(link):
    global _CLIP_POLL_TASK
    try:
        if _CLIP_POLL_TASK is None or _CLIP_POLL_TASK.done():
            _CLIP_POLL_TASK = asyncio.create_task(_clipboard_poll_loop(link))
    except Exception as e:
        log.debug("启动剪贴板轮询任务失败: %s", e)


_PRIVACY_LAST_COUNT = {"n": 0}


async def _privacy_on_viewer_count(count):
    """画-12：0→有连接自动开黑遮罩（不锁键鼠、可按 Esc 解除），全部断开可选锁屏。"""
    prev = _PRIVACY_LAST_COUNT["n"]
    _PRIVACY_LAST_COUNT["n"] = max(0, int(count))
    try:
        if count > 0 and prev == 0 and _to_bool(CFG.get("privacy_auto_blackout"), False):
            log.info("隐私联动：检测到手机接入，自动开启黑遮罩")
            await run_blocking(set_blackout, True)
        elif count == 0 and prev > 0 and _to_bool(CFG.get("privacy_lock_disconnect"), False):
            log.info("隐私联动：全部手机已断开，自动锁屏")
            await run_blocking(run_action, "lock")
            await run_blocking(set_blackout, False)
    except Exception as e:
        log.warning("隐私联动执行失败: %s", e)


def _make_folder_zip(src_dir, zip_path, max_files=10000, max_bytes=2 * 1024 * 1024 * 1024):
    """把目录打包成 zip（保留空目录、跳过符号链接与 .part 临时文件，防越界和超限）。"""
    src_dir = os.path.abspath(src_dir)
    n_files = 0
    total_bytes = 0
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=1) as zf:
        for root, dirs, files in os.walk(src_dir):
            # 原地过滤符号链接目录，防把别的盘/系统目录带进来
            dirs[:] = sorted(d for d in dirs if not os.path.islink(os.path.join(root, d)))
            rel_root = os.path.relpath(root, src_dir)
            if rel_root != "." and not dirs and not files:
                zf.writestr(rel_root.replace(os.sep, "/").rstrip("/") + "/", "")
            for fn in sorted(files):
                full = os.path.join(root, fn)
                if os.path.islink(full) or fn.endswith(".part") or fn.startswith(".") and fn.endswith(".part"):
                    continue
                if not os.path.isfile(full):
                    continue
                n_files += 1
                if n_files > max_files:
                    raise ValueError("文件夹内文件过多（上限 %d 个）" % max_files)
                try:
                    sz = os.path.getsize(full)
                except OSError:
                    continue
                total_bytes += sz
                if total_bytes > max_bytes:
                    raise ValueError("文件夹总大小超过 2GB 上限，请分批下载")
                arc = fn if rel_root == "." else rel_root.replace(os.sep, "/") + "/" + fn
                zf.write(full, arc)
    return n_files, total_bytes


def _strip_sensitive(text):
    import re
    text = re.sub(r'(token=)[A-Za-z0-9._-]+', r'\1***', str(text))
    tok = str(CFG.get("token") or "")
    if tok:
        text = text.replace(tok, "***")
    for k in ("tunnel_token",):
        v = str(CFG.get(k) or "")
        if v:
            text = text.replace(v, "***")
    return text


async def build_diag_report_text():
    st = _ext_mod("sys_tools")
    diag = await run_blocking(st.collect_diagnostics, dict(CFG), BASE_DIR)
    logs_tail = []
    for fn in ("monitor-lan.log", "guardian.log"):
        lp = os.path.join(BASE_DIR, fn)
        if os.path.isfile(lp):
            try:
                with open(lp, "rb") as f:
                    f.seek(0, 2)
                    size = f.tell()
                    f.seek(max(0, size - 65536))
                    raw = f.read().decode("utf-8", "replace")
                logs_tail.append("== %s ==" % fn)
                logs_tail.extend(raw.splitlines()[-120:])
            except Exception:
                pass
    cam_rt = {}
    try:
        c = (ENGINE_STATE or {}).get("cam")
        s = (ENGINE_STATE or {}).get("state") or {}
        if c is not None:
            info = c.status_info(s.get("source", "screen"))
            ago = round(time.time() - c.last_frame_at, 1) if getattr(c, "last_frame_at", 0) else None
            cam_rt = {
                "source": info.get("source"),
                "state": info.get("state"),
                "config_index": info.get("config_index"),
                "used_index": info.get("used_index"),
                "backend": info.get("backend"),
                "camera_auto_scan": bool(CFG.get("camera_auto_scan", False)),
                "last_frame_ago_sec": ago,
                "placeholder_suspect": info.get("placeholder_suspect"),
                "message": info.get("message") or c.fail_reason or "无",
            }
    except Exception:
        cam_rt = {}
    diag["camera_runtime"] = cam_rt
    return await run_blocking(st.format_diag_text, diag, _strip_sensitive("\n".join(logs_tail)).splitlines()[-120:])


def parse_args(argv=None):
    ap = argparse.ArgumentParser(description="手机监控电脑 · 局域网一体版")
    ap.add_argument("--host", help="监听地址，默认取 config.json 的 host（0.0.0.0）")
    ap.add_argument("--port", type=int, help="监听端口，默认取 config.json 的 port（8000）")
    ap.add_argument("--demo", action="store_true", help="使用合成画面，便于无屏幕环境自测")
    ap.add_argument("--no-agent", action="store_true", help="只启动服务器，不采集本机画面")
    ap.add_argument("--https", action="store_true", help="启用自签 HTTPS（麦克风/按住说话需要）")
    ap.add_argument("--probe", action="store_true", help="只做摄像头检测并写出 摄像头检测.txt，然后退出")
    ap.add_argument("--run", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--no-guardian", action="store_true", help="不启用守护进程，直接运行（调试用）")
    ap.add_argument("--tunnel-server", action="store_true",
                    help="公网机模式：只做反向隧道（不采集），把本机公网端口转发到电脑端同一程序")
    ap.add_argument("--tunnel-client", metavar="WS_URL",
                    help="电脑端连接公网机隧道，如 ws://公网IP:7001（需加 --tunnel-token）")
    ap.add_argument("--tunnel-token", default="", help="隧道鉴权令牌（默认用 config.json 的 token）")
    ap.add_argument("--tunnel-control-port", type=int, default=None, help="公网机隧道控制端口（默认 7001）")
    ap.add_argument("--tunnel-public-port", type=int, default=None, help="公网机对外访问端口（默认 8000）")
    ap.add_argument("--tunnel-bind", default=None, help="公网机隧道监听地址（默认取 config 的 0.0.0.0）")
    ap.add_argument("--tunnel-cert", default="", help="公网机隧道 TLS 证书（可选，wss 用）")
    ap.add_argument("--tunnel-key", default="", help="公网机隧道 TLS 私钥（可选）")
    ap.add_argument("--tunnel-insecure", action="store_true", help="电脑端连接 wss 自签证书时跳过校验")
    # CLI 子命令最小子集（工-4）：传入任一动作参数时，main() 第一时间执行并退出，不启动服务与单实例锁
    ap.add_argument("--doctor", action="store_true", help="运行环境与网络诊断并退出")
    ap.add_argument("--exec", dest="cli_exec", metavar="CMD", help="远程在被控电脑执行命令并输出结果")
    ap.add_argument("--devices", action="store_true", help="列出当前在线的被控设备")
    ap.add_argument("--shot", nargs="?", const="screenshot.jpg", default=None, metavar="PATH",
                    help="抓取一张当前画面保存到本地文件（默认 screenshot.jpg）")
    ap.add_argument("--download", metavar="REMOTE", help="下载被控电脑上的文件到本地")
    ap.add_argument("--out", default="", help="CLI 输出保存路径（--shot/--download/--doctor）")
    ap.add_argument("--json", dest="cli_json", action="store_true", help="CLI 以 JSON 格式输出")
    ap.add_argument("--self-test-codec", nargs="?", const="codec_selftest.json", default=None, metavar="JSON_PATH", help=argparse.SUPPRESS)
    ap.add_argument("--vdisplay-install-worker", dest="vd_install_worker", default=None, metavar="JOB_JSON", help=argparse.SUPPRESS)
    ap.add_argument("--url", default="", help="远程服务地址，如 http://192.168.1.10:8000（默认本机 config 端口）")
    ap.add_argument("--token", dest="cli_token", default="", help="连接远端服务用的访问令牌（默认取本机 config.json 的 token）")
    ap.add_argument("--timeout", dest="cli_timeout", type=float, default=0.0, help="CLI 等待回包超时秒数（配合 --exec/--shot/--devices 等）")
    ap.add_argument("--vdisplay", dest="cli_vdisplay", default=None,
                    metavar="ACTION", help="虚拟屏操作：status|enable|disable|release")
    ap.add_argument("--vd-id", default="", help="虚拟屏插槽 ID（配合 --vdisplay）")
    ap.add_argument("--vd-width", type=int, default=0, help="虚拟屏宽度（配合 --vdisplay enable）")
    ap.add_argument("--vd-height", type=int, default=0, help="虚拟屏高度（配合 --vdisplay enable）")
    ap.add_argument("--vd-refresh", type=int, default=0, help="虚拟屏刷新率（配合 --vdisplay enable）")
    ap.add_argument("--diag", action="store_true", help="拉取远端被控电脑诊断报告")
    ap.add_argument("--install-service", action="store_true",
                    help="安装开机自启（Windows 登录计划任务 / Linux 用户 systemd）后退出")
    ap.add_argument("--uninstall-service", action="store_true", help="卸载开机自启后退出")
    ap.add_argument("--service-status", action="store_true", help="查询开机自启状态后退出")
    return ap.parse_args(argv)


ARGS = parse_args()
if ARGS.host:
    CONFIG["host"] = ARGS.host
if ARGS.port and ARGS.port != CONFIG["port"]:
    if not 1 <= ARGS.port <= 65535:
        log.warning("命令行端口 %s 超出合法范围 1-65535，已忽略", ARGS.port)
    else:
        CONFIG["port"] = ARGS.port
        save_config(CONFIG)   # 写回 config.json，防火墙脚本/访问地址才对得上
        log.info("端口已改为 %s 并写入 config.json（防火墙规则请重新运行 开放防火墙.bat）", ARGS.port)
if ARGS.demo:
    CONFIG["demo"] = True
if ARGS.https:
    CONFIG["https"] = True
NO_AGENT = ARGS.no_agent


# ---------- Agent ⇄ Hub 通道 ----------

def send_json(ws, obj):
    """给手机浏览器（aiohttp WebSocket）发 JSON"""
    return ws.send_str(json.dumps(obj, ensure_ascii=False))


async def link_send(link, obj):
    """给 Agent 发 JSON（本机引擎用）"""
    await link.agent_send_json(obj)


async def run_blocking(func, *args):
    """把会阻塞的同步操作丢到线程池，别卡住推流/控制通道（兼容 Python 3.8）"""
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(None, func, *args)


# 采集专用单线程池：截屏/摄像头采集都在这一个线程里跑。
# mss / cv2 的采集对象不是线程安全的，单线程能保证每次调用都在同一线程，
# 且不会和事件循环抢时间；事件循环只负责转发帧。
_CAPTURE_EXECUTOR = concurrent.futures.ThreadPoolExecutor(
    max_workers=1, thread_name_prefix="capture")


async def run_capture(func, *args):
    """在采集线程里跑一次截屏/摄像头采集，事件循环不阻塞。"""
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(_CAPTURE_EXECUTOR, func, *args)


# ---------- 推流自适应（画质/帧率档位 + 按延迟升降） ----------
# 默认档位就是 config.json 的默认值（fps 3、画质 70），不改配置、不落盘。
STREAM_MODES = {
    "smooth": {"fps": 5, "quality": 60, "max_dim": 1280},     # 流畅：帧率高，画质稍降
    "balanced": {"fps": 3, "quality": 70, "max_dim": 1600},   # 均衡：默认
    "saver": {"fps": 1, "quality": 50, "max_dim": 960},       # 省流：帧率低、画质低、降分辨率
}
# 自适应降级阶梯（相对当前档位）：每级 fps -1、画质 -15，最多降 2 级。
_ADAPT_DOWN_FPS = (0, 1, 2)
_ADAPT_DOWN_QUALITY = (0, 15, 30)


def _apply_adaptive_level(state):
    """按当前自适应级别，把 fps/画质写到运行态（只改内存，不写 config.json）。

    写的是 STREAM（采集侧读它）和 state（推流循环读它），不碰 CFG：
    CFG 是 config.json 的基准值，一旦被降级值覆盖，切档位时就找不回原画质了。
    """
    level = state.get("adaptive_level", 0)
    fps = max(1, int(state.get("base_fps", STREAM_BASE["fps"])) - _ADAPT_DOWN_FPS[level])
    quality = max(30, int(state.get("base_quality", STREAM_BASE["quality"])) - _ADAPT_DOWN_QUALITY[level])
    state["stream_fps"] = fps
    state["stream_quality"] = quality
    state["stream_max_dim"] = int(state.get("max_dim", STREAM_MODES["balanced"]["max_dim"]))
    STREAM["quality"] = quality
    STREAM["max_dim"] = state["stream_max_dim"]
    return fps, quality


def apply_stream_mode(state, mode):
    """手机端切画质档位：重置自适应级别，立刻按新档位跑。
    balanced 档用 config.json 里的 fps/画质（默认 3 / 70），基准值取 STREAM_BASE，
    不能用被自适应改过的运行值。"""
    if mode not in STREAM_MODES:
        return False
    state["stream_mode"] = mode
    if mode == "balanced":
        state["base_fps"] = STREAM_BASE["fps"]
        state["base_quality"] = STREAM_BASE["quality"]
    else:
        state["base_fps"] = STREAM_MODES[mode]["fps"]
        state["base_quality"] = STREAM_MODES[mode]["quality"]
    state["max_dim"] = STREAM_MODES[mode]["max_dim"]
    state["adaptive_level"] = 0
    state["adaptive_bad"] = 0
    state["adaptive_good"] = 0
    fps, quality = _apply_adaptive_level(state)
    try:
        if _ADAPT_CTRL is not None:
            _ADAPT_CTRL.configure(state["base_fps"], state["base_quality"], state.get("max_dim", 1280))
    except Exception:
        pass
    log.info("推流档位已切换为 %s（fps=%s，画质=%s）", mode, fps, quality)
    return True


def apply_stream_feedback(state, rtt_ms):
    """按手机端回传的往返延迟升降档：延迟连续 3 次 >800ms 降一级，
    连续 10 次 <250ms 升一级；中间值不动作，避免来回抖动。"""
    try:
        rtt = float(rtt_ms)
    except Exception:
        return
    if rtt > 800:
        state["adaptive_bad"] = state.get("adaptive_bad", 0) + 1
        state["adaptive_good"] = 0
        if state["adaptive_bad"] >= 3 and state.get("adaptive_level", 0) < 2:
            state["adaptive_level"] += 1
            state["adaptive_bad"] = 0
            fps, quality = _apply_adaptive_level(state)
            log.info("网络延迟高（rtt=%.0fms），推流自适应降级：fps=%s，画质=%s",
                     rtt, fps, quality)
    elif rtt < 250:
        state["adaptive_good"] = state.get("adaptive_good", 0) + 1
        state["adaptive_bad"] = 0
        if state["adaptive_good"] >= 10 and state.get("adaptive_level", 0) > 0:
            state["adaptive_level"] -= 1
            state["adaptive_good"] = 0
            fps, quality = _apply_adaptive_level(state)
            log.info("网络延迟恢复（rtt=%.0fms），推流自适应升级：fps=%s，画质=%s",
                     rtt, fps, quality)
    else:
        state["adaptive_bad"] = 0
        state["adaptive_good"] = 0


def new_stream_state():
    """推流运行态：档位/自适应级别只在内存里，不写 config.json。
    balanced 档的基准就是 config.json 的 fps/画质（默认 3 / 70），存在 STREAM_BASE。"""
    return {
        "stream_mode": "balanced",
        "base_fps": STREAM_BASE["fps"],
        "base_quality": STREAM_BASE["quality"],
        "adaptive_level": 0,
        "adaptive_bad": 0,
        "adaptive_good": 0,
        "stream_fps": STREAM_BASE["fps"],
        "stream_quality": STREAM_BASE["quality"],
        "stream_max_dim": STREAM_MODES["balanced"]["max_dim"],
        "max_dim": STREAM_MODES["balanced"]["max_dim"],
    }


# ---------- 第三批：四维画质引擎接线（分辨率 / 帧率 / 码率上限 / 色度 4:4:4） ----------

_QENG = {
    "v2": False,               # 是否启用四维引擎（quality_set / quality_query 置 True，旧 stream_mode 置 False）
    "choice": None,            # 当前四维选择 {res, fps, mbps, yuv444}
    "fit_w": 0, "fit_h": 0, "fit_hz": 0,
    "target_w": 0, "target_h": 0, "target_fps": 0, "max_kbps": 0,
    "level": 0, "steps_total": 1, "downgraded": False, "reason": "steady",
    "last_link_kb": 0.0, "last_rtt": 0.0, "last_step_ts": 0.0,
    "native_cache": (0, 0, 0.0),
    "host_hz_cache": (0, 0.0),  # (hz, ts)
    "stepper": None,
    "limiter": None,
    "shaper": None,
    "shaper_max_kbps": -1,
    "prefs": None,
    "device_key": "",
    "quality_gen": 0,          # 画质代际计数：每次变更自增，推流循环据此清跳帧缓存立即发新帧
}


def _qp():
    return _ext_mod("quality_presets")


def _qprefs():
    if _QENG["prefs"] is None:
        _QENG["prefs"] = _qp().QualityPrefsStore(os.path.join(BASE_DIR, "quality_prefs.json"))
    return _QENG["prefs"]


def _qeng_native_dims():
    """被控原生采集分辨率。demo 模式在四维引擎下使用 2560×1440 虚拟原生桌面（旧默认模式仍 1280×720）。"""
    if CFG.get("demo"):
        return (2560, 1440) if _QENG["v2"] else (1280, 720)
    now = time.time()
    cw, ch, cts = _QENG["native_cache"]
    if cw > 0 and ch > 0 and (now - cts) < 60.0:
        return (cw, ch)
    try:
        w, h = get_screen_size()
        w, h = int(w or 0), int(h or 0)
    except Exception:
        w, h = 0, 0
    if w <= 0 or h <= 0:
        w, h = (cw or 1920), (ch or 1080)
    _QENG["native_cache"] = (w, h, now)
    return (w, h)


def _qeng_host_hz():
    """被控屏幕物理刷新率 Hz（未知返回 0，由引擎自动帧率回退处理；demo 模式返回 144 便于体验高刷）。"""
    if CFG.get("demo"):
        return 144
    hz, ts = _QENG["host_hz_cache"]
    now = time.time()
    if now - ts < 30.0:
        return hz
    try:
        hz = int(_qp().get_host_refresh_hz() or 0)
    except Exception:
        hz = 0
    _QENG["host_hz_cache"] = (hz, now)
    return hz


def _qeng_device_key(data=None):
    d = str((data or {}).get("device") or "").strip()
    if d:
        return d[:64]
    if _QENG["device_key"]:
        return _QENG["device_key"]
    name = str(CFG.get("name") or "").strip() or socket.gethostname()
    _QENG["device_key"] = name[:64]
    return _QENG["device_key"]


def _qeng_base_jpeg_quality(choice):
    base = int(CFG.get("jpeg_quality", 70) or 70)
    base = max(30, min(95, base))
    # 4:4:4 文字清晰模式建议更高基础质量，文字边缘少振铃
    return max(base, 84) if choice.get("yuv444") else base


def _qeng_apply_info(state, info, choice):
    """把阶梯引擎算出的当前档位写入 STREAM/state（采集侧下一帧即读取生效）。"""
    qp = _qp()
    w = int(info.get("w") or 0)
    h = int(info.get("h") or 0)
    fps = max(1, int(info.get("fps") or 30))
    max_kbps = int(info.get("max_kbps") or qp.auto_kbps(w, h, fps))
    base_jq = _qeng_base_jpeg_quality(choice)
    if _QENG["limiter"] is None:
        _QENG["limiter"] = qp.BitrateLimiter(base_quality=base_jq, window=1.2)
    else:
        _QENG["limiter"].set_base_quality(base_jq)
    # 外环令牌桶整形器：码率上限变化时重置令牌与欠账，新上限立即生效
    if _QENG.get("shaper") is None:
        _QENG["shaper"] = qp.TokenBucketShaper(burst_sec=0.5)
    if int(_QENG.get("shaper_max_kbps") or -1) != int(max_kbps):
        _QENG["shaper"].reset()
        _QENG["shaper_max_kbps"] = int(max_kbps)

    sub = 0 if choice.get("yuv444") else 2
    STREAM["target_w"] = w
    STREAM["target_h"] = h
    STREAM["max_dim"] = max(w, h)
    STREAM["quality"] = int(round(min(_QENG["limiter"].q, base_jq)))
    STREAM["subsampling"] = sub
    STREAM["yuv444"] = bool(choice.get("yuv444"))

    if isinstance(state, dict):
        state["stream_fps"] = fps
        state["stream_quality"] = STREAM["quality"]
        state["stream_max_dim"] = STREAM["max_dim"]
        state["max_dim"] = STREAM["max_dim"]

    _QENG["target_w"] = w
    _QENG["target_h"] = h
    _QENG["target_fps"] = fps
    _QENG["max_kbps"] = max_kbps
    _QENG["level"] = int(info.get("level") or 0)
    _QENG["steps_total"] = int(info.get("steps_total") or 1)
    _QENG["downgraded"] = _QENG["level"] > 0
    _QENG["reason"] = str(info.get("reason") or "steady")
    _QENG["quality_gen"] += 1


def _qeng_refresh(state):
    qp = _qp()
    choice = _QENG["choice"] or qp.normalize_choice(CFG.get("quality"))
    _QENG["choice"] = choice
    if _QENG["stepper"] is None:
        _QENG["stepper"] = qp.QualityAutoStepper()
    nw, nh = _qeng_native_dims()
    adaptive = _to_bool(CFG.get("adaptive_stream"), True)
    info = _QENG["stepper"].pick(
        choice, nw, nh,
        fit_w=_QENG["fit_w"], fit_h=_QENG["fit_h"], fit_hz=_QENG["fit_hz"],
        host_hz=_qeng_host_hz(), adaptive=adaptive, now=time.monotonic(),
    )
    _QENG["last_step_ts"] = time.monotonic()
    _qeng_apply_info(state, info, choice)
    return info


def apply_quality_set(state, data):
    """处理 quality_set（增量键语义）：分辨率/帧率/码率/色度/自适应开关，并按设备记忆保存。"""
    qp = _qp()
    _QENG["v2"] = True
    dev = _qeng_device_key(data)
    _QENG["device_key"] = dev
    if "adaptive" in data and data["adaptive"] is not None:
        CFG["adaptive_stream"] = _to_bool(data["adaptive"], True)  # 运行时开关，仅内存不改 config 文件
    base_choice = _QENG["choice"] or qp.normalize_choice(CFG.get("quality"))
    choice = qp.normalize_choice(data, base_choice)
    _QENG["choice"] = choice
    fw, fh, fhz = _QENG["fit_w"], _QENG["fit_h"], _QENG["fit_hz"]
    _QENG["fit_w"], _QENG["fit_h"], _QENG["fit_hz"] = qp.normalize_fit(data, (fw, fh, fhz))

    has_choice_key = any(k in data for k in ("res", "fps", "mbps", "kbps", "yuv444"))
    if has_choice_key and _to_bool(data.get("save", True), True):
        try:
            _qprefs().set(dev, choice, save=True)  # 立即原子落盘，重启后按设备恢复
        except Exception as e:
            log.warning("画质偏好保存失败: %s", e)
        CFG["quality"] = dict(choice)
    _qeng_refresh(state)
    log.info("画质设置更新: choice=%s -> %dx%d @%dfps max=%dkbps level=%d",
             choice, _QENG["target_w"], _QENG["target_h"], _QENG["target_fps"],
             _QENG["max_kbps"], _QENG["level"])
    return choice


def handle_quality_query(state, data=None):
    """处理 quality_query / viewer 初次同步：开启四维引擎，若有该设备已存记忆且本次尚未手动设置则恢复。"""
    qp = _qp()
    data = data or {}
    dev = _qeng_device_key(data)
    is_new_device = bool(data.get("device")) and str(data.get("device"))[:64] != _QENG["device_key"]
    _QENG["v2"] = True
    _QENG["device_key"] = dev
    if not _QENG["choice"] or is_new_device:
        saved = _qprefs().get(dev)
        _QENG["choice"] = qp.normalize_choice(saved, CFG.get("quality")) if saved else qp.normalize_choice(CFG.get("quality"))
    if data.get("_initial") and not is_new_device:
        saved = _qprefs().get(dev)
        if saved and _QENG["level"] == 0 and not _QENG.get("_session_dirty"):
            _QENG["choice"] = qp.normalize_choice(saved, _QENG["choice"])
    fw, fh, fhz = _QENG["fit_w"], _QENG["fit_h"], _QENG["fit_hz"]
    _QENG["fit_w"], _QENG["fit_h"], _QENG["fit_hz"] = qp.normalize_fit(data, (fw, fh, fhz))
    _qeng_refresh(state)
    return build_quality_state(state)


def _qeng_hint_text():
    if not _QENG["downgraded"]:
        return ""
    reason = _QENG["reason"]
    choice = _QENG["choice"] or {}
    manual_note = ""
    if choice.get("res") != "auto" and choice.get("fps") != 0:
        manual_note = "（手动锁定项保持不变）"
    if reason == "encoder":
        return "电脑采集编码负载较高，已临时优化自动画质项以保证流畅%s" % manual_note
    return "检测到网络带宽紧张，已临时降低自动画质项，网络恢复后将自动回升%s" % manual_note


def _with_codec_fields(d, state):
    try:
        st = state if isinstance(state, dict) else (ENGINE_STATE.get("state") or {})
        want = _h264_cfg_mode()
        active = "h264" if (want == "h264" and st.get("source", "screen") == "screen"
                            and _H264.get("enc") is not None and _H264.get("available") is not False) else "jpeg"
        d["video_codec"] = want
        d["active_codec"] = active
        d["codec_supported"] = bool(_H264.get("available")) if _H264.get("available") is not None else True
        d["codec_reason"] = str(_H264.get("fail_reason") or "")
    except Exception:
        pass
    return d


def build_quality_state(state=None):
    """构造 quality_state 回包（max_kbps 为已解析好的当前生效上限，单位 kbps）。"""
    state = state if isinstance(state, dict) else {}
    qp = _qp()
    choice = _QENG["choice"] or qp.normalize_choice(CFG.get("quality"))
    if not _QENG["v2"]:
        # 兼容旧三档运行态：如实反映当前 fps / 尺寸
        mode = state.get("stream_mode", "balanced")
        preset = STREAM_MODES.get(mode, STREAM_MODES["balanced"])
        fps = int(state.get("stream_fps", preset["fps"]) or preset["fps"])
        mdim = int(state.get("stream_max_dim", preset["max_dim"]) or preset["max_dim"])
        nw, nh = _qeng_native_dims()
        ratio = min(1.0, mdim / float(max(1, max(nw, nh))))
        tw = int(nw * ratio) & ~1
        th = int(nh * ratio) & ~1
        choice_out = {"res": "auto", "fps": 0, "mbps": 0, "yuv444": False}
        return _with_codec_fields({
            "type": "quality_state", "choice": choice_out, "fit_hz": _QENG["fit_hz"],
            "target_w": max(2, tw), "target_h": max(2, th), "target_fps": max(1, fps),
            "max_kbps": qp.auto_kbps(max(2, tw), max(2, th), max(1, fps)),
            "yuv444": False, "can444": True, "subsampling": 2,
            "auto_fps": False, "auto_res": True,
            "adaptive": _to_bool(CFG.get("adaptive_stream"), True),
            "level": int(state.get("adaptive_level", 0) or 0), "steps_total": 1,
            "downgraded": int(state.get("adaptive_level", 0) or 0) > 0,
            "reason": "legacy_mode", "hint": "",
            "host_hz": _qeng_host_hz(), "native_w": nw, "native_h": nh,
            "jpeg_quality": int(STREAM.get("quality", 70) or 70),
        }, state)
    yuv = bool(choice["yuv444"])
    return _with_codec_fields({
        "type": "quality_state",
        "choice": {"res": choice["res"], "fps": choice["fps"], "mbps": choice["mbps"], "yuv444": yuv},
        "fit_hz": int(_QENG["fit_hz"] or 0),
        "target_w": int(_QENG["target_w"] or 0),
        "target_h": int(_QENG["target_h"] or 0),
        "target_fps": int(_QENG["target_fps"] or 0),
        "max_kbps": int(_QENG["max_kbps"] or 0),
        "yuv444": yuv,
        "can444": True,
        "subsampling": 0 if yuv else 2,
        "auto_fps": choice["fps"] == 0,
        "auto_res": choice["res"] == "auto",
        "adaptive": _to_bool(CFG.get("adaptive_stream"), True),
        "level": int(_QENG["level"] or 0),
        "steps_total": int(_QENG["steps_total"] or 1),
        "downgraded": bool(_QENG["downgraded"]),
        "reason": _QENG["reason"],
        "hint": _qeng_hint_text(),
        "host_hz": int(_qeng_host_hz() or 0),
        "native_w": int(_qeng_native_dims()[0]),
        "native_h": int(_qeng_native_dims()[1]),
        "jpeg_quality": int(STREAM.get("quality", 70) or 70),
    }, state)


def _qeng_on_feedback(state, data):
    """四维引擎下的 stream_feedback 处理：更新统计、驱动自动阶梯升降档。返回是否发生了档位变化。"""
    stats = _get_stream_stats()
    try:
        rtt = float(data.get("rtt"))
        if rtt >= 0:
            stats.record_rtt(rtt)
            _QENG["last_rtt"] = rtt
    except Exception:
        pass
    try:
        if data.get("recv_fps") is not None:
            stats.set_recv(data.get("recv_fps"))
    except Exception:
        pass
    lk = data.get("kbps")
    if lk is not None:
        try:
            _QENG["last_link_kb"] = max(0.0, float(lk))
        except Exception:
            pass
    _QENG["last_step_ts"] = time.monotonic()
    # H.264 视频流生效期间：自适应只平滑调编码码率（原地 set_bitrate，不闪屏不降清晰度档），
    # 不走 JPEG 的分辨率阶梯降档，避免软编 CPU 波动/画面静止被误判网络饥饿而越降越糊。
    if state.get("source", "screen") == "screen" and state.get("_active_codec") == "h264":
        try:
            rt_h = float(_QENG.get("last_rtt") or 0)
            base_kb = int(_QENG.get("max_kbps") or 16000)
            dyn = int(_H264.get("dyn_max_kbps") or base_kb)
            if rt_h >= 220:
                dyn = max(2500, int(dyn * 0.8))
            elif rt_h and rt_h < 80 and dyn < base_kb:
                dyn = min(base_kb, int(dyn * 1.15) + 200)
            _H264["dyn_max_kbps"] = max(2000, min(base_kb, dyn))
        except Exception:
            pass
        return False
    if _QENG["stepper"] is None or not _QENG["choice"]:
        return False
    try:
        # 修复「画面静止 → 发送码率降低 → 被误判为网络饥饿降分辨率」：
        # 手机回传的 kbps 是实测接收码率，画面静止时自然很低；只有高延迟（>=150ms）
        # 或实测收帧帧率明显低于目标（<60%）时才把实测码率当作链路供给不足依据。
        lk_in = _QENG["last_link_kb"]
        rt_now = float(_QENG["last_rtt"] or 0)
        recv_fps_now = data.get("recv_fps")
        low_fps = False
        try:
            target_fps_now = max(1, int(_QENG.get("target_fps") or state.get("stream_fps") or 30))
            if recv_fps_now is not None and float(recv_fps_now) > 0:
                low_fps = float(recv_fps_now) < target_fps_now * 0.6
        except Exception:
            low_fps = False
        if rt_now < 150.0 and not low_fps:
            # 给足充足供给裕量（2.5 倍码率上限，确保高于按 auto_kbps*NEED_SHARE 估算的 _need_kbps）
            lk_in = max(float(lk_in or 0), float(_QENG.get("max_kbps") or 12000) * 2.5)
        changed, info = _QENG["stepper"].step(lk_in, _QENG["last_rtt"], time.monotonic())
    except Exception as e:
        log.debug("画质阶梯反馈异常: %s", e)
        return False
    if changed:
        log.info("四维画质自动阶梯切换: level=%s (%s)，%dx%d @%dfps",
                 info.get("level"), info.get("reason"), info.get("w"), info.get("h"), info.get("fps"))
        _qeng_apply_info(state, info, _QENG["choice"])
    return bool(changed)


async def _qeng_periodic_step(state, link):
    """推流循环兜底：即使手机端很久没发 stream_feedback，也按本地统计周期推进阶梯并播报变档。"""
    if isinstance(state, dict) and state.get("_active_codec") == "h264":
        return
    if not _QENG["v2"] or _QENG["stepper"] is None:
        return
    now = time.monotonic()
    if now - float(_QENG.get("last_step_ts") or 0) < 2.0:
        return
    _QENG["last_step_ts"] = now
    lk = _QENG["last_link_kb"]
    rt = _QENG["last_rtt"]
    try:
        snap = _get_stream_stats().snapshot(
            target_fps=_QENG["target_fps"] or 30,
            quality=STREAM.get("quality", 70), max_dim=STREAM.get("max_dim", 1280))
        # 不把本地实际发送码率 snap["kbps"] 当链路带宽（画面静止时发送码率自然很低，会误判降档）。
        # 仅在观测到较高 RTT 时才压低链路供给估计触发降档。
        if snap.get("rtt_p50"):
            rt = float(snap["rtt_p50"])
        ref_kbps = max(4000.0, float(_QENG.get("max_kbps") or 12000))
        lk_eff = ref_kbps * 0.08 if rt >= 180.0 else ref_kbps * 2.5
        changed, info = _QENG["stepper"].step(lk_eff, rt, now)
        if changed:
            _qeng_apply_info(state, info, _QENG["choice"])
            await link_send(link, build_quality_state(state))
    except Exception as e:
        log.debug("周期阶梯兜底异常: %s", e)


# ---------- H.264 视频流编码（内嵌 PyAV libx264 → fMP4 → WebSocket → 浏览器 MSE 硬解） ----------

_H264 = {
    "enc": None,                 # 当前 H264Encoder 实例（仅在 _CAPTURE_EXECUTOR 单线程内访问）
    "sig": None,                 # (w, h, fps, max_kbps)
    "available": None,           # None 未探测 / True 可用 / False 不可用（回退 JPEG）
    "fail_reason": "",           # 回退原因
    "keyframe_req": False,       # 收到请求立即出一个 IDR 关键帧
    "gen": 0,                    # video_init 代际计数
    "seq": 0,                    # 已发送视频帧计数
    "video_init_obj": None,      # 最近一次 video_init JSON（重连/订阅补发）
    "last_init_sig": None,       # 上次广播 init 的编码器实例标识（确保每个新编码器实例只广播一次 init）
    "last_state_notified": None, # 上次通知的 (mode, active) 避免刷屏
    "last_rec_feed": 0.0,        # H.264 模式下给录屏器额外喂 JPEG 的节流时间
    "raw_support_cache": {},     # screen_grab 是否支持 return_image 参数缓存
}


def _h264_mod():
    return _ext_mod("h264_stream")


def _h264_cfg_mode() -> str:
    m = str(CFG.get("video_codec") or "h264").lower()
    return m if m in ("h264", "jpeg") else "h264"


def _h264_probe() -> tuple[bool, str]:
    try:
        ok, reason = _h264_mod().probe_availability()
    except Exception as e:
        ok, reason = False, "H.264 模块加载失败：%s" % e
    _H264["available"] = bool(ok)
    _H264["fail_reason"] = "" if ok else str(reason or "H.264 编码器不可用")
    return _H264["available"], _H264["fail_reason"]


def _h264_grab_supports_raw(screen_grab) -> bool:
    """检查抓屏函数是否支持 return_image 参数（可返回未压缩 PIL.Image，避免 JPEG 二次压缩）。"""
    if screen_grab is None:
        return False
    try:
        cached = _H264["raw_support_cache"].get(screen_grab)
    except TypeError:
        cached = None
    if cached is not None:
        return bool(cached)
    try:
        import inspect
        sig = inspect.signature(screen_grab)
        ok = "return_image" in sig.parameters
    except Exception:
        ok = False
    try:
        if len(_H264["raw_support_cache"]) >= 128:
            _H264["raw_support_cache"].clear()
        _H264["raw_support_cache"][screen_grab] = bool(ok)
    except TypeError:
        pass
    return bool(ok)


def _h264_reset_encoder():
    enc = _H264.get("enc")
    _H264["enc"] = None
    _H264["sig"] = None
    _H264["last_init_sig"] = None
    if enc is not None:
        try:
            enc.close()
        except Exception:
            pass
    _H264["video_init_obj"] = None


def _h264_state_obj(state):
    if isinstance(state, dict):
        return state
    return ENGINE_STATE.get("state") or {}


def video_codec_state_payload(state=None) -> dict:
    st = _h264_state_obj(state)
    want = _h264_cfg_mode()
    active = "h264" if (want == "h264" and st.get("source", "screen") == "screen"
                        and _H264.get("enc") is not None and _H264.get("available") is not False) else "jpeg"
    return {
        "type": "video_codec_state",
        "mode": want,
        "active": active,
        "supported": bool(_H264.get("available")) if _H264.get("available") is not None else True,
        "reason": str(_H264.get("fail_reason") or ""),
        "codec": (_H264["enc"].codec if _H264.get("enc") is not None else "") or "",
        "w": int(_H264["enc"].width) if _H264.get("enc") is not None else 0,
        "h": int(_H264["enc"].height) if _H264.get("enc") is not None else 0,
        "fps": int(_H264["enc"].fps) if _H264.get("enc") is not None else 0,
    }


def _h264_target_params(state):
    """计算本轮 H.264 目标 (tw, th, enc_fps, max_kbps)。

    关键原则：
    - 编码器实例参数 sig 只含 (tw, th, enc_fps)，且 enc_fps 收敛为稳定整数档（默认 30，高刷 60 或用户显式档），
      绝不把会被自动码控微调的 max_kbps 放进重建键，避免编码器被反复重建、每秒狂发 video_init 卡死画面！
    - 主循环节流的 state["stream_fps"] 同步设为 enc_fps，保证每秒送入编码器的帧数 == 编码器 time_base 的 fps，
      从而让 fMP4 时间戳与真实时间 1:1 推进，绝不错速或播完即卡！
    """
    tw = int(state.get("target_w") or 0)
    th = int(state.get("target_h") or 0)
    if tw <= 0 or th <= 0:
        tw = int(_QENG.get("target_w") or state.get("stream_width") or 1280)
        th = int(_QENG.get("target_h") or state.get("stream_height") or 720)
    # 尚未收到手机屏幕 fit 参数且用户未手动指定非自动分辨率时，编码长边默认封顶 1920（保护弱 CPU 与带宽）
    _c_res = (_QENG.get("choice") or {}).get("res")
    if not (_QENG.get("fit_w") or state.get("target_w")) and _c_res in (None, "", "auto"):
        lim = 1920
        if max(tw, th) > lim:
            ratio = lim / float(max(tw, th))
            tw, th = int(tw * ratio), int(th * ratio)
    tw = max(64, min(3840, tw))
    th = max(64, min(2160, th))
    if tw % 2:
        tw -= 1
    if th % 2:
        th -= 1

    choice = _QENG.get("choice") or {}
    cfps = choice.get("fps", 0)
    try:
        cfps = int(cfps or 0)
    except Exception:
        cfps = 0
    if cfps > 0:
        # 显式帧率档：映射到最近常用档（<=30 用 30，>30 用 60）
        enc_fps = 60 if cfps > 40 else 30
    else:
        enc_fps = 30   # 自动档默认 30fps：1080p 软编可稳定跑满 30fps，流畅度较旧版 3fps 提升 10 倍
    if state.get("stream_fps") != enc_fps:
        state["stream_fps"] = enc_fps

    max_kbps = int(_H264.get("dyn_max_kbps") or _QENG.get("max_kbps") or 0)
    if max_kbps <= 0:
        try:
            max_kbps = int(_qp().auto_kbps(tw, th, enc_fps))
        except Exception:
            max_kbps = 16000
    max_kbps = max(2500, min(40000, max_kbps))
    return tw, th, enc_fps, max_kbps


def _h264_capture_and_encode(screen_grab, tw, th, enc_fps, max_kbps, force_idr, want_rec_jpg):
    """在采集线程（_CAPTURE_EXECUTOR 单线程）内执行：抓原始图 → H.264 编码（可选同步喂录屏 JPEG）。"""
    t0 = time.perf_counter()
    try:
        img = screen_grab(True)
    except TypeError:
        return {"status": "not_raw"}
    except Exception as e:
        return {"status": "error", "error": "截屏失败：%s" % e}
    if img is None or not hasattr(img, "size"):
        return {"status": "no_image"}

    try:
        hs = _h264_mod()
        sig = (int(tw), int(th), int(enc_fps))   # 只含分辨率与离散帧率！码率调整原地进行不重建实例
        enc = _H264.get("enc")
        if enc is None or _H264.get("sig") != sig:
            _h264_reset_encoder()
            enc = hs.H264Encoder(tw, th, fps=enc_fps, max_kbps=max_kbps, crf=None, preset="veryfast")
            _H264["enc"] = enc
            _H264["sig"] = sig
            force_idr = True
        elif abs(int(max_kbps) - int(enc.max_kbps)) >= 1500:
            enc.set_bitrate(max_kbps)

        req_idr = bool(force_idr or _H264.get("keyframe_req"))
        now_mono = time.monotonic()
        last_ts = _H264.get("last_enc_mono")
        _H264["last_enc_mono"] = now_mono
        if last_ts is not None and 0.004 <= now_mono - last_ts <= 0.5:
            dt_sec = now_mono - last_ts
        else:
            dt_sec = 1.0 / max(1, int(enc_fps))
        res = enc.encode_packet(img, force_idr=req_idr, dt_sec=dt_sec)
        if _H264.get("keyframe_req"):
            _H264["keyframe_req"] = False
        if res is None:
            return {"status": "no_packet", "cap_ms": (time.perf_counter() - t0) * 1000.0}
        seg, is_key, is_new_init = res
        init_bytes = bytes(enc.init_bytes) if (is_new_init and enc.init_bytes) else None

        rec_jpg = None
        if want_rec_jpg:
            now_w = time.time()
            if now_w - float(_H264.get("last_rec_feed") or 0) >= 1.0 / 15.0:
                _H264["last_rec_feed"] = now_w
                try:
                    r_img = img if (img.width, img.height) == (tw, th) else img.resize((tw, th))
                    buf = io.BytesIO()
                    r_img.save(buf, "JPEG", quality=78)
                    rec_jpg = buf.getvalue()
                except Exception:
                    rec_jpg = None
        cap_ms = (time.perf_counter() - t0) * 1000.0
        return {
            "status": "ok", "seg": seg, "is_key": bool(is_key), "init": init_bytes,
            "codec": enc.codec, "w": enc.width, "h": enc.height, "fps": enc.fps,
            "cap_ms": cap_ms, "rec_jpg": rec_jpg,
        }
    except Exception as e:
        log.error("H.264 编码异常，将回退 JPEG：%s", e, exc_info=True)
        _H264["enc"] = None
        _H264["sig"] = None
        _H264["available"] = False
        _H264["fail_reason"] = "H.264 编码异常：%s" % e
        return {"status": "encode_error", "error": str(e)}


async def _stream_h264_tick(link, state, screen_grab) -> bool:
    """推流一轮 H.264 编码与发送；返回 True 表示本轮已处理，False 表示需回退走原 JPEG 路径。"""
    if not _h264_grab_supports_raw(screen_grab):
        return False
    if _H264.get("available") is None:
        ok, reason = _h264_probe()
        if not ok:
            log.warning("H.264 编码不可用，回退 JPEG 兼容模式：%s", reason)
            _H264["last_state_notified"] = ("h264", "jpeg")
            if link is not None:
                await link_send(link, video_codec_state_payload(state))
            return False
    elif _H264.get("available") is False:
        return False

    tw, th, enc_fps, max_kbps = _h264_target_params(state)
    want_rec = bool(getattr(RECORDER, "recording", False))
    res = await run_capture(_h264_capture_and_encode, screen_grab, tw, th, enc_fps, max_kbps,
                            bool(_H264.get("keyframe_req")), want_rec)

    status = res.get("status")
    if status in ("not_raw", "encode_error"):
        if status == "encode_error":
            if link is not None:
                await link_send(link, video_codec_state_payload(state))
                await link_send(link, {"type": "toast", "text": "H.264 视频编码异常，已自动切回兼容模式"})
        return False
    if status in ("no_image", "no_packet"):
        return True

    # 核心：只有 init segment 字节内容真的改变（或切源/切编码主动重置）时才下发 video_init！
    # 字节相同时沿用原 gen，新编码器首帧必为关键帧可被原解码器直接解码，0 打断无缝续播。
    init_raw = res.get("init")
    if init_raw and bytes(init_raw) != _H264.get("last_sent_init_raw"):
        _H264["last_sent_init_raw"] = bytes(init_raw)
        _H264["gen"] = int(_H264.get("gen") or 0) + 1
        init_obj = {
            "type": "video_init",
            "source": "screen",
            "codec": res["codec"],
            "width": int(res["w"]),
            "height": int(res["h"]),
            "fps": int(res["fps"]),
            "gen": _H264["gen"],
            "init": base64.b64encode(bytes(init_raw)).decode("ascii"),
        }
        _H264["video_init_obj"] = init_obj
        if link is not None:
            await link_send(link, init_obj)

    _H264["seq"] = int(_H264.get("seq") or 0) + 1
    header = {
        "type": "frame",
        "source": "screen",
        "codec": "h264",
        "key": bool(res["is_key"]),
        "gen": int(_H264.get("gen") or 1),
        "seq": _H264["seq"],
        "w": int(res["w"]),
        "h": int(res["h"]),
    }
    try:
        await link.agent_send_frame(header, res["seg"])
    except Exception as e:
        log.error("H.264 帧发送失败: %s", e)
        return True

    state["_active_codec"] = "h264"
    state["stream_width"], state["stream_height"] = int(res["w"]), int(res["h"])
    try:
        _get_stream_stats().record_frame(len(res["seg"]), res.get("cap_ms", 0.0))
    except Exception:
        pass
    if res.get("rec_jpg"):
        RECORDER.feed(res["rec_jpg"])
    max_min = int(CFG.get("record_max_minutes", 60) or 0)
    if (RECORDER.recording and max_min > 0 and RECORDER.started_at
            and time.time() - RECORDER.started_at > max_min * 60):
        ok, msg = await run_blocking(RECORDER.stop)
        if link is not None:
            await link_send(link, {"type": "toast",
                                   "text": "录制已到 %s 分钟上限，自动停止：%s" % (max_min, msg)})
            await link_send(link, RECORDER.status())

    st_sig = ("h264", "h264")
    if _H264.get("last_state_notified") != st_sig:
        _H264["last_state_notified"] = st_sig
        if link is not None:
            await link_send(link, video_codec_state_payload(state))
    return True


class NetLink:
    """远程电脑端 Agent 的通道（原来的 WSS 连接）"""

    def __init__(self, ws):
        self.ws = ws

    async def agent_send_json(self, obj):
        await self.ws.send_str(json.dumps(obj, ensure_ascii=False))

    async def agent_send_bytes(self, data):
        await self.ws.send_bytes(data)

    async def server_send_json(self, obj):
        await self.agent_send_json(obj)

    async def agent_send_frame(self, header, data, important=False):
        await self.agent_send_json(header)
        await self.agent_send_bytes(data)

    async def _recv(self):
        async for msg in self.ws:
            if msg.type == WSMsgType.TEXT:
                yield ("text", msg.data)
            elif msg.type == WSMsgType.BINARY:
                yield ("binary", msg.data)
            elif msg.type == WSMsgType.ERROR:
                return

    # 同一条连接：本端收到的就是对端发的，两个方向共用
    def agent_recv(self):
        return self._recv()

    def server_recv(self):
        return self._recv()


class LocalLink:
    """本机引擎与 Hub 之间的进程内通道（不经过网络）"""

    def __init__(self):
        self._up = asyncio.Queue()     # Agent -> Hub
        self._down = asyncio.Queue()   # Hub -> Agent

    # ---- Agent 端 ----
    async def agent_send_json(self, obj):
        self._up.put_nowait(("text", json.dumps(obj, ensure_ascii=False)))

    async def agent_send_bytes(self, data):
        self._up.put_nowait(("binary", data))

    async def agent_recv(self):
        """Agent 收：Hub 下发的指令"""
        while True:
            yield await self._down.get()

    # ---- Hub 端 ----
    async def server_send_json(self, obj):
        self._down.put_nowait(("text", json.dumps(obj, ensure_ascii=False)))

    async def server_recv(self):
        """Hub 收：Agent 上报的消息"""
        while True:
            yield await self._up.get()

    MAX_PENDING = 12   # 待转发上限：约 4 秒的画面（3fps）

    async def agent_send_frame(self, header, data, important=False):
        """发一帧画面；手机网络慢时丢掉旧帧防止内存无限增长（存证帧不丢）"""
        if isinstance(header, dict) and header.get("codec") == "h264" and not important:
            # H.264 帧间有参考依赖：本机进程内队列一般瞬时消费（真正网络瓶颈由 ViewerOut 控制），
            # 只有积压超 2 倍上限时才介入：非关键帧直接丢，关键帧到来前清空旧帧对后只发关键帧（不花屏）。
            if self._up.qsize() >= self.MAX_PENDING * 2:
                if not header.get("key"):
                    return
                kept = []
                while True:
                    try:
                        kind, payload = self._up.get_nowait()
                    except asyncio.QueueEmpty:
                        break
                    if kind == "binary":
                        continue
                    try:
                        if json.loads(payload).get("type") == "frame":
                            continue
                    except Exception:
                        pass
                    kept.append((kind, payload))
                for item in kept:
                    self._up.put_nowait(item)
            self._up.put_nowait(("text", json.dumps(header, ensure_ascii=False)))
            self._up.put_nowait(("binary", data))
            return
        if not important and self._up.qsize() >= self.MAX_PENDING:
            kept = []
            while True:
                try:
                    kind, payload = self._up.get_nowait()
                except asyncio.QueueEmpty:
                    break
                if kind == "binary":
                    continue
                try:
                    if json.loads(payload).get("type") in ("frame", "proof"):
                        continue
                except Exception:
                    pass
                kept.append((kind, payload))
            for item in kept:
                self._up.put_nowait(item)
        self._up.put_nowait(("text", json.dumps(header, ensure_ascii=False)))
        self._up.put_nowait(("binary", data))


# ---------- Hub（在线设备 / 观看者） ----------

class Hub:
    def __init__(self):
        self.agents = {}          # name -> {"link": link, "os": ..., "screen_w": ..., "screen_h": ...}
        self.viewers = set()      # ws 集合
        self.viewer_choice = {}   # ws -> 选中的设备 name（None 表示跟随默认）
        self.frames = {}          # name -> {source: bytes} 最新一帧
        self.pending_proof = {}   # name -> ts
        self.agent_stream = {}    # name -> 当前观看该设备的 viewer 数（节能统计）
        self.last_frame_ts = {}   # name -> 最近一次收到画面的时间（卡死看门狗）
        self.audio_state = {}     # name -> 最近一次音频播放状态
        self.viewer_out = {}      # ws -> ViewerOut 独立发送队列（慢连接不拖别人）
        self.frame_stats = {}     # name -> 最近帧时间/大小（健康统计）


hub = Hub()
hub.snapshot_waiters = {}   # req_id -> (viewer_ws, agent_name, ts) 一次性 JPEG 截图定向投递


def device_list():
    """生成在线设备列表（带系统信息）"""
    out = []
    for name, a in hub.agents.items():
        try:
            _note = _get_ledger().get_note(name)
        except Exception:
            _note = ""
        out.append({"name": name, "os": a.get("os", "unknown"), "note": _note,
                    "screen_w": a.get("screen_w", 1920), "screen_h": a.get("screen_h", 1080)})
    return out


def check_token(request):
    token = request.query.get("token", "")
    try:
        return secrets.compare_digest(token, str(CONFIG["token"]))
    except Exception:
        return False


async def push_notify(text):
    """把通知推到手机。渠道在 config.json 的 notify 里配置。返回给页面的提示文案。"""
    n = CONFIG.get("notify") or {}
    channel = n.get("channel", "off")
    try:
        if channel == "ntfy":
            topic = n.get("topic", "").strip()
            if not topic:
                return "未配置 ntfy 主题（config.json notify.topic）"
            server = n.get("server", "https://ntfy.sh").rstrip("/")
            async with aiohttp.ClientSession() as s:
                await s.post(f"{server}/{topic}", data=text.encode("utf-8"))
            log.info("已通过 ntfy 推送: %s", text)
            return "已推送到 ntfy，手机请查看通知栏"
        elif channel == "serverchan":
            sendkey = n.get("sendkey", "").strip()
            if not sendkey:
                return "未配置 Server酱 SendKey"
            async with aiohttp.ClientSession() as s:
                await s.post(
                    f"https://sctapi.ftqq.com/{sendkey}.send",
                    data={"title": "电脑监控通知", "desp": text},
                )
            log.info("已通过 Server酱 推送: %s", text)
            return "已推送到微信（Server酱）"
        else:
            log.info("通知(未配置推送渠道): %s", text)
            return "未配置锁屏推送渠道，仅电脑日志可见"
    except Exception as e:
        log.error("通知发送失败: %s", e)
        return f"通知发送失败: {e}"


def viewer_wants(v, agent_name):
    """判断该 viewer 是否要看这个设备"""
    choice = hub.viewer_choice.get(v)
    if choice is None:
        return list(hub.agents)[0] == agent_name if hub.agents else False
    return choice == agent_name


def viewer_targets(agent_name):
    for v in list(hub.viewers):
        if viewer_wants(v, agent_name):
            yield v


def drop_viewer(v):
    hub.viewers.discard(v)
    _vd_note_viewers(len(hub.viewers))
    hub.viewer_choice.pop(v, None)
    out = hub.viewer_out.pop(v, None)
    if out is not None:
        try:
            out.close()
        except Exception:
            pass
    try:
        loop = asyncio.get_running_loop()
        loop.create_task(_vd_broadcast_viewers())
    except Exception:
        pass


# 手机页面卡住/断网时 send 可能一直挂着，把整条推流堵死（表现为画面定格、刷新也没用）。
# 每个 viewer 的发送最多等 3 秒，超时就丢弃这个 viewer，保住其他人的画面。
SEND_TIMEOUT = 3.0


async def _close_ws(ws):
    try:
        await asyncio.wait_for(ws.close(), 1.0)
    except Exception:
        pass


async def try_send_json(ws, obj, timeout=SEND_TIMEOUT):
    try:
        await asyncio.wait_for(send_json(ws, obj), timeout)
        return True
    except asyncio.CancelledError:
        raise
    except Exception as e:
        log.warning("手机端发送失败，已丢弃这个连接（%s）", e)
        drop_viewer(ws)
        asyncio.create_task(_close_ws(ws))
        return False


async def try_send_bytes(ws, data, timeout=SEND_TIMEOUT):
    try:
        await asyncio.wait_for(ws.send_bytes(data), timeout)
        return True
    except asyncio.CancelledError:
        raise
    except Exception as e:
        log.warning("手机端收画面卡住（超过 %.1f 秒），已丢弃这个连接（%s）", timeout, e)
        drop_viewer(ws)
        asyncio.create_task(_close_ws(ws))
        return False


class ViewerOut:
    """每个观看端独立发送队列：
    - 控制/状态消息进队列按序发；
    - 画面只保留最新一帧（旧帧直接丢弃），慢连接不会拖住推流和其他观看者；
    - 发送给某个 viewer 的所有数据都串行经过这里，避免帧头/帧体与其他消息交错。
    """

    def __init__(self, ws):
        self.ws = ws
        self.queue = asyncio.Queue(maxsize=256)
        self.latest_frame = None
        self.vqueue = []            # H.264 有界保序队列
        self.priority_frames = []   # 定向一次性帧（如截图快照），不顶掉视频 latest_frame
        self.wake = asyncio.Event()
        self.closed = False
        self.needs_keyframe = False   # H.264 丢帧后进入：只放行下一个关键帧（IDR），杜绝参考链断裂花屏
        self._last_kf_kick = 0.0
        self.task = asyncio.create_task(self._run())

    def _kick_keyframe_async(self):
        """节流催编码器尽快出一个关键帧（用于丢帧恢复或新订阅，最迟几百毫秒内恢复高清画面）。"""
        now = time.monotonic()
        if now - self._last_kf_kick < 0.35:
            return
        self._last_kf_kick = now

        async def _send_kf():
            try:
                choice = hub.viewer_choice.get(self.ws)
                target = choice if choice in hub.agents else (list(hub.agents)[0] if hub.agents else None)
                if target and target in hub.agents:
                    await hub.agents[target]["link"].server_send_json(
                        {"type": "video_control", "action": "keyframe"})
            except Exception:
                pass
        try:
            asyncio.get_running_loop().create_task(_send_kf())
        except Exception:
            pass

    def enqueue_raw_pair(self, header, data):
        """独立直投一帧（header+data 配对），不参与 H.264 覆盖/丢帧判定。"""
        if self.closed:
            return False
        if len(self.priority_frames) >= 8:
            self.priority_frames.pop(0)
        self.priority_frames.append((header, data))
        self.wake.set()
        return True

    def enqueue_json(self, obj):
        if self.closed:
            return False
        if isinstance(obj, dict) and obj.get("type") == "video_init":
            # 新解码器配置到达：清掉旧配置未发出的帧，强制等紧随其后的新关键帧
            self.latest_frame = None
            self.vqueue = []
            self.needs_keyframe = True
        try:
            self.queue.put_nowait(obj)
        except asyncio.QueueFull:
            return False
        self.wake.set()
        return True

    def enqueue_frame(self, header, data):
        if self.closed:
            return False
        if isinstance(header, dict) and header.get("codec") == "h264":
            is_key = bool(header.get("key"))
            if self.needs_keyframe:
                if not is_key:
                    # 被动等编码器每秒 1 个自然 GOP 关键帧恢复，不频繁强插 IDR
                    return True
                self.needs_keyframe = False
                self.vqueue = []
                self.latest_frame = None
            elif self.latest_frame is not None:
                self.latest_frame = None
            # 有界保序队列：正常 0~1 帧不丢任何 P 帧；仅积压 >= 5 帧（真拥塞）时清积压等 IDR
            if len(self.vqueue) >= 5:
                self.vqueue = []
                if not is_key:
                    self.needs_keyframe = True
                    self.wake.set()
                    return True
            self.vqueue.append((header, data))
            self.wake.set()
            return True
        # JPEG 等独立帧：正常覆盖，同时清除视频队列与等待标记
        if self.needs_keyframe or self.vqueue:
            self.needs_keyframe = False
            self.vqueue = []
        self.latest_frame = (header, data)
        self.wake.set()
        return True

    async def _run(self):
        try:
            while not self.closed:
                self.wake.clear()
                sent_any = False
                # 优先发控制/状态消息（延迟/指令回执不被画面饿死）
                while True:
                    try:
                        obj = self.queue.get_nowait()
                    except asyncio.QueueEmpty:
                        break
                    if obj is None:
                        return
                    if not await try_send_json(self.ws, obj):
                        return
                    sent_any = True
                while self.priority_frames:
                    ph, pd = self.priority_frames.pop(0)
                    if not await try_send_json(self.ws, ph):
                        return
                    if not await try_send_bytes(self.ws, pd):
                        return
                    sent_any = True
                _n_v = 0
                while self.vqueue and _n_v < 8:
                    vh, vd = self.vqueue.pop(0)
                    if not await try_send_json(self.ws, vh):
                        return
                    if not await try_send_bytes(self.ws, vd):
                        return
                    sent_any = True
                    _n_v += 1
                if self.vqueue:
                    self.wake.set()
                frame = self.latest_frame
                if frame is not None:
                    self.latest_frame = None
                    header, data = frame
                    if not await try_send_json(self.ws, header):
                        return
                    if not await try_send_bytes(self.ws, data):
                        return
                    continue
                if sent_any and not self.wake.is_set():
                    continue
                if not self.wake.is_set():
                    try:
                        await asyncio.wait_for(self.wake.wait(), timeout=0.5)
                    except asyncio.TimeoutError:
                        pass
        except asyncio.CancelledError:
            pass
        except Exception as e:
            log.warning("观看端发送任务异常: %s", e)
        finally:
            self.closed = True

    def close(self):
        self.closed = True
        try:
            self.queue.put_nowait(None)
        except Exception:
            pass
        self.wake.set()
        t = getattr(self, "task", None)
        try:
            if t is not None and not t.done() and t is not asyncio.current_task():
                t.cancel()
        except Exception:
            pass


async def send_viewer_json(ws, obj):
    out = hub.viewer_out.get(ws)
    if out is not None:
        out.enqueue_json(obj)
        return True
    return await try_send_json(ws, obj)


async def send_viewer_frame(ws, header, data):
    out = hub.viewer_out.get(ws)
    if out is not None:
        if isinstance(header, dict) and header.get("type") == "snapshot_jpeg_result":
            out.enqueue_raw_pair(header, data)
        else:
            out.enqueue_frame(header, data)
        return True
    if await try_send_json(ws, header):
        return await try_send_bytes(ws, data)
    return False


async def recompute_streams():
    """节能：统计每个设备的观看人数，0↔非0 翻转时通知 agent 暂停/恢复推流"""
    for name in list(hub.agents):
        count = sum(1 for v in hub.viewers if viewer_wants(v, name))
        prev = hub.agent_stream.get(name, -1)
        if count == prev:
            continue
        hub.agent_stream[name] = count
        try:
            await hub.agents[name]["link"].server_send_json(
                {"type": "stream_ctrl", "on": count > 0})
            log.info("设备 %s 观看人数 %s -> %s，推流%s", name, prev, count,
                     "恢复" if count > 0 else "暂停(节能)")
        except Exception as e:
            log.error("下发推流控制失败 %s: %s", name, e)


async def broadcast_devices():
    """把当前在线设备列表发给所有 viewer"""
    devs = device_list()
    for v in list(hub.viewers):
        await send_viewer_json(v, {"type": "devices", "list": devs})


async def agent_loop(link):
    """处理电脑端（本机或远程）：注册、把画面转发给 viewer、响应控制指令"""
    name = None
    try:
        async for kind, payload in link.server_recv():
            if kind == "text":
                try:
                    data = json.loads(payload)
                except Exception:
                    continue
                t = data.get("type")
                if t == "hello" and name is None:
                    base = str(data.get("name") or "pc")[:64]
                    name = base
                    suffix = 2
                    while name in hub.agents:
                        name = f"{base}#{suffix}"
                        suffix += 1
                    if name != base:
                        log.warning("设备名 %s 已存在，本次注册为 %s", base, name)
                    hub.agents[name] = {
                        "link": link,
                        "source": "screen",
                        "os": data.get("os", "unknown"),
                        "screen_w": data.get("screen_w", 1920),
                        "screen_h": data.get("screen_h", 1080),
                    }
                    hub.frames.setdefault(name, {})
                    hub.last_frame_ts[name] = time.time()
                    log.info("电脑端上线: %s (%s)", name, data.get("os", "unknown"))
                    try:
                        _get_ledger().upsert_seen(name, os_name=data.get("os", "unknown"), online=True)
                        _get_ledger().save()
                        for _v in list(hub.viewers):
                            await send_viewer_json(_v, _ledger_payload())
                    except Exception as _e:
                        log.warning("设备台账上线记录失败: %s", _e)
                    await broadcast_devices()
                    await recompute_streams()
                    # 告诉这台电脑当前有几个手机 viewer，用于虚拟屏断线宽限回收
                    try:
                        await link.server_send_json({"type": "vdisplay_viewers", "count": len(hub.viewers)})
                    except Exception:
                        pass
                elif name is not None and t == "frame":
                    if name not in hub.agents:
                        continue
                    hub.agents[name]["source"] = data.get("source", "screen")
                    hub.agents[name]["pending_frame"] = data
                elif name is not None and t == "snapshot_jpeg_result":
                    if name in hub.agents:
                        hub.agents[name]["pending_frame"] = data
                elif name is not None and t == "video_init":
                    if name not in hub.agents:
                        continue
                    hub.agents[name]["video_init"] = data
                    hub.agents[name].pop("last_keyframe", None)
                    for v in viewer_targets(name):
                        await send_viewer_json(v, data)
                elif name is not None and t in (
                        "stats", "motion", "dir_list", "file_data", "chat",
                        "process_list", "toast", "audio_state", "camera_probe",
                        "input_lock_state", "recording_state", "ink_state",
                        "audio_loopback_state", "audio_chunk", "quick_result",
                        "monitors", "clipboard", "command_result",
                        "input_state", "vdisplay_state", "vdisplay_install_progress",
                        "stream_stats", "privacy_state", "window_list",
                        "clipboard_state", "clipboard_sync",
                        "quality_state", "audio_silence", "lan_discover_result", "ime_state",
                        "camera_state", "video_codec_state", "action_ack", "chat_history"):
                    if t == "audio_state":
                        hub.audio_state[name] = data
                    for v in viewer_targets(name):
                        await send_viewer_json(v, data)
                    if t == "toast":
                        log.info("%s: %s", name, data.get("text", ""))
                elif t == "proof" and name is not None:
                    # 下一帧二进制是存证截图，暂存时间戳
                    hub.pending_proof[name] = data.get("ts", int(time.time()))
                elif t == "notify":
                    await push_notify(data.get("text", "电脑端触发通知"))
            elif kind == "binary" and name is not None:
                # 存证截图？
                ts = hub.pending_proof.pop(name, None)
                if ts:
                    try:
                        d = time.strftime("%Y-%m-%d", time.localtime(ts))
                        sd = os.path.join(PROOF_DIR, name, d)
                        os.makedirs(sd, exist_ok=True)
                        stem = time.strftime("%H-%M-%S", time.localtime(ts))
                        path = os.path.join(sd, stem + ".jpg")
                        n = 1
                        while os.path.exists(path):
                            path = os.path.join(sd, f"{stem}-{n}.jpg")
                            n += 1
                        with open(path, "wb") as f:
                            f.write(payload)
                    except Exception as e:
                        log.error("存证失败: %s", e)
                    continue
                if name not in hub.agents:
                    continue
                _hdr0 = hub.agents[name].get("pending_frame") or {}
                if _hdr0.get("type") == "snapshot_jpeg_result":
                    hub.agents[name].pop("pending_frame", None)
                    _rid = str(_hdr0.get("req_id") or "")
                    _winfo = getattr(hub, "snapshot_waiters", {}).pop(_rid, None)
                    if _winfo and _winfo[1] == name and time.time() - _winfo[2] < 20:
                        try:
                            await send_viewer_frame(_winfo[0],
                                                   {"type": "snapshot_jpeg_result", "req_id": _rid},
                                                   payload)
                        except Exception:
                            pass
                    continue
                source = hub.agents[name]["source"]
                hub.last_frame_ts[name] = time.time()
                st = hub.frame_stats.setdefault(name, {"ts": [], "bytes": 0})
                st["ts"].append(time.time())
                if len(st["ts"]) > 40:
                    del st["ts"][:-40]
                st["bytes"] = len(payload)
                header = hub.agents[name].pop("pending_frame", None) or {
                    "type": "frame", "source": source, "agent": name}
                # 帧头以网关为准：采集端自己发的 header 可能没带 agent/source，
                # 手机端全靠 agent 判断这一帧是不是当前选中设备，缺了就会把画面整体丢掉。
                header["type"] = "frame"
                header["agent"] = name
                header["source"] = source
                if header.get("codec") == "h264":
                    # H.264：只缓存关键帧供新 viewer 秒开，不写入 JPEG 静态缓存
                    if header.get("key"):
                        hub.agents[name]["last_keyframe"] = (dict(header), payload)
                    hub.frames[name].pop(source, None)
                else:
                    hub.frames[name][source] = payload
                    if hub.agents[name].pop("video_init", None) is not None or "last_keyframe" in hub.agents[name]:
                        hub.agents[name].pop("last_keyframe", None)
                for v in viewer_targets(name):
                    await send_viewer_frame(v, header, payload)
    finally:
        if name is not None:
            entry = hub.agents.get(name)
            if entry is not None and entry.get("link") is link:
                hub.agents.pop(name, None)
                try:
                    _get_ledger().mark_offline(name)
                    _get_ledger().save()
                    await _broadcast_ledger()
                except Exception as _e:
                    log.warning("设备台账下线记录失败: %s", _e)
                hub.agent_stream.pop(name, None)
                hub.pending_proof.pop(name, None)
                hub.frames.pop(name, None)
                hub.last_frame_ts.pop(name, None)
                hub.audio_state.pop(name, None)
                hub.frame_stats.pop(name, None)
                # 选中这台设备的 viewer 改回跟随默认
                for v, c in list(hub.viewer_choice.items()):
                    if c == name:
                        hub.viewer_choice[v] = None
                log.info("电脑端离线: %s", name)
                await broadcast_devices()
                await recompute_streams()
            else:
                log.warning("设备 %s 已被新连接接管，跳过旧连接清理", name)


async def send_cached_frame(ws):
    """viewer 刚连上时，补发它当前选中设备「当前采集源」的最新一帧"""
    choice = hub.viewer_choice.get(ws)
    if hub.agents:
        target = choice if choice in hub.agents else list(hub.agents)[0]
        hub.viewer_choice[ws] = target
        source = hub.agents[target].get("source", "screen")
        vinit = hub.agents[target].get("video_init") if source == "screen" else None
        if vinit:
            out = hub.viewer_out.get(ws)
            if out is not None:
                out.needs_keyframe = True
                out.latest_frame = None
                out.vqueue = []
            await send_viewer_json(ws, vinit)
            lkf = hub.agents[target].get("last_keyframe")
            if lkf:
                await send_viewer_frame(ws, dict(lkf[0]), lkf[1])
            try:
                await hub.agents[target]["link"].server_send_json(
                    {"type": "video_control", "action": "keyframe"})
            except Exception:
                pass
        else:
            data = hub.frames.get(target, {}).get(source)
            if data:
                await send_viewer_frame(ws, {"type": "frame", "source": source, "agent": target}, data)
        audio = hub.audio_state.get(target)
        if audio:
            await send_viewer_json(ws, audio)


async def viewer_session(request, ws):
    """处理手机端连接：选择设备、接收画面、转发控制指令、触发通知"""
    hub.viewers.add(ws)
    _vd_note_viewers(len(hub.viewers))
    await _vd_broadcast_viewers()
    hub.viewer_out[ws] = ViewerOut(ws)
    try:
        await send_viewer_json(ws, {"type": "devices", "list": device_list()})
        try:
            await send_viewer_json(ws, _ledger_payload())
        except Exception:
            pass
        await send_cached_frame(ws)
        await recompute_streams()
        # 建连初次同步画质四维状态（远端若存有记忆画质则一并加载，旧版被控会静默忽略）
        try:
            _qtarget = hub.viewer_choice.get(ws)
            if _qtarget not in hub.agents and hub.agents:
                _qtarget = list(hub.agents)[0]
            if _qtarget in hub.agents:
                await hub.agents[_qtarget]["link"].server_send_json(
                    {"type": "quality_query", "_initial": True, "device": _qtarget})
        except Exception:
            pass
        async for msg in ws:
            if msg.type == WSMsgType.TEXT:
                try:
                    data = json.loads(msg.data)
                except Exception:
                    continue
                t = data.get("type")
                if t == "select":
                    target = data.get("name")
                    if target in hub.agents:
                        hub.viewer_choice[ws] = target
                        await send_viewer_json(ws, {"type": "selected", "name": target})
                        await send_cached_frame(ws)
                        await recompute_streams()
                        try:
                            await hub.agents[target]["link"].server_send_json(
                                {"type": "quality_query", "_initial": True, "device": target})
                        except Exception:
                            pass
                    else:
                        await send_viewer_json(ws, {"type": "toast", "text": f"设备 {target} 不在线"})
                elif t == "ledger_list":
                    await send_viewer_json(ws, _ledger_payload())
                elif t == "ledger_update":
                    try:
                        _get_ledger().set_note(str(data.get("name", ""))[:64], data.get("note", ""))
                        _get_ledger().save()
                    except Exception as e:
                        await send_viewer_json(ws, {"type": "toast", "text": "备注保存失败: %s" % e})
                        continue
                    await broadcast_devices()
                    await _broadcast_ledger()
                elif t == "ledger_remove":
                    try:
                        _get_ledger().remove(str(data.get("name", ""))[:64])
                        _get_ledger().save()
                    except Exception as e:
                        log.warning("移除台账失败: %s", e)
                    await _broadcast_ledger()
                elif t == "ping":
                    await send_viewer_json(ws, {"type": "pong", "ts": data.get("ts")})
                elif t == "resync":
                    # 手机端发现画面停住时自动请求：恢复推流 + 补发最新帧
                    await recompute_streams()
                    await send_cached_frame(ws)
                elif t == "set_source":
                    target = data.get("source", "screen")
                    if target not in ("screen", "camera"):
                        continue
                    choice = hub.viewer_choice.get(ws)
                    if choice not in hub.agents and hub.agents:
                        choice = list(hub.agents)[0]
                    if choice in hub.agents:
                        try:
                            payload = {"type": "set_source", "source": target}
                            if "camera_index" in data:
                                payload["camera_index"] = data.get("camera_index")
                            if data.get("reopen"):
                                payload["reopen"] = True
                            await hub.agents[choice]["link"].server_send_json(payload)
                        except Exception:
                            pass
                elif t == "camera_query":
                    choice = hub.viewer_choice.get(ws)
                    if choice not in hub.agents and hub.agents:
                        choice = list(hub.agents)[0]
                    if choice in hub.agents:
                        await hub.agents[choice]["link"].server_send_json({"type": "camera_query"})
                elif t == "snapshot_jpeg":
                    import re as _re_rid
                    rid = str(data.get("req_id") or "")[:64]
                    if rid and _re_rid.match(r"^[A-Za-z0-9_-]+$", rid):
                        now_t = time.time()
                        sw = getattr(hub, "snapshot_waiters", None)
                        if sw is None:
                            sw = hub.snapshot_waiters = {}
                        for k in [k for k, v in list(sw.items()) if now_t - v[2] > 20]:
                            sw.pop(k, None)
                        choice = hub.viewer_choice.get(ws)
                        if choice not in hub.agents and hub.agents:
                            choice = list(hub.agents)[0]
                        if choice in hub.agents:
                            sw[rid] = (ws, choice, now_t)
                            await hub.agents[choice]["link"].server_send_json(
                                {"type": "snapshot_jpeg", "req_id": rid})
                elif t == "video_codec_set":
                    choice = hub.viewer_choice.get(ws)
                    if choice not in hub.agents and hub.agents:
                        choice = list(hub.agents)[0]
                    if choice in hub.agents:
                        await hub.agents[choice]["link"].server_send_json(data)
                    else:
                        await send_viewer_json(ws, {"type": "toast", "text": "没有在线电脑"})
                elif t == "video_control":
                    choice = hub.viewer_choice.get(ws)
                    if choice not in hub.agents and hub.agents:
                        choice = list(hub.agents)[0]
                    if choice in hub.agents:
                        if data.get("action") == "subscribe":
                            vinit = hub.agents[choice].get("video_init")
                            if vinit:
                                await send_viewer_json(ws, vinit)
                        await hub.agents[choice]["link"].server_send_json(data)
                elif t == "stream_mode":
                    # 手机端切画质档位：转给正在看的电脑端采集引擎
                    choice = hub.viewer_choice.get(ws)
                    if choice not in hub.agents and hub.agents:
                        choice = list(hub.agents)[0]
                    if choice in hub.agents:
                        try:
                            await hub.agents[choice]["link"].server_send_json(data)
                        except Exception:
                            pass
                elif t == "stream_feedback":
                    # 手机端回传的往返延迟：转给电脑端做自适应升降档
                    choice = hub.viewer_choice.get(ws)
                    if choice not in hub.agents and hub.agents:
                        choice = list(hub.agents)[0]
                    if choice in hub.agents:
                        try:
                            await hub.agents[choice]["link"].server_send_json(data)
                        except Exception:
                            pass
                elif t == "notify":
                    result = await push_notify(data.get("text", "手机端手动测试通知"))
                    await send_viewer_json(ws, {"type": "toast", "text": result})
                elif t in ("overlay", "exec", "open_path", "clipboard", "blackout",
                           "mouse", "list_dir", "download", "chat", "wallpaper",
                           "snapshot", "key", "brightness", "process_list",
                           "kill_process", "proof_interval", "tts", "popup",
                           "alarm", "draw", "draw_clear", "audio_play", "audio_pause",
                           "audio_resume", "audio_stop", "audio_volume", "audio_loop",
                           "audio_force_stop", "camera_probe", "input_lock",
                           "wallpaper_restore", "record_start", "record_stop",
                           "record_status", "audio_loopback_start",
                           "audio_loopback_stop", "audio_loopback_volume",
                           "audio_loopback_status", "quick",
                           "input_lock_query", "get_monitors", "set_monitor",
                           "get_clipboard", "run_command", "input_release", "input_state",
                           "vdisplay_status", "vdisplay_enable", "vdisplay_disable",
                           "vdisplay_config", "vdisplay_set_mode", "vdisplay_release_now",
                           "vdisplay_install_driver", "vdisplay_install_status",
                           "stream_stats_query", "privacy_config", "window_list",
                           "window_focus", "clipboard_auto_sync",
                           "quality_set", "quality_query", "audio_loopback_quality",
                           "lan_discover", "ime_query", "hotkey",
                           "ink_start", "ink_stop", "ink_status", "notice_clear", "chat_history", "alarm_cancel"):
                    choice = hub.viewer_choice.get(ws)
                    if choice not in hub.agents and hub.agents:
                        choice = list(hub.agents)[0]
                    if choice in hub.agents:
                        await hub.agents[choice]["link"].server_send_json(data)
                    else:
                        await send_viewer_json(ws, {"type": "toast", "text": "没有在线电脑"})
            elif msg.type == WSMsgType.ERROR:
                break
    finally:
        drop_viewer(ws)
        # 手机端断线/切后台时可能正按着左键拖拽，这里兜底抬起，
        # 否则电脑端会一直处于「按住」状态（表现为点什么都在框选）。
        # 注意控制执行在 agent 进程里：同进程 release_all 之外，还要给在线 agent 发 input_release。
        try:
            await run_blocking(release_all)
            for _nm, _info in list(hub.agents.items()):
                try:
                    await _info["link"].server_send_json({"type": "input_release"})
                except Exception:
                    pass
        except Exception as e:
            log.warning("释放残留输入失败: %s", e)
        await recompute_streams()


def _set_tcp_nodelay(request):
    try:
        sock = request.transport.get_extra_info("socket")
        if sock is not None:
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    except Exception:
        pass


async def ws_handler(request):
    token = request.query.get("token", "")
    role = request.query.get("role", "")
    ok = False
    try:
        ok = secrets.compare_digest(token, str(CONFIG["token"]))
    except Exception:
        ok = False
    if not ok or role not in ("agent", "viewer"):
        log.warning("鉴权失败: role=%s from=%s", role, request.remote)
        return web.Response(status=401, text="unauthorized")
    ws = web.WebSocketResponse(heartbeat=30, max_msg_size=64 * 1024 * 1024)
    await ws.prepare(request)
    _set_tcp_nodelay(request)
    if role == "agent":
        await agent_loop(NetLink(ws))
    else:
        await viewer_session(request, ws)
    return ws


_INDEX_CACHE = {"key": None, "raw": b"", "gz": b""}


async def index(request):
    # 热更新过的页面放在 BASE_DIR/static/，优先使用；没有再回退到 exe 内置页面
    page = os.path.join(STATIC_OVERRIDE_DIR, "index.html")
    if not os.path.isfile(page):
        page = os.path.join(STATIC_DIR, "index.html")
    if not os.path.exists(page):
        return web.Response(status=500, text="static/index.html 缺失，请重新安装/打包")
    try:
        st = os.stat(page)
        key = (page, st.st_mtime_ns, st.st_size)
        if _INDEX_CACHE["key"] != key:
            raw = open(page, "rb").read()
            _INDEX_CACHE.update(key=key, raw=raw, gz=gzip.compress(raw, 6))
        base_headers = {"Cache-Control": "no-store, must-revalidate",
                        "Pragma": "no-cache", "Expires": "0"}
        if "gzip" in (request.headers.get("Accept-Encoding") or ""):
            return web.Response(body=_INDEX_CACHE["gz"], content_type="text/html",
                                charset="utf-8",
                                headers=dict(base_headers, **{"Content-Encoding": "gzip",
                                                              "Vary": "Accept-Encoding"}))
        return web.Response(body=_INDEX_CACHE["raw"], content_type="text/html",
                            charset="utf-8", headers=base_headers)
    except Exception as e:
        log.error("读取首页失败: %s", e)
        return web.Response(status=500, text="读取页面失败")


def _request_origin(request):
    scheme = "https" if (request.scheme == "https" or HTTPS_ENABLED) else "http"
    return "%s://%s" % (scheme, request.host)


async def qr_png(request):
    """返回带 token 的连接地址二维码 PNG"""
    if not check_token(request):
        return web.Response(status=401, text="unauthorized")
    url = str(request.query.get("url") or "").strip()
    if not url:
        url = _request_origin(request) + "/?token=" + quote(str(CONFIG["token"]))
    if len(url) > 1024:
        return web.Response(status=400, text="url too long")
    try:
        import qrcode
        img = qrcode.make(url)
        buf = io.BytesIO()
        img.save(buf, "PNG")
        return web.Response(body=buf.getvalue(), content_type="image/png",
                            headers={"Cache-Control": "no-store"})
    except Exception as e:
        log.error("生成二维码失败: %s", e)
        return web.Response(status=500, text="qrcode failed")


async def health(request):
    remote = request.remote or ""
    if remote not in ("127.0.0.1", "::1") and not check_token(request):
        return web.Response(status=401, text="unauthorized")
    now = time.time()
    fps_info = {}
    for n, st in hub.frame_stats.items():
        ts = [x for x in st.get("ts", []) if now - x <= 2.0]
        fps = len(ts) / 2.0
        fps_info[n] = {"fps": round(fps, 1),
                       "kbps": round(st.get("bytes", 0) * fps / 1024.0, 1)}
    return web.json_response({
        "ok": True,
        "agents": len(hub.agents),
        "viewers": len(hub.viewers),
        "devices": list(hub.agents),
        "port": CONFIG["port"],
        "fps": fps_info,
    })


async def proof_list(request):
    """列出某设备某天的存证截图（需要 token）"""
    if not check_token(request):
        return web.Response(status=401, text="unauthorized")
    agent = request.query.get("agent", "")
    date = request.query.get("date", time.strftime("%Y-%m-%d"))
    if ".." in agent or ".." in date or "/" in agent or "\\" in agent or "/" in date or "\\" in date:
        return web.Response(status=400, text="bad")
    d = os.path.realpath(os.path.join(PROOF_DIR, agent, date))
    root = os.path.realpath(PROOF_DIR)
    if not (d == root or d.startswith(root + os.sep)):
        return web.Response(status=400, text="bad")
    files = []
    token_q = quote(str(CONFIG["token"]), safe="")
    if os.path.isdir(d):
        for fn in sorted(os.listdir(d)):
            if fn.endswith(".jpg"):
                files.append("/proof_file?agent=" + quote(agent, safe="") + "&date=" + quote(date, safe="")
                             + "&f=" + quote(fn, safe="") + "&token=" + token_q)
    return web.json_response({"date": date, "files": files})


async def proof_file(request):
    if not check_token(request):
        return web.Response(status=401, text="unauthorized")
    agent = request.query.get("agent", "")
    date = request.query.get("date", "")
    fn = request.query.get("f", "")
    # 防目录穿越
    for part in (fn, agent, date):
        if ".." in part or "/" in part or "\\" in part:
            return web.Response(status=400, text="bad")
    path = os.path.realpath(os.path.join(PROOF_DIR, agent, date, fn))
    root = os.path.realpath(PROOF_DIR)
    if not (path == root or path.startswith(root + os.sep)):
        return web.Response(status=400, text="bad")
    if not os.path.isfile(path):
        return web.Response(status=404, text="not found")
    return web.FileResponse(path)


# ======================================================================
# 本机采集 / 控制引擎（来自原 agent，改成进程内通道）
# ======================================================================

# ---------- 截屏/摄像头 ----------

def make_screen_grabber():
    try:
        import mss
        from PIL import Image
    except ImportError:
        log.error("缺少依赖，请执行: pip install mss Pillow")
        return None
    # mss 对象不是线程安全的：不要在主线程创建、采集线程使用。
    # 改为第一次采集时（已在采集线程里）再创建，之后都在同一线程复用。
    holder = {"sct": None}

    def grab(return_image=False):
        try:
            if holder["sct"] is None:
                holder["sct"] = mss.MSS() if hasattr(mss, "MSS") else mss.mss()
            sct = holder["sct"]
            mons = sct.monitors
            idx = int(CFG.get("monitor_index", 1) or 0)
            if idx < 0 or idx >= len(mons):
                idx = 1 if len(mons) > 1 else 0
            shot = sct.grab(mons[idx])
            from PIL import Image
            img = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
            tw = int(STREAM.get("target_w", 0) or 0)
            th = int(STREAM.get("target_h", 0) or 0)
            resample = getattr(Image, "Resampling", Image).BILINEAR
            if tw > 0 and th > 0:
                if (img.width, img.height) != (tw, th):
                    img = img.resize((tw, th), resample)
            else:
                limit = stream_max_dim()
                if limit and max(img.size) > limit:
                    ratio = limit / float(max(img.size))
                    img = img.resize((max(1, int(img.width * ratio)),
                                      max(1, int(img.height * ratio))), resample)
            if CFG.get("show_cursor", True) and sys.platform == "win32":
                try:
                    import ctypes
                    from ctypes import wintypes
                    from PIL import ImageDraw

                    class _CurPoint(ctypes.Structure):
                        _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]

                    pt = _CurPoint()
                    if ctypes.windll.user32.GetCursorPos(ctypes.byref(pt)):
                        mon = mons[idx]
                        sx = img.width / float(mon.get("width") or shot.size[0])
                        sy = img.height / float(mon.get("height") or shot.size[1])
                        cx = (pt.x - int(mon.get("left", 0))) * sx
                        cy = (pt.y - int(mon.get("top", 0))) * sy
                        if 0 <= cx < img.width and 0 <= cy < img.height:
                            dr = ImageDraw.Draw(img)
                            r = max(6, int(img.width / 220))
                            dr.ellipse((cx - r, cy - r, cx + r, cy + r), outline=(255, 255, 255), width=2)
                            dr.ellipse((cx - r + 3, cy - r + 3, cx + r - 3, cy + r - 3),
                                       outline=(255, 60, 60), width=2)
                            dr.line((cx - r - 3, cy, cx + r + 3, cy), fill=(255, 255, 255), width=1)
                            dr.line((cx, cy - r - 3, cx, cy + r + 3), fill=(255, 255, 255), width=1)
                except Exception:
                    pass
            if return_image:
                return img
            buf = io.BytesIO()
            sub = int(STREAM.get("subsampling", 2))
            if sub not in (0, 1, 2):
                sub = 2
            img.save(buf, "JPEG", quality=stream_quality(), subsampling=sub, optimize=False)
            return buf.getvalue()
        except Exception as e:
            log.error("截屏失败: %s", e)
            return None
    return grab


def list_monitors():
    """列出可采集的显示器（mss 编号，0=全部合并）"""
    try:
        import mss
        sct = mss.MSS() if hasattr(mss, "MSS") else mss.mss()
        try:
            out = []
            for i, m in enumerate(sct.monitors):
                out.append({"index": i, "width": int(m.get("width", 0)),
                            "height": int(m.get("height", 0)),
                            "left": int(m.get("left", 0)), "top": int(m.get("top", 0)),
                            "primary": i == 1})
            return out
        finally:
            try:
                sct.close()
            except Exception:
                pass
    except Exception as e:
        log.warning("读取显示器列表失败: %s", e)
        return []


class Camera:
    """线程安全、设备锁定的摄像头封装（懒加载：切到摄像头才打开，切回屏幕就释放）。

    稳定性要点：
    1. 所有 cv2.VideoCapture 的 open/read/release 都在同一把 RLock 内执行，并由上层投递到
       采集单线程池串行调用——杜绝跨线程并发 read/release 引发的 0xC0000374 堆损坏崩溃与句柄竞争；
    2. 默认严格锁定配置的 camera_index（同一编号可换 DSHOW/MSMF 后端），打不开绝不擅自跳到其它编号，
       避免误开电脑上的虚拟摄像头而一直推「请切换至实体摄像头使用该应用」之类的占位画面；
    3. DirectShow 优先请求 MJPG 与合理分辨率，冷启动耐心预热最多约 3 秒，减少「指示灯亮但不出图」；
    4. 手动切源/重连传 force=True 立即绕过失败冷却；连续多轮读帧失败才释放重试，容忍瞬时抖动；
    5. 长时间完全静止的画面只做提示标记（placeholder_suspect），绝不私自中断真实画面。
    """

    def __init__(self):
        self.cap = None
        self.cv2 = None
        self._lock = threading.RLock()
        self.index_in_use = None        # 当前实际打开的摄像头编号
        self.backend_label = ""         # 当前后端名：DSHOW / MSMF / 默认
        self.state = "idle"             # idle / opening / on / unavailable
        self.last_fail = 0.0
        self.fail_reason = ""
        self.black_frames = 0
        self.black_warned = False
        self.last_small = None          # 80x60 灰度小图（推流侧移动/变化检测用）
        self.last_frame_at = 0.0        # 最近一次成功出帧的 time.time()
        self._read_errs = 0             # 连续多轮 grab 全部失败计数
        self._still_count = 0           # 连续近似静止帧计数
        self.placeholder_suspect = False

    # ---- 状态快照 ----
    def status_info(self, source):
        with self._lock:
            used = self.index_in_use
            cfg_idx = int(CFG.get("camera_index", 0) or 0)
            shown_idx = used if used is not None else (cfg_idx if cfg_idx >= 0 else 0)
            return {
                "type": "camera_state",
                "source": source if source in ("screen", "camera") else "screen",
                "state": self.state,
                "index": shown_idx,
                "used_index": used,
                "config_index": cfg_idx,
                "backend": self.backend_label or "",
                "placeholder_suspect": bool(self.placeholder_suspect),
                "message": self.fail_reason if self.state == "unavailable" else "",
            }

    def _open(self):
        """在 _lock 内调用。默认严格只开目标编号的物理摄像头。"""
        target = int(CFG.get("camera_index", 0) or 0)
        if target >= 0:
            if self._open_index(target):
                return True
        # 仅当用户明确设置 camera_index=-1 或 camera_auto_scan=true 时才扫描其它编号
        auto = target < 0 or bool(CFG.get("camera_auto_scan", False))
        if auto:
            skip = target if target >= 0 else -1
            for candidate in range(0, 6):
                if candidate == skip:
                    continue
                if self._open_index(candidate, skip_placeholder=True):
                    return True
        return False

    def _try_capture_props(self, cap):
        cv2 = self.cv2
        try:
            if CFG.get("camera_mjpg", True) and hasattr(cv2, "VideoWriter_fourcc"):
                fourcc = cv2.VideoWriter_fourcc(*"MJPG")
                cap.set(cv2.CAP_PROP_FOURCC, fourcc)
        except Exception:
            pass
        try:
            w = int(CFG.get("camera_width", 1280) or 1280)
            h = int(CFG.get("camera_height", 720) or 720)
            cap.set(cv2.CAP_PROP_FRAME_WIDTH, w)
            cap.set(cv2.CAP_PROP_FRAME_HEIGHT, h)
        except Exception:
            pass
        try:
            cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        except Exception:
            pass

    def _looks_static_placeholder(self, cap):
        """自动扫描时的小工具：连读几帧，若像素级几乎零变化则疑似虚拟设备静态提示图。
        注意：仅在自动扫描其它候选编号时调用，绝不用于用户明确指定的编号。
        """
        cv2 = self.cv2
        prev = None
        static_hits = 0
        for _ in range(4):
            time.sleep(0.1)
            ok, fr = cap.read()
            if not ok or fr is None:
                return False
            small = cv2.resize(fr, (64, 48))
            if len(small.shape) == 3:
                small = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
            if prev is not None:
                diff = float(cv2.absdiff(small, prev).mean())
                if diff < 0.05:
                    static_hits += 1
            prev = small
        return static_hits >= 3

    def _open_index(self, idx, skip_placeholder=False):
        cv2 = self.cv2
        # Windows 下默认 MSMF 经常打不开或初始化很慢，优先 DirectShow；
        # 同一物理编号换 API 后端不会跳到别的设备，安全。
        if sys.platform == "win32":
            backends = [("DSHOW", cv2.CAP_DSHOW), ("MSMF", cv2.CAP_MSMF), ("默认", cv2.CAP_ANY)]
        else:
            backends = [("默认", cv2.CAP_ANY)]
        last_err = ""
        for label, backend in backends:
            cap = None
            try:
                log.info("尝试打开摄像头：编号 %s，后端 %s", idx, label)
                cap = cv2.VideoCapture(idx, backend)
                if cap is None or not cap.isOpened():
                    raise RuntimeError("无法打开设备")
                self._try_capture_props(cap)
                # 冷启动耐心预热：USB 摄像头出流常需 1~2.5 秒，最多等 20×0.15≈3 秒
                ok, frame = False, None
                for _ in range(20):
                    ok, frame = cap.read()
                    if ok and frame is not None:
                        break
                    time.sleep(0.15)
                if not ok or frame is None:
                    raise RuntimeError("能打开但 3 秒内未读到画面（可能被其它程序独占占用）")
                if skip_placeholder and self._looks_static_placeholder(cap):
                    log.warning("编号 %s 持续输出完全静止画面，疑似虚拟摄像头占位提示图，自动模式跳过", idx)
                    raise RuntimeError("疑似虚拟摄像头占位画面")
                self.cap = cap
                self.index_in_use = idx
                self.backend_label = label
                self.state = "on"
                self.black_frames = 0
                self.black_warned = False
                self._read_errs = 0
                self._still_count = 0
                self.placeholder_suspect = False
                self.last_frame_at = time.time()
                self._update_small(frame)
                log.info("摄像头已打开（后端 %s，编号 %s，分辨率 %sx%s）",
                         label, idx, getattr(frame, "shape", [0, 0])[1], getattr(frame, "shape", [0, 0])[0])
                self.fail_reason = ""
                self.last_fail = 0.0
                return True
            except Exception as e:
                last_err = str(e)
                try:
                    if cap is not None:
                        cap.release()
                except Exception:
                    pass
                log.warning("摄像头后端 %s（编号 %s）打开失败: %s", label, idx, e)
        if last_err:
            log.warning("摄像头编号 %s 全部后端尝试失败，最后原因: %s", idx, last_err)
        return False

    def _update_small(self, frame):
        """在锁内更新 80x60 灰度小图、黑帧统计与静态占位嫌疑标记。"""
        try:
            cv2 = self.cv2
            small = cv2.resize(frame, (80, 60))
            if len(small.shape) == 3:
                small = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
            mean_val = float(small.mean())
            if mean_val < 3.0:
                self.black_frames += 1
                if self.black_frames >= 30 and not self.black_warned:
                    self.black_warned = True
                    log.warning("摄像头 #%s 已打开但连续收到全黑画面：检查镜头遮挡、隐私开关或驱动", self.index_in_use)
            else:
                self.black_frames = 0
            prev = self.last_small  # 列表或 None
            cur_list = small.flatten().tolist()
            if prev is not None and len(prev) == len(cur_list) and prev:
                # 用抽样平均绝对差判断静止，避免 numpy 依赖
                diff = sum(abs(a - b) for a, b in zip(cur_list[::7], prev[::7])) / float(len(cur_list[::7]))
                if diff < 0.2:
                    self._still_count += 1
                else:
                    self._still_count = 0
                    self.placeholder_suspect = False
                if self._still_count >= 25:
                    self.placeholder_suspect = True
            self.last_small = cur_list
        except Exception:
            self.last_small = None

    def _release_locked(self):
        if self.cap is not None:
            try:
                self.cap.release()
            except Exception:
                pass
            self.cap = None
            log.info("摄像头已关闭（编号 %s）", self.index_in_use)
        self.index_in_use = None
        self.backend_label = ""
        if self.state != "unavailable":
            self.state = "idle"
        self.last_small = None
        self.black_frames = 0
        self.black_warned = False
        self._read_errs = 0
        self._still_count = 0
        self.placeholder_suspect = False

    def release(self):
        with self._lock:
            self._release_locked()

    def _ensure_locked(self, force=False):
        target = int(CFG.get("camera_index", 0) or 0)
        if self.cap is not None:
            try:
                opened = bool(self.cap.isOpened())
            except Exception:
                opened = False
            # 若仍开着但用户改了目标编号（固定编号模式下），必须换设备重开
            if opened and (target < 0 or self.index_in_use == target):
                if self.state != "unavailable":
                    self.state = "on"
                return True
            self._release_locked()
        now = time.time()
        if not force and (now - self.last_fail < 5):
            self.state = "unavailable"
            return False
        self.state = "opening"
        cv2 = self.cv2
        if cv2 is None:
            try:
                import cv2 as _cv2
                cv2 = _cv2
            except ImportError:
                self.last_fail = now
                self.state = "unavailable"
                self.fail_reason = "摄像头组件没装：请安装 opencv-python-headless（新版 exe 已内置）"
                log.warning(self.fail_reason)
                return False
            self.cv2 = cv2
        try:
            ok = self._open()
        except Exception as e:
            ok = False
            log.error("摄像头初始化异常: %s", e)
        if not ok:
            self.last_fail = time.time()
            self.state = "unavailable"
            self.cap = None
            self.index_in_use = None
            cfg_idx = CFG.get("camera_index", 0)
            self.fail_reason = ("摄像头 #%s 打不开：可能被其它程序占用、Windows 相机权限未允许或 USB 尚未就绪。"
                                "已保持电脑屏幕画面；可点「重连」立即重试，或切换下方摄像头编号"
                                "（若画面出现「请切换至实体摄像头」提示，说明选中了虚拟设备，请换一个编号）。" % cfg_idx)
            log.warning("摄像头打不开（配置编号 %s，auto_scan=%s）", cfg_idx, CFG.get("camera_auto_scan", False))
        else:
            self.last_fail = 0.0
        return ok

    def _ensure(self, force=False):
        with self._lock:
            return self._ensure_locked(force=force)

    def grab(self):
        frame = None
        cv2 = None
        q = stream_quality()
        with self._lock:
            if not self._ensure_locked(force=False):
                return None
            try:
                ok, buf_frame = False, None
                for _ in range(3):
                    ok, buf_frame = self.cap.read()
                    if ok and buf_frame is not None:
                        break
                    time.sleep(0.05)
                if not ok or buf_frame is None:
                    self._read_errs += 1
                    # 容忍偶发抖动：连续 4 轮读不到帧（约 1~2 秒完全无画面）才释放句柄进入重试
                    if self._read_errs >= 4:
                        used = self.index_in_use
                        log.warning("摄像头 #%s 连续读帧失败，释放句柄稍后重试", used)
                        self._release_locked()
                        self.last_fail = time.time()
                        self.state = "unavailable"
                        self.fail_reason = "摄像头读帧中断，正在尝试自动恢复；也可点「重连」立即重连"
                    return None
                self._read_errs = 0
                self.state = "on"
                self.last_frame_at = time.time()
                self._update_small(buf_frame)
                frame = buf_frame
                cv2 = self.cv2
            except Exception as e:
                log.error("摄像头采集失败: %s", e)
                self._release_locked()
                self.last_fail = time.time()
                return None
        # JPEG 编码在锁外做：不碰 cap，不占用摄像头锁，画面切换/释放秒响应
        try:
            ok, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, q])
            return buf.tobytes() if ok else None
        except Exception as e:
            log.error("摄像头 JPEG 编码失败: %s", e)
            return None


# 最近一次横幅/气泡/清屏请求（demo 模式记录、供自检与测试验证参数规范化）
_NOTICE_LAST = {"overlay": None, "popup": None, "clears": 0}

# ---------- 字幕 & 黑屏（单 Tk 根 + 队列调度，避免跨线程 Tcl 崩溃） ----------

import queue as _queue
_tk_q = _queue.Queue()
_tk_root = None
_overlay_win = None
_blackout_win = None


def _tk_main():
    global _tk_root
    global _tk_dead
    try:
        import tkinter as tk
    except Exception as e:
        log.error("tkinter 不可用: %s", e)
        _tk_dead = True
        return
    try:
        _tk_root = tk.Tk()
    except Exception as e:
        log.error("图形界面不可用（字幕/弹窗/涂鸦/黑屏会失效）: %s", e)
        _tk_dead = True
        return
    _tk_root.withdraw()
    def poll():
        try:
            while True:
                fn = _tk_q.get_nowait()
                try: fn()
                except Exception as e: log.error("UI 任务: %s", e)
        except _queue.Empty:
            pass
        _tk_root.after(50, poll)
    poll()
    _tk_root.mainloop()


_tk_lock = threading.Lock()
_tk_dead = False


def _start_tk():
    if _tk_dead:
        return
    with _tk_lock:
        if _tk_dead:
            return
        for t in threading.enumerate():
            if t.name == "monitor-tk" and t.is_alive():
                return
        t = threading.Thread(target=_tk_main, name="monitor-tk", daemon=True)
        t.start()


def _post(fn):
    _start_tk()
    _tk_q.put(fn)


_overlay_gen = 0


def _notice_params(merged, kind):
    if _sn is not None:
        return _sn.normalize_notice_params(merged, kind)
    return {
        "text": str(merged.get("text") or ""), "icon": str(merged.get("icon") or ""),
        "mode": merged.get("mode", "marquee"), "pos": merged.get("pos", "top" if kind == "overlay" else "top-right"),
        "color": merged.get("color", "#f5d78e"), "bg": merged.get("bg", "#14161f"),
        "border_color": merged.get("border_color", "#d4af6a"), "border_width": 2,
        "alpha": 0.95, "font_size": 36 if kind == "overlay" else 22, "bold": True,
        "speed": 6, "duration": merged.get("duration", 20), "topmost": True,
        "click_close": True, "sound": False,
    }


def show_overlay(text="", color=None, bg=None, speed=None, duration=None, pos=None, **kw):
    """屏幕横幅（字幕）：支持 static 固定横幅 / marquee 滚动字幕、模板、颜色、字号、透明度、边框、位置与常驻。"""
    global _overlay_gen
    merged = dict(kw or {})
    merged["text"] = text if text is not None else merged.get("text", "")
    for k, v in (("color", color), ("bg", bg), ("speed", speed), ("duration", duration), ("pos", pos)):
        if v is not None and k not in merged:
            merged[k] = v
    params = _notice_params(merged, "overlay")
    _NOTICE_LAST["overlay"] = params
    if CFG.get("demo"):
        log.info("DEMO 模拟横幅: %s (%s)", params["text"][:40], params["mode"])
        return
    _overlay_gen += 1
    gen = _overlay_gen

    def work():
        global _overlay_win
        import tkinter as tk
        if _tk_root is None:
            return
        if _overlay_win is not None:
            try:
                _overlay_win.destroy()
            except Exception:
                pass
            _overlay_win = None
        txt_str = params["text"]
        if not txt_str:
            return
        root = tk.Toplevel(_tk_root)
        _overlay_win = root
        root.overrideredirect(True)
        try:
            root.attributes("-topmost", bool(params["topmost"]))
            root.attributes("-alpha", float(params["alpha"]))
        except Exception:
            pass
        sw = root.winfo_screenwidth(); sh = root.winfo_screenheight()
        x0, y0, w, h = (0, 0, sw, 90)
        if _sn is not None:
            x0, y0, w, h = _sn.overlay_geometry(
                txt_str, params["font_size"], params["pos"], sw, sh,
                border_width=params["border_width"], mode=params["mode"])
        bw = params["border_width"]
        bg_c = params["bg"]
        fg_c = params["color"]
        root.config(bg=bg_c, highlightbackground=params["border_color"], highlightthickness=bw)
        root.geometry(f"{w}x{h}+{x0}+{y0}")
        _win11_round_corners(root)

        font_t = ("Microsoft YaHei", params["font_size"], "bold" if params["bold"] else "normal")
        closed = {"v": False}

        def close_ov():
            nonlocal closed
            global _overlay_win
            if closed["v"]:
                return
            closed["v"] = True
            if _overlay_win is root:
                _overlay_win = None
            try:
                root.destroy()
            except Exception:
                pass

        close_lbl = tk.Label(root, text="✕", bg=bg_c, fg=fg_c,
                             font=("Microsoft YaHei", 13, "bold"), cursor="hand2", padx=8, pady=2)
        close_lbl.place(relx=1.0, x=-6, y=6, anchor="ne")
        close_lbl.bind("<Button-1>", lambda e: (close_ov(), "break")[-1])
        root.bind("<Button-1>", lambda e: close_ov() if params["click_close"] else None)

        if params["mode"] == "static":
            content = (params["icon"] + "  " if params["icon"] else "") + txt_str
            lbl = tk.Label(root, text=content, bg=bg_c, fg=fg_c, font=font_t,
                           justify="center", wraplength=max(200, w - 140))
            lbl.place(relx=0.5, rely=0.5, anchor="center")
            if params["click_close"]:
                lbl.bind("<Button-1>", lambda e: close_ov())
        else:
            line_text = txt_str.replace("\n", "  ")
            if params["icon"]:
                line_text = params["icon"] + "  " + line_text
            canvas = tk.Canvas(root, width=max(100, w - 60), height=max(40, h - 2 * bw - 4),
                               bg=bg_c, highlightthickness=0, bd=0)
            canvas.pack(fill="both", expand=True)
            canvas.bind("<Button-1>", lambda e: close_ov() if params["click_close"] else None)
            x = float(w)
            item = canvas.create_text(x, canvas.winfo_reqheight() / 2, text=line_text,
                                      fill=fg_c, font=font_t, anchor="w")
            # 居中绘制垂直位置（用 bbox 校准一次）
            bbox = canvas.bbox(item)
            cy = h / 2
            if bbox:
                cy = (bbox[1] + bbox[3]) / 2
                canvas.coords(item, x, cy)
            step_px = max(1, int(params["speed"]))

            def step():
                nonlocal x
                if closed["v"] or gen != _overlay_gen:
                    return
                x -= step_px
                try:
                    bb = canvas.bbox(item)
                    if bb and bb[2] < 0:
                        x = float(w)
                    canvas.coords(item, x, cy)
                except Exception:
                    return
                root.after(30, step)
            step()

        if float(params["duration"]) > 0:
            root.after(int(float(params["duration"]) * 1000), close_ov)
    _post(work)


def notice_clear(kind="all"):
    """一键清除电脑屏幕上的横幅（overlay）与角落气泡（popup）。kind: all / overlay / popup"""
    def work():
        global _overlay_win
        if _tk_root is None:
            return
        if kind in ("all", "overlay") and _overlay_win is not None:
            try:
                _overlay_win.destroy()
            except Exception:
                pass
            _overlay_win = None
        if kind in ("all", "popup"):
            for w, _pos in list(_POPUP_WINS):
                try:
                    w.destroy()
                except Exception:
                    pass
            _POPUP_WINS.clear()
    _post(work)


def set_blackout(on):
    def work():
        global _blackout_win
        import tkinter as tk
        if on:
            if _blackout_win is not None: return
            root = tk.Toplevel(_tk_root)
            _blackout_win = root
            root.attributes("-fullscreen", True)
            root.attributes("-topmost", True)
            root.overrideredirect(True)
            root.config(bg="black")
            def esc(e=None):
                global _blackout_win
                try: root.destroy()
                except Exception: pass
                _blackout_win = None
            root.bind("<Escape>", esc)
            try:
                root.focus_force()          # 抢焦点，电脑上按 Esc 才能立刻解除
            except Exception:
                pass
            root.after(30 * 60 * 1000, esc)  # 30 分钟兜底，防止人不在被永久黑屏
        else:
            if _blackout_win is not None:
                try: _blackout_win.destroy()
                except Exception: pass
                _blackout_win = None
    _post(work)


# ---------- 系统状态 ----------

# ---------- 聊天窗口 ----------

_chat_win = None
_chat_box = None        # 消息气泡滚动容器（Frame）
_chat_canvas = None     # 消息画布（Canvas）
_chat_entry = None
_chat_pin_btn = None
_CHAT_LOG = []          # 内存聊天历史 [{"who": "phone"|"pc", "name":..., "text":..., "ts":...}]
_CHAT_PIN = True
_CHAT_NICK_PC = "电脑"
_CHAT_NICK_PHONE = "手机"
_ws_ref = None
_loop = None


def set_ws(ws, loop):
    global _ws_ref, _loop
    _ws_ref = ws
    _loop = loop


def _chat_send(text, sender_name=None):
    if not text or not _ws_ref or not _loop:
        return
    try:
        asyncio.run_coroutine_threadsafe(
            link_send(_ws_ref, {"type": "chat", "from": "agent", "text": text,
                                "nick": sender_name or _CHAT_NICK_PC, "ts": int(time.time() * 1000)}),
            _loop
        )
    except Exception as e:
        log.error("聊天发送失败: %s", e)


def _chat_log_add(who, name, text):
    _CHAT_LOG.append({"who": who, "name": name, "text": str(text), "ts": int(time.time() * 1000)})
    if len(_CHAT_LOG) > 200:
        del _CHAT_LOG[:-200]


def _win11_round_corners(win):
    if sys.platform != "win32":
        return
    try:
        import ctypes
        win.update_idletasks()
        hwnd = win.winfo_id()
        ctypes.windll.dwmapi.DwmSetWindowAttribute(
            ctypes.c_void_p(hwnd), ctypes.c_uint(33), ctypes.byref(ctypes.c_int(2)), ctypes.c_uint(4))
    except Exception:
        pass


def _play_notice_sound():
    try:
        import winsound
        winsound.MessageBeep(0x40)
    except Exception:
        pass


def _ensure_chat_window():
    global _chat_win, _chat_box, _chat_canvas, _chat_entry, _chat_pin_btn
    import tkinter as tk
    if _chat_win is not None:
        try:
            _chat_win.deiconify()
            _chat_win.lift()
            return
        except Exception:
            pass
    root = tk.Toplevel(_tk_root)
    _chat_win = root
    root.title("Phone PC Monitor · 远程对话")
    root.attributes("-topmost", _CHAT_PIN)
    sw = root.winfo_screenwidth(); sh = root.winfo_screenheight()
    root.geometry(f"400x560+{max(10, sw-430)}+{max(10, min(90, sh-580))}")
    root.config(bg="#11141d")
    _win11_round_corners(root)

    # 顶部标题栏
    header = tk.Frame(root, bg="#181c27", height=46)
    header.pack(side="top", fill="x")
    header.pack_propagate(False)
    tk.Label(header, text="●  远程对话", bg="#181c27", fg="#f5d78e",
             font=("Microsoft YaHei", 11, "bold")).pack(side="left", padx=14)
    tk.Label(header, text="与电脑旁的手机聊天", bg="#181c27", fg="#8b93a7",
             font=("Microsoft YaHei", 9)).pack(side="left")

    pin_btn = tk.Button(header, text=("取消置顶" if _CHAT_PIN else "置顶窗口"),
                        bg="#232937", fg="#cfd6e4", activebackground="#2e3648",
                        relief="flat", font=("Microsoft YaHei", 9), padx=8, cursor="hand2",
                        command=lambda: _toggle_chat_pin())
    pin_btn.pack(side="right", padx=(2, 12), pady=9)
    _chat_pin_btn = pin_btn

    # 底部输入区（先 pack bottom 保证不被挤掉）
    bottom = tk.Frame(root, bg="#181c27")
    bottom.pack(side="bottom", fill="x")

    quick_row = tk.Frame(bottom, bg="#181c27")
    quick_row.pack(fill="x", padx=10, pady=(8, 2))
    for phrase in ("收到，马上来", "稍等一下", "好的👌", "操作完成啦"):
        tk.Button(quick_row, text=phrase, bg="#242b3a", fg="#c9d2e3", activebackground="#323b50",
                  relief="flat", font=("Microsoft YaHei", 8), padx=7, pady=2, cursor="hand2",
                  command=lambda p=phrase: _chat_fill_quick(p)).pack(side="left", padx=(0, 6))

    entry_row = tk.Frame(bottom, bg="#181c27")
    entry_row.pack(fill="x", padx=10, pady=(4, 10))
    entry = tk.Entry(entry_row, bg="#232937", fg="#f0f3fa", insertbackground="#f5d78e",
                     relief="flat", font=("Microsoft YaHei", 11))
    entry.pack(side="left", fill="x", expand=True, ipady=7, padx=(0, 8))
    entry.bind("<Return>", lambda e: _chat_submit())
    tk.Button(entry_row, text="发送", bg="#d8b878", fg="#1b160c", activebackground="#e8ca8c",
              relief="flat", font=("Microsoft YaHei", 10, "bold"), padx=16, cursor="hand2",
              command=_chat_submit).pack(side="right", ipady=4)
    _chat_entry = entry

    # 中间气泡画布
    wrap = tk.Frame(root, bg="#11141d")
    wrap.pack(side="top", fill="both", expand=True)
    canvas = tk.Canvas(wrap, bg="#11141d", highlightthickness=0, bd=0)
    vsb = tk.Scrollbar(wrap, orient="vertical", command=canvas.yview, width=8, troughcolor="#11141d")
    canvas.configure(yscrollcommand=vsb.set)
    vsb.pack(side="right", fill="y")
    canvas.pack(side="left", fill="both", expand=True)
    box = tk.Frame(canvas, bg="#11141d")
    win_id = canvas.create_window((0, 0), window=box, anchor="nw")
    box.bind("<Configure>", lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
    canvas.bind("<Configure>", lambda e: canvas.itemconfigure(win_id, width=e.width))

    def _on_wheel(ev):
        delta = -1 * int(ev.delta / 120) if getattr(ev, "delta", 0) else (1 if ev.num == 5 else -1)
        canvas.yview_scroll(delta, "units")
    canvas.bind_all("<MouseWheel>", _on_wheel, add="+")

    _chat_box = box
    _chat_canvas = canvas

    def on_close():
        global _chat_win, _chat_box, _chat_canvas, _chat_entry
        try:
            canvas.unbind_all("<MouseWheel>")
        except Exception:
            pass
        try:
            root.destroy()
        except Exception:
            pass
        _chat_win = None
        _chat_box = None
        _chat_canvas = None
        _chat_entry = None
    root.protocol("WM_DELETE_WINDOW", on_close)

    # 重建已有历史
    for item in _CHAT_LOG[-100:]:
        _chat_render_bubble(item)


def _toggle_chat_pin():
    global _CHAT_PIN
    _CHAT_PIN = not _CHAT_PIN
    if _chat_win is not None:
        try:
            _chat_win.attributes("-topmost", _CHAT_PIN)
            _chat_pin_btn.config(text=("取消置顶" if _CHAT_PIN else "置顶窗口"))
        except Exception:
            pass


def _chat_fill_quick(phrase):
    if _chat_entry is None:
        return
    try:
        _chat_entry.delete(0, "end")
        _chat_entry.insert(0, phrase)
        _chat_entry.focus_set()
    except Exception:
        pass


def _chat_render_bubble(item):
    import tkinter as tk
    if _chat_box is None:
        return
    try:
        is_me = item.get("who") == "pc"
        name = item.get("name") or (_CHAT_NICK_PC if is_me else _CHAT_NICK_PHONE)
        ts = int(item.get("ts") or time.time() * 1000)
        tstr = time.strftime("%H:%M", time.localtime(ts / 1000))
        row = tk.Frame(_chat_box, bg="#11141d")
        row.pack(fill="x", padx=10, pady=(6, 2))
        meta = tk.Frame(row, bg="#11141d")
        meta.pack(anchor=("e" if is_me else "w"))
        tk.Label(meta, text=f"{name}  {tstr}", bg="#11141d", fg="#7c8599",
                 font=("Microsoft YaHei", 8)).pack(side="left" if is_me else "left")
        bubble_bg = "#d8b878" if is_me else "#262d3d"
        bubble_fg = "#1b160c" if is_me else "#edf1f8"
        lbl = tk.Label(row, text=str(item.get("text") or ""), bg=bubble_bg, fg=bubble_fg,
                       font=("Microsoft YaHei", 11), wraplength=290, justify="left",
                       padx=12, pady=8)
        lbl.pack(anchor=("e" if is_me else "w"), pady=(3, 0))
        if _chat_canvas is not None:
            _chat_canvas.after_idle(lambda: _chat_canvas and _chat_canvas.yview_moveto(1.0))
    except Exception:
        pass


def _chat_submit():
    if _chat_entry is None:
        return
    text = _chat_entry.get().strip()
    if not text:
        return
    _chat_entry.delete(0, "end")
    item = {"who": "pc", "name": _CHAT_NICK_PC, "text": text, "ts": int(time.time() * 1000)}
    _chat_log_add("pc", _CHAT_NICK_PC, text)
    def work():
        _chat_render_bubble(item)
    _post(work)
    _chat_send(text)


def handle_chat(text, sender_name="", bubble=False, sound=True):
    text = str(text or "").strip()
    if not text:
        return
    name = (str(sender_name or "").strip() or _CHAT_NICK_PHONE)[:16]
    item = {"who": "phone", "name": name, "text": text, "ts": int(time.time() * 1000)}
    _chat_log_add("phone", name, text)
    def work():
        _ensure_chat_window()
        _chat_render_bubble(item)
        if _chat_win is not None:
            try:
                _chat_win.deiconify()
                _chat_win.lift()
                if sound:
                    _play_notice_sound()
            except Exception:
                pass
    if not CFG.get("demo"):
        _post(work)
    if bubble:
        do_popup(text, 6, template="dark_gold", icon="💬", duration=6, font_size=20)


# ---------- 换壁纸 ----------# ---------- 换壁纸 ----------

WALLPAPER_FILE = os.path.join(BASE_DIR, "wallpaper.jpg")
WALLPAPER_BACKUP = os.path.join(BASE_DIR, "wallpaper-backup.json")


def _get_win_wallpaper():
    try:
        import ctypes
        buf = ctypes.create_unicode_buffer(2048)
        ctypes.windll.user32.SystemParametersInfoW(0x0073, 2048, buf, 0)   # SPI_GETDESKWALLPAPER
        return buf.value
    except Exception:
        return ""


def _backup_wallpaper_once():
    try:
        if os.path.isfile(WALLPAPER_BACKUP):
            return
        old = _get_win_wallpaper()
        if old and os.path.isfile(old):
            with open(WALLPAPER_BACKUP, "w", encoding="utf-8") as f:
                json.dump({"path": old}, f, ensure_ascii=False)
            log.info("已记录原壁纸路径: %s", old)
    except Exception as e:
        log.warning("记录原壁纸失败: %s", e)


def _set_win_wallpaper(path):
    import ctypes
    ok = ctypes.windll.user32.SystemParametersInfoW(20, 0, path, 3)  # SET + UPDATEINIFILE|SENDCHANGE
    if not ok:
        raise RuntimeError("SystemParametersInfo 失败（文件可能不是有效 JPG）")


def _set_wallpaper_style_fill():
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Control Panel\Desktop", 0,
                            winreg.KEY_SET_VALUE) as k:
            winreg.SetValueEx(k, "WallpaperStyle", 0, winreg.REG_SZ, "10")   # 填充
            winreg.SetValueEx(k, "TileWallpaper", 0, winreg.REG_SZ, "0")
    except Exception:
        pass


def set_wallpaper(b64data):
    """手机传图 → 转 JPEG → 设为电脑壁纸；第一次修改前记住原壁纸，方便恢复"""
    try:
        if not b64data:
            return False
        raw = base64.b64decode(b64data)
        if not raw:
            return False
        try:
            from PIL import Image
            import io as _io
            im = Image.open(_io.BytesIO(raw)).convert("RGB")
            im.thumbnail((3840, 2160))
            im.save(WALLPAPER_FILE, "JPEG", quality=92)
        except Exception:
            with open(WALLPAPER_FILE, "wb") as f:
                f.write(raw)
        if sys.platform == "win32":
            _backup_wallpaper_once()
            _set_win_wallpaper(WALLPAPER_FILE)
            _set_wallpaper_style_fill()
        elif sys.platform == "darwin":
            subprocess.run(["osascript", "-e",
                            f'tell application "System Events" to set picture of every desktop to "{WALLPAPER_FILE}"'])
        else:
            log.warning("当前系统不支持自动换壁纸（仅 Windows/macOS）")
            return False
        log.info("壁纸已更换（%.1f KB）", len(raw) / 1024)
        return True
    except Exception as e:
        log.error("换壁纸失败: %s", e)
        return False


def restore_wallpaper():
    """恢复第一次换壁纸前记录的原壁纸"""
    try:
        if not os.path.isfile(WALLPAPER_BACKUP):
            log.warning("没有记录原壁纸（还没用本程序换过壁纸？）")
            return False
        with open(WALLPAPER_BACKUP, encoding="utf-8") as f:
            path = (json.load(f) or {}).get("path", "")
        if not path or not os.path.isfile(path):
            log.warning("原壁纸文件不存在: %s", path)
            return False
        if sys.platform == "win32":
            _set_win_wallpaper(path)
        elif sys.platform == "darwin":
            subprocess.run(["osascript", "-e",
                            f'tell application "System Events" to set picture of every desktop to "{path}"'])
        else:
            return False
        log.info("已恢复原壁纸: %s", path)
        return True
    except Exception as e:
        log.error("恢复壁纸失败: %s", e)
        return False


# ---------- 鼠标 ----------

_mouse = None
_mouse_err = None
def get_mouse():
    global _mouse, _mouse_err
    if _mouse is None and _mouse_err is None:
        try:
            from pynput.mouse import Controller
            _mouse = Controller()
            log.info("pynput 鼠标初始化成功")
        except Exception as e:
            _mouse_err = str(e)
            log.error("pynput 鼠标初始化失败: %s（请 pip install pynput）", e)
    return _mouse



# ---------- 虚拟屏管理（单例，惰性初始化） ----------

_vd_mgr = None
_vd_mgr_lock = threading.Lock()


def _vd_note_viewers(count):
    """viewer 数量变化时喂给虚拟屏状态机（注意：在 viewer_session/drop_viewer 里同步调用，必须快）。"""
    mgr = get_vd_manager(create=False)
    if mgr is not None:
        try:
            mgr.note_viewers(int(count))
        except Exception as e:
            log.warning("虚拟屏 viewer 计数处理失败: %s", e)


async def _vd_broadcast_viewers():
    """把当前 viewer 数推给所有在线 agent（本机引擎靠它做宽限回收）。"""
    msg = {"type": "vdisplay_viewers", "count": len(hub.viewers)}
    for name, info in list(hub.agents.items()):
        try:
            await info["link"].server_send_json(msg)
        except Exception:
            pass


_vd_installer = None
_vd_installer_lock = threading.Lock()
_vd_install_sinks = {}   # link_id -> (loop, link)，记录需要接收安装进度的会话


def get_vd_installer(create=True):
    """驱动安装器单例。安装进度由后台线程产生，用 call_soon_threadsafe 投递回各会话 loop。"""
    global _vd_installer
    with _vd_installer_lock:
        if _vd_installer is not None or not create:
            return _vd_installer
        if _vds is None or _vd is None:
            return None
        backend = create_backend_safe()
        inst = _vds.DriverInstaller(backend)

        def _push_progress(snap):
            for lid, (loop, link) in list(_vd_install_sinks.items()):
                try:
                    if loop.is_closed():
                        _vd_install_sinks.pop(lid, None)
                        continue
                    loop.call_soon_threadsafe(_schedule_link_json, link, dict(snap))
                except Exception:
                    _vd_install_sinks.pop(lid, None)

        inst.add_listener(_push_progress)
        _vd_installer = inst
        return _vd_installer


def create_backend_safe():
    return _vd.create_backend(list_monitors_fn=list_monitors)


def _schedule_link_json(link, obj):
    """在所属事件循环里投递一条 JSON（安装进度推送）。"""
    try:
        loop = asyncio.get_running_loop()
        loop.create_task(link_send(link, obj))
    except Exception:
        pass


def get_vd_manager(create=True):
    global _vd_mgr
    with _vd_mgr_lock:
        if _vd_mgr is not None or not create:
            return _vd_mgr
        if _vd is None:
            log.warning("虚拟屏模块未加载: %s", _vd_import_err)
            return None

        def _on_blackout(on):
            try:
                set_blackout(bool(on))
            except Exception as e:
                log.warning("虚拟屏联动黑屏失败: %s", e)

        backend = _vd.create_backend(list_monitors_fn=list_monitors)
        _vd_mgr = _vd.VDisplayManager(
            backend=backend,
            grace_seconds=int(CFG.get("vdisplay_grace_seconds", 30)),
            auto_reclaim=bool(CFG.get("vdisplay_auto_reclaim", True)),
            auto_disconnect_physical=bool(CFG.get("vdisplay_disconnect_physical", False)),
            on_blackout=_on_blackout,
            on_monitor_switch=None,   # 推流切换由 dispatch 在会话里做（要改对应会话的 restart_at）
        )
        return _vd_mgr


# ---------- 输入状态：按住的按钮 / 粘滞的修饰键 ----------
# 远控里「按住拖动」「框选文字」「Shift+点选」都要求按下和抬起是两次独立指令；
# 只发 click（down+up 一体）就永远做不到。这里把按下的东西记下来，
# 断连时统一抬起，避免键留在被控端（用户会以为电脑卡死）。
_held_buttons = set()
_held_mods = set()
_held_lock = threading.Lock()

_btn_map_cache = None
_mod_map_cache = None


def _button_map():
    """pynput 的 Button 枚举；pynput 不可用时返回空表（调用方按空处理）。"""
    global _btn_map_cache
    if _btn_map_cache is None:
        try:
            from pynput.mouse import Button
            _btn_map_cache = {"left": Button.left, "right": Button.right, "middle": Button.middle}
            for _k, _attr in (("x1", "x1"), ("x2", "x2"), ("back", "x1"), ("forward", "x2")):
                if hasattr(Button, _attr):
                    _btn_map_cache[_k] = getattr(Button, _attr)
        except Exception:
            _btn_map_cache = {}
    return _btn_map_cache


def _mod_map():
    global _mod_map_cache
    if _mod_map_cache is None:
        try:
            from pynput.keyboard import Key
            _mod_map_cache = {"ctrl": Key.ctrl, "alt": Key.alt, "shift": Key.shift, "win": Key.cmd}
        except Exception:
            _mod_map_cache = {}
    return _mod_map_cache


def held_state():
    """当前按住的东西，给前端做状态回显/自检用。"""
    with _held_lock:
        return {"buttons": sorted(_held_buttons), "modifiers": sorted(_held_mods)}


def release_all():
    """抬起所有我们按下过的鼠标按钮和修饰键。

    在「前端断开 / 切换被控端 / 退出全屏」时调用。漏掉这一步的后果是：
    用户拖拽中途手机切后台，电脑端鼠标左键一直是按下状态，桌面表现为
    「点什么都在框选」，且用户完全不知道该去哪儿松开。
    """
    released = []
    with _held_lock:
        buttons, mods = list(_held_buttons), list(_held_mods)
        _held_buttons.clear()
        _held_mods.clear()
    m = _mouse
    if m is not None and buttons:
        bm = _button_map()
        for name in buttons:
            b = bm.get(name)
            if b is None:
                continue
            try:
                m.release(b)
                released.append("mouse:" + name)
            except Exception as e:
                log.warning("释放鼠标按钮失败 %s: %s", name, e)
    kb = _kbd
    if kb is not None and mods:
        km = _mod_map()
        for name in mods:
            k = km.get(name)
            if k is None:
                continue
            try:
                kb.release(k)
                released.append("key:" + name)
            except Exception as e:
                log.warning("释放修饰键失败 %s: %s", name, e)
    if released:
        log.info("已释放残留输入: %s", ", ".join(released))
    return released


def do_mouse(data):
    """data 兼容旧格式，并支持按下/释放分离：

    定位/滚动：{x,y} 绝对坐标 / {dx,dy} 相对位移 / {scroll:[x,y]}
    旧式点击：{click:"left"|"right"|"double"}（down+up 一体，保留兼容）
    新式按住：{btn:"left"|"right"|"middle", action:"down"|"up"|"click"}
    全部释放：{release:"all"}（断开/退出全屏时前端兜底调用）
    """
    if data.get("release") == "all":
        release_all()
        return
    m = get_mouse()
    if not m:
        log.warning("鼠标未就绪: %s", _mouse_err)
        return
    try:
        if "x" in data and "y" in data and not data.get("rel"):
            m.position = (int(data["x"]), int(data["y"]))
        elif data.get("dx") or data.get("dy"):
            dx = max(-2000, min(2000, int(data.get("dx", 0) or 0)))
            dy = max(-2000, min(2000, int(data.get("dy", 0) or 0)))
            # Pointer Lock 游戏鼠标：Windows 用 mouse_event(MOUSEEVENTF_MOVE) 真相对位移，
            # 不会被屏幕边缘卡住；非 Windows 或调用失败回退 pynput 坐标累加。
            _done_rel = False
            if data.get("rel") and sys.platform == "win32":
                try:
                    import ctypes
                    ctypes.windll.user32.mouse_event(0x0001, dx, dy, 0, 0)
                    _done_rel = True
                except Exception:
                    _done_rel = False
            if not _done_rel:
                pos = m.position
                m.position = (int(pos[0] + dx), int(pos[1] + dy))
        scroll = data.get("scroll")
        if scroll:
            try:
                m.scroll(int(scroll[0]), int(scroll[1]))
            except Exception:
                pass

        # 新式：按下 / 抬起分离（拖拽、框选、Ctrl+点选靠它）
        btn_name = str(data.get("btn", "")).lower()
        action = str(data.get("action", "")).lower()
        if btn_name and action in ("down", "up", "click"):
            bm = _button_map()
            b = bm.get(btn_name)
            if b is None:
                log.warning("未知鼠标按钮: %s", btn_name)
                return
            if action == "down":
                m.press(b)
                with _held_lock:
                    _held_buttons.add(btn_name)
            elif action == "up":
                m.release(b)
                with _held_lock:
                    _held_buttons.discard(btn_name)
            else:
                m.click(b)
            return

        click = data.get("click", "none")
        if click == "left":
            m.click(_button_map()[("left")])
        elif click == "right":
            m.click(_button_map()[("right")])
        elif click == "double":
            m.click(_button_map()[("left")], 2)
    except Exception as e:
        log.error("鼠标失败: %s", e)


_last_cam_mouse_block = [0]
_last_cam_mouse_block_log = [0.0]

# ---------- 在岗检测 ----------

last_activity = time.time()

def _on_activity(x=None, y=None, button=None, pressed=None, key=None):
    global last_activity
    last_activity = time.time()

def start_presence_listener():
    try:
        from pynput import mouse, keyboard
        mouse.Listener(on_move=_on_activity, on_click=_on_activity).start()
        keyboard.Listener(on_press=_on_activity).start()
        log.info("在岗检测已启动")
    except Exception as e:
        log.warning("在岗检测未启动: %s", e)


_kbd = None
_kbd_err = None
_kbd_lock = threading.Lock()


def get_keyboard():
    """复用一个 pynput 键盘控制器：每敲一个键都新建 Controller 会有明显延迟。"""
    global _kbd, _kbd_err
    if _kbd is None and _kbd_err is None:
        try:
            from pynput.keyboard import Controller
            _kbd = Controller()
            log.info("pynput 键盘初始化成功")
        except Exception as e:
            _kbd_err = str(e)
            log.error("pynput 键盘初始化失败: %s（请 pip install pynput）", e)
    return _kbd


# 单次整段注入上限：超长文本一次 type 会占用键盘锁很久，截断比卡住好
TEXT_INJECT_MAX = 8000

def _win32_unicode_type(text):
    """用 Windows SendInput + KEYEVENTF_UNICODE 一次性注入整段文本（UTF-16 码元序列）。

    不经键盘布局/输入法转换；成功返回 True，失败返回 False 由调用方回退 pynput kb.type。
    """
    if sys.platform != "win32" or not text:
        return False
    try:
        import ctypes
        from ctypes import wintypes

        INPUT_KEYBOARD = 1
        KEYEVENTF_UNICODE = 0x0004
        KEYEVENTF_KEYUP = 0x0002

        class KEYBDINPUT(ctypes.Structure):
            _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD),
                        ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD),
                        ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong))]

        class _INPUT_UNION(ctypes.Union):
            _fields_ = [("ki", KEYBDINPUT), ("padding", ctypes.c_byte * 32)]

        class INPUT(ctypes.Structure):
            _anonymous_ = ("u",)
            _fields_ = [("type", wintypes.DWORD), ("u", _INPUT_UNION)]

        raw = text.encode("utf-16-le", errors="ignore")
        units = [raw[i] | (raw[i + 1] << 8) for i in range(0, len(raw) - 1, 2)]
        if not units:
            return False
        arr = (INPUT * (len(units) * 2))()
        for idx, u in enumerate(units):
            arr[idx * 2].type = INPUT_KEYBOARD
            arr[idx * 2].ki.wVk = 0
            arr[idx * 2].ki.wScan = u
            arr[idx * 2].ki.dwFlags = KEYEVENTF_UNICODE
            arr[idx * 2 + 1].type = INPUT_KEYBOARD
            arr[idx * 2 + 1].ki.wVk = 0
            arr[idx * 2 + 1].ki.wScan = u
            arr[idx * 2 + 1].ki.dwFlags = KEYEVENTF_UNICODE | KEYEVENTF_KEYUP
        sent = ctypes.windll.user32.SendInput(len(arr), arr, ctypes.sizeof(INPUT))
        if int(sent) != len(arr):
            log.warning("SendInput Unicode 部分注入：%s/%s", sent, len(arr))
        return int(sent) > 0
    except Exception as e:
        log.warning("SendInput Unicode 注入失败，回退 kb.type: %s", e)
        return False



def do_key(data):
    """支持: key=特殊键名 / modifiers=[ctrl/alt/shift/win] / char=单个字符 / text=整段文字 / mod_action=down|up

    注意：整段文字用 kb.type() 输入是逐字符模拟，几百字会耗时数秒。
    这个函数必须丢到线程池里跑（dispatch 里已经改成 run_blocking），
    否则会卡住推流和控制回执。
    """
    with _kbd_lock:
        _do_key_inner(data)


def _do_key_inner(data):
    try:
        kb = get_keyboard()
        if kb is None:
            log.warning("键盘未就绪: %s", _kbd_err)
            return
        # 整段文字一次注入：前端不要再逐字发 key，几百字逐字 echo 要好几秒。
        # 这里只在 Controller 层做，不需要 pynput 的 Key 枚举，先处理。
        if "text" in data:
            txt = str(data.get("text", ""))[:TEXT_INJECT_MAX]
            if txt:
                if not (sys.platform == "win32" and _win32_unicode_type(txt)):
                    kb.type(txt)
                log.info("整段输入 %d 字", len(txt))
            return
        # 粘滞修饰键：单独按下/抬起，配合鼠标点击实现 Ctrl+点选、Shift+框选
        mod_action = str(data.get("mod_action", "")).lower()
        if mod_action in ("down", "up"):
            for name in data.get("modifiers", []):
                k = _mod_map().get(name)
                if k is None:
                    continue
                if mod_action == "down":
                    kb.press(k)
                    with _held_lock:
                        _held_mods.add(name)
                else:
                    kb.release(k)
                    with _held_lock:
                        _held_mods.discard(name)
            log.info("修饰键 %s: %s", mod_action, ",".join(data.get("modifiers", [])))
            return
        # 普通字符输入（兼容旧前端）：也不需要 Key 枚举
        if "char" in data:
            kb.type(data["char"])
            return
        from pynput.keyboard import Key
        # 特殊键
        key_norm = str(data.get("key", "") or "").strip().lower()
        _alias = {"del": "delete", "escape": "esc", "return": "enter",
                  "pgup": "pageup", "pgdn": "pagedown", "ins": "insert",
                  "prtsc": "print_screen", "capslock": "caps_lock", "caps": "caps_lock",
                  "numlock": "num_lock"}
        key_norm = _alias.get(key_norm, key_norm)
        # Windows 音量键：pynput 的 media 键在部分系统/无音频设备时不生效，改用虚拟键码模拟
        if sys.platform == "win32" and key_norm in ("volume_up", "volume_down", "volume_mute"):
            try:
                import ctypes
                vk = {"volume_up": 0xAF, "volume_down": 0xAE, "volume_mute": 0xAD}[key_norm]
                user32 = ctypes.windll.user32
                user32.keybd_event(vk, 0, 0, 0)
                user32.keybd_event(vk, 0, 2, 0)
                log.info("音量键(虚拟键码): %s", key_norm)
            except Exception as e:
                log.error("音量键失败: %s", e)
            return
        kmap = {
            "right": Key.right, "left": Key.left,
            "up": Key.up, "down": Key.down,
            "esc": Key.esc, "space": Key.space,
            "enter": Key.enter, "backspace": Key.backspace,
            "tab": Key.tab, "delete": Key.delete, "insert": Key.insert,
            "caps_lock": Key.caps_lock, "num_lock": Key.num_lock,
            "print_screen": getattr(Key, "print_screen", Key.esc),
            "menu": getattr(Key, "menu", Key.ctrl_l),
            "home": Key.home, "end": Key.end,
            "pageup": Key.page_up, "pagedown": Key.page_down,
            "volume_up": Key.media_volume_up,
            "volume_down": Key.media_volume_down,
            "volume_mute": Key.media_volume_mute,
        }
        for _fi in range(1, 13):
            _kv = getattr(Key, "f%d" % _fi, None)
            if _kv is not None:
                kmap["f%d" % _fi] = _kv
        k = kmap.get(key_norm)
        is_mac = (sys.platform == "darwin")
        mods = []
        for m in data.get("modifiers", []):
            ml = str(m).strip().lower()
            if ml == "ctrl":
                mods.append(Key.cmd if is_mac else Key.ctrl)
            elif ml == "alt":
                mods.append(Key.alt)
            elif ml == "shift":
                mods.append(Key.shift)
            elif ml in ("win", "cmd", "super", "meta"):
                mods.append(Key.ctrl if is_mac else Key.cmd)
        if k is None:
            # 字母/数字/标点等单字符也能按（Ctrl+C / Ctrl+V / Ctrl+Z / Win+D 等组合键要用）
            if len(key_norm) != 1:
                return
            k = key_norm
        for m in mods: kb.press(m)
        kb.press(k); kb.release(k)
        for m in reversed(mods): kb.release(m)
        log.info("按键: %s mods=%s", key_name, mods)
    except Exception as e:
        log.error("按键失败: %s", e)


_tts_procs = []


def do_tts(text):
    """TTS 语音播报（记录进程，方便强制停止）"""
    try:
        import subprocess
        text = text.replace("'", "''")
        proc = subprocess.Popen([
            "powershell", "-Command",
            f"Add-Type -AssemblyName System.Speech; "
            f"$s=New-Object System.Speech.Synthesis.SpeechSynthesizer; "
            f"$s.Speak('{text}')"
        ])
        _tts_procs.append(proc)
        _tts_procs[:] = [x for x in _tts_procs if x.poll() is None]
        log.info("TTS: %s", text[:50])
    except Exception as e:
        log.error("TTS失败: %s", e)


_POPUP_WINS = []   # [(win, pos)] 最新弹出的排在列表最前（最靠屏幕边缘）


def _relayout_popups():
    """在 tk 主线程内重排所有存活气泡：清理已销毁窗口，同位置气泡按 stack_index 自动错开补位。"""
    alive = []
    for w, pos in _POPUP_WINS:
        try:
            if w.winfo_exists():
                alive.append((w, pos))
        except Exception:
            pass
    _POPUP_WINS[:] = alive
    counters = {}
    sw = _tk_root.winfo_screenwidth()
    sh = _tk_root.winfo_screenheight()
    for w, pos in _POPUP_WINS:
        si = counters.get(pos, 0)
        counters[pos] = si + 1
        try:
            ww = int(w.winfo_width() or 360)
            hh = int(w.winfo_height() or 80)
            if _sn is not None:
                gx, gy, gw, gh = _sn.popup_geometry("", "", 22, pos, sw, sh, stack_index=si)
                # 高度由气泡自身决定，只按位置与堆叠层数偏移
                margin = 26
                if pos.startswith("bottom"):
                    nx, ny = sw - ww - margin, sh - hh - margin * 2 - si * (hh + 12)
                    if pos == "bottom-left":
                        nx = margin
                    elif pos == "bottom-center":
                        nx = max(margin, (sw - ww) // 2)
                elif pos == "center":
                    nx, ny = max(0, (sw - ww) // 2), max(0, (sh - hh) // 2)
                else:
                    nx = margin if pos.endswith("left") else (sw - ww - margin if pos.endswith("right") else max(margin, (sw - ww) // 2))
                    ny = margin + si * (hh + 12)
                w.geometry(f"{ww}x{hh}+{int(nx)}+{int(max(0, ny))}")
            w.lift()
        except Exception:
            pass


def do_popup(text, duration=5, **kw):
    """电脑屏幕角落弹气泡：支持模板、位置（7 选）、字号、颜色、边框、透明度、图标、点击关闭与多条自动堆叠。"""
    merged = dict(kw or {})
    merged["text"] = text if text is not None else merged.get("text", "")
    if duration is not None and "duration" not in merged:
        merged["duration"] = duration
    merged["mode"] = "static"
    params = _notice_params(merged, "popup")
    _NOTICE_LAST["popup"] = params
    if CFG.get("demo"):
        log.info("DEMO 模拟气泡: %s", params["text"][:40])
        return

    def work():
        import tkinter as tk
        if _tk_root is None:
            return
        body = (params["icon"] + "  " if params["icon"] else "") + params["text"]
        if not body.strip():
            return
        win = tk.Toplevel(_tk_root)
        win.overrideredirect(True)
        try:
            win.attributes("-topmost", bool(params["topmost"]))
            win.attributes("-alpha", float(params["alpha"]))
        except Exception:
            pass
        bw = params["border_width"]
        bg_c = params["bg"]
        fg_c = params["color"]
        win.config(bg=bg_c, highlightbackground=params["border_color"], highlightthickness=bw)
        _POPUP_WINS.insert(0, (win, params["pos"]))

        lbl = tk.Label(win, text=body, bg=bg_c, fg=fg_c,
                       font=("Microsoft YaHei", params["font_size"], "bold" if params["bold"] else "normal"),
                       wraplength=520, justify="left", padx=16, pady=12)
        lbl.pack(expand=True, fill="both")
        close_tip = tk.Label(win, text="✕", bg=bg_c, fg=fg_c, font=("Microsoft YaHei", 10, "bold"))
        close_tip.place(relx=1.0, x=-6, y=2, anchor="ne")

        closed = {"v": False}

        def close_me():
            if closed["v"]:
                return
            closed["v"] = True
            _POPUP_WINS[:] = [(w, p) for (w, p) in _POPUP_WINS if w is not win]
            try:
                win.destroy()
            except Exception:
                pass
            _relayout_popups()

        close_tip.bind("<Button-1>", lambda e: (close_me(), "break")[-1])
        if params["click_close"]:
            win.bind("<Button-1>", lambda e: close_me())
            lbl.bind("<Button-1>", lambda e: close_me())

        # 先按内容估算尺寸确定 wraplength，再拿真实 reqwidth/reqheight 布局
        win.update_idletasks()
        ww = min(560, max(240, lbl.winfo_reqwidth()))
        hh = max(56, lbl.winfo_reqheight())
        lbl.config(wraplength=max(180, ww - 36))
        win.update_idletasks()
        ww = min(580, max(240, win.winfo_reqwidth()))
        hh = max(56, win.winfo_reqheight())
        win.geometry(f"{ww}x{hh}+0+0")
        _win11_round_corners(win)
        _relayout_popups()
        if params["sound"]:
            _play_notice_sound()
        if float(params["duration"]) > 0:
            win.after(max(500, int(float(params["duration"]) * 1000)), close_me)
    _post(work)
    log.info("气泡弹窗: %s", str(text)[:50])


_ALARM_TIMERS = []
_ALARM_LOCK = threading.Lock()


def do_alarm(delay, text, **kw):
    """定时提醒：delay 秒后弹出美化提醒气泡并播放提示音。基于 Timer，支持随时取消。"""
    try:
        wait = max(1.0, min(86400.0, float(delay)))
    except Exception:
        wait = 60.0
    box = {"t": None}

    def _fire():
        with _ALARM_LOCK:
            if box["t"] in _ALARM_TIMERS:
                _ALARM_TIMERS.remove(box["t"])
        m = dict(kw or {})
        m.setdefault("template", "sunset_orange")
        m.setdefault("duration", 15)
        m.setdefault("font_size", 24)
        m["sound"] = bool(m.get("sound", True))
        do_popup(text or "该休息啦", duration=m.pop("duration", 15), **m)
        try:
            _post(_play_notice_sound)
        except Exception:
            pass

    t = threading.Timer(wait, _fire)
    t.daemon = True
    box["t"] = t
    with _ALARM_LOCK:
        _ALARM_TIMERS.append(t)
    t.start()
    log.info("提醒闹钟: %s秒后提醒", wait)


def cancel_all_alarms():
    """取消所有尚未到点的提醒闹钟，返回取消数量。"""
    with _ALARM_LOCK:
        items = list(_ALARM_TIMERS)
        _ALARM_TIMERS.clear()
    for t in items:
        try:
            t.cancel()
        except Exception:
            pass
    return len(items)

def _draw_alive():
    try:
        return _draw_win is not None and bool(_draw_win.winfo_exists())
    except Exception:
        return False


def _draw_reset():
    global _draw_win, _draw_canvas
    if _draw_win is not None:
        try:
            _draw_win.destroy()
        except Exception:
            pass
    _draw_win = None
    _draw_canvas = None


def _draw_hide():
    """隐藏画布（保留内容）；窗口已经被关掉就直接重置，下次能重建"""
    global _draw_win
    try:
        if _draw_alive():
            _draw_win.withdraw()
            _draw_win.update_idletasks()
        else:
            _draw_reset()
    except Exception:
        _draw_reset()


def _draw_init():
    global _draw_win, _draw_canvas
    import tkinter as tk
    if _draw_win is not None:
        try:
            _draw_win.destroy()
        except Exception:
            pass
    _draw_win = tk.Toplevel(_tk_root)
    _draw_win.overrideredirect(True)
    _draw_win.attributes("-topmost", True)
    sw = _draw_win.winfo_screenwidth(); sh = _draw_win.winfo_screenheight()
    _draw_win.geometry(f"{sw}x{sh}+0+0")
    _draw_win.config(bg="black")
    _draw_canvas = tk.Canvas(_draw_win, bg="black", highlightthickness=0)
    _draw_canvas.pack(fill="both", expand=True)
    # 关键：先映射窗口再设置透明色，Windows 下 transparentcolor 才生效
    _draw_win.update_idletasks()
    _draw_win.update()
    if sys.platform == "win32":
        _draw_win.attributes("-transparentcolor", "black")
    else:
        _draw_win.attributes("-alpha", 0.3)  # 非 Windows 用半透明兜底
    _draw_win.bind("<Escape>", lambda e: _draw_hide())
    _draw_win.withdraw()
    log.info("涂鸦画布已创建 %sx%s", sw, sh)


def _draw_stroke(x1, y1, x2, y2, color):
    """在画布上画一段；窗口被关掉过也能自动重建"""
    global _draw_win, _draw_canvas
    if not _draw_alive() or _draw_canvas is None:
        _draw_reset()
        _draw_init()
    _draw_win.deiconify()
    _draw_win.lift()
    _draw_win.update_idletasks()
    _draw_win.update()
    _draw_canvas.create_line(x1, y1, x2, y2, fill=color, width=6, capstyle="round", smooth=True)


def draw_segment(x1, y1, x2, y2, color="#ff3b30"):
    def work():
        try:
            _draw_stroke(x1, y1, x2, y2, color)
            log.info("涂鸦线段: (%s,%s)->(%s,%s) %s", x1, y1, x2, y2, color)
        except Exception as e:
            # 画布被系统/用户关掉后再画会抛 TclError：清掉重来一次
            log.error("涂鸦窗口异常（%s），重建画布", e)
            try:
                _draw_reset()
                _draw_stroke(x1, y1, x2, y2, color)
                log.info("涂鸦画布已重建")
            except Exception as e2:
                log.error("涂鸦重建失败: %s", e2)
    _post(work)


def draw_clear():
    def work():
        try:
            if _draw_canvas is not None and _draw_alive():
                _draw_canvas.delete("all")
                _draw_hide()
            else:
                _draw_reset()
        except Exception as e:
            log.error("清空涂鸦失败: %s", e)
            _draw_reset()
    _post(work)


def do_brightness(level):
    """调屏幕亮度 0-100"""
    try:
        import subprocess
        level = max(0, min(100, int(level)))
        subprocess.run([
            "powershell", "-Command",
            f"(Get-WmiObject -Namespace root/WMI -Class WmiMonitorBrightnessMethods).WmiSetBrightness(1,{level})"
        ], capture_output=True, timeout=5)
        log.info("亮度: %s", level)
    except Exception as e:
        log.error("亮度失败: %s", e)


def list_processes():
    """列出进程（psutil 不可用时用 tasklist 兜底）"""
    try:
        import psutil
        procs = []
        for p in psutil.process_iter(['pid', 'name', 'cpu_percent', 'memory_percent']):
            try:
                info = p.info
                if info.get('name'):
                    procs.append({
                        'pid': info['pid'],
                        'name': info['name'],
                        'cpu': round(info.get('cpu_percent') or 0, 1),
                        'mem': round(info.get('memory_percent') or 0, 1),
                    })
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
        procs.sort(key=lambda x: x['mem'], reverse=True)
        return procs[:30]
    except ImportError:
        return _list_processes_fallback()
    except Exception as e:
        log.error("进程列表失败: %s", e)
        return []


def _list_processes_fallback():
    """psutil 缺失时用 Windows tasklist 兜底"""
    try:
        out = subprocess.run(
            ["tasklist", "/FO", "CSV", "/NH"],
            capture_output=True, text=True, timeout=10
        ).stdout
        procs = []
        for line in out.splitlines():
            parts = line.strip().strip('"').split('","')
            if len(parts) >= 2:
                try:
                    procs.append({"pid": int(parts[1]), "name": parts[0],
                                  "cpu": 0.0, "mem": 0.0})
                except ValueError:
                    continue
        procs.sort(key=lambda x: x["pid"])
        return procs[:30]
    except Exception as e:
        log.error("进程列表兜底失败: %s", e)
        return []


def kill_process(pid):
    try:
        import psutil
        p = psutil.Process(int(pid))
        p.terminate()
        log.info("已结束进程 %s", pid)
    except Exception as e:
        log.error("结束进程失败: %s", e)


# ---------- 文件浏览 ----------

def list_dir(path):
    if not path:
        if sys.platform == "win32":
            return {"cwd": "C:\\", "entries": [{"name": "C:\\", "is_dir": True, "size": 0}]}
        path = "/"
    path = os.path.normpath(path)
    if not os.path.isdir(path):
        return {"cwd": path, "entries": [], "error": "目录不存在"}
    entries = []
    try:
        for name in sorted(os.listdir(path)):
            full = os.path.join(path, name)
            try:
                is_dir = os.path.isdir(full)
                size = 0 if is_dir else os.path.getsize(full)
                entries.append({"name": name, "is_dir": is_dir, "size": size})
            except PermissionError:
                continue
    except PermissionError:
        return {"cwd": path, "entries": [], "error": "无权限"}
    return {"cwd": path, "entries": entries}


def read_file_b64(path, max_bytes=8 * 1024 * 1024):
    """下载文件（走 WebSocket 的 file_data）：分块读、分块 base64 编码，
    内存占用只跟块大小有关，不随文件变大而涨。接口和返回值不变。"""
    try:
        size = os.path.getsize(path)
        if size > max_bytes:
            return {"error": f"文件过大 {size//1024//1024}MB，超过 {max_bytes//1024//1024}MB"}
        # 块大小必须是 3 的倍数，base64 分块编码后直接拼接才正确。
        chunk_size = 3 * 256 * 1024
        parts = []
        with open(path, "rb") as f:
            while True:
                chunk = f.read(chunk_size)
                if not chunk:
                    break
                parts.append(base64.b64encode(chunk).decode())
        return {"name": os.path.basename(path), "size": size,
                "data": "".join(parts)}
    except Exception as e:
        return {"error": str(e)}


# ---------- 动作执行 ----------

def _shutdown_exe():
    if sys.platform != "win32":
        return "shutdown"
    import os as _os
    root = _os.environ.get("SystemRoot", r"C:\Windows")
    cand = _os.path.join(root, "System32", "shutdown.exe")
    return cand if _os.path.exists(cand) else "shutdown"


def _run_shutdown_proc(args, timeout=20):
    """调用 shutdown.exe 并检查真实 returncode，兼容中文 Windows GBK 错误输出。返回 (returncode, 文本)。"""
    try:
        p = subprocess.run([_shutdown_exe()] + [str(a) for a in args],
                           capture_output=True, timeout=timeout)
        raw = (p.stderr or b"") + (p.stdout or b"")
        try:
            txt = raw.decode("gbk").strip()
        except Exception:
            txt = raw.decode("utf-8", "replace").strip()
        return int(p.returncode), txt
    except Exception as e:
        return -999, str(e)


def _enable_shutdown_privilege():
    """在当前进程令牌中启用 SeShutdownPrivilege（权限不足时的标准 Win32 提权步骤）。"""
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        from ctypes import wintypes

        class LUID(ctypes.Structure):
            _fields_ = [("LowPart", wintypes.DWORD), ("HighPart", ctypes.c_long)]

        class LUID_AND_ATTRIBUTES(ctypes.Structure):
            _fields_ = [("Luid", LUID), ("Attributes", wintypes.DWORD)]

        class TOKEN_PRIVILEGES(ctypes.Structure):
            _fields_ = [("PrivilegeCount", wintypes.DWORD), ("Privileges", LUID_AND_ATTRIBUTES * 1)]

        advapi32 = ctypes.windll.advapi32
        kernel32 = ctypes.windll.kernel32
        TOKEN_ADJUST_PRIVILEGES = 0x20
        TOKEN_QUERY = 0x08
        SE_PRIVILEGE_ENABLED = 0x02
        ok_any = False
        for priv in ("SeShutdownPrivilege", "SeRemoteShutdownPrivilege"):
            htok = wintypes.HANDLE()
            if not advapi32.OpenProcessToken(kernel32.GetCurrentProcess(),
                                             TOKEN_ADJUST_PRIVILEGES | TOKEN_QUERY, ctypes.byref(htok)):
                continue
            try:
                luid = LUID()
                if advapi32.LookupPrivilegeValueW(None, ctypes.c_wchar_p(priv), ctypes.byref(luid)):
                    tp = TOKEN_PRIVILEGES()
                    tp.PrivilegeCount = 1
                    tp.Privileges[0].Luid = luid
                    tp.Privileges[0].Attributes = SE_PRIVILEGE_ENABLED
                    if advapi32.AdjustTokenPrivileges(htok, False, ctypes.byref(tp), 0, None, None):
                        if kernel32.GetLastError() == 0:
                            ok_any = True
            finally:
                kernel32.CloseHandle(htok)
        return ok_any
    except Exception:
        return False


def _shutdown_error_hint(rc, raw_text):
    hints = {
        5: "权限不足被拒绝访问",
        1190: "系统已有正在进行的关机任务",
        1116: "系统无法中止当前关机过程",
        1314: "当前账户没有关机特权（SeShutdownPrivilege）",
        -999: "系统找不到 shutdown 命令或执行超时",
    }
    base = hints.get(rc, "")
    detail = (raw_text or "").replace("\r", " ").replace("\n", " ").strip()
    msg = "错误码 %s" % rc
    if base:
        msg += "（" + base + "）"
    if detail:
        msg += "：" + detail[:80]
    return msg


def run_action(action, delay_sec=15):
    """执行电源动作并返回 (ok, message)：lock / display_off / sleep / logout / shutdown / reboot / cancel_shutdown。

    - 真实检查返回码，权限不足自动启用关机特权重试；关机/重启前自动清理旧的关机计划避免冲突；
    - --demo 演示模式只模拟不真操作，保护测试与演示电脑安全。
    """
    action = str(action or "").strip()
    try:
        dsec = max(0, min(3600, int(float(delay_sec))))
    except Exception:
        dsec = 15

    if action == "display_off":
        if CFG.get("demo"):
            return True, "演示模式：已模拟息屏"
        ok = do_display_off()
        return (True, "已关闭显示器背光（动鼠标或按键盘恢复）") if ok else (False, "息屏失败：当前系统不支持或接口调用失败")

    labels = {"lock": "锁屏", "sleep": "睡眠", "logout": "注销", "shutdown": "关机",
              "reboot": "重启", "cancel_shutdown": "取消关机"}
    if action not in labels:
        return False, "不支持的电源动作：" + action

    if CFG.get("demo"):
        return True, "演示模式：已模拟「%s」（未实际操作电脑）" % labels[action]

    try:
        if action == "lock":
            if sys.platform == "win32":
                ok = ctypes.windll.user32.LockWorkStation()
                if not ok:
                    return False, "锁屏失败：系统拒绝 LockWorkStation 调用（可能当前已在锁屏界面）"
                return True, "电脑已锁屏"
            cmd = (["/System/Library/CoreServices/Menu Extras/User.menu/Contents/Resources/CGSession", "-suspend"]
                   if sys.platform == "darwin" else ["loginctl", "lock-session"])
            p = subprocess.run(cmd, capture_output=True, timeout=15)
            return (True, "电脑已锁屏") if p.returncode == 0 else (False, "锁屏失败（返回码 %s）" % p.returncode)

        if action == "sleep":
            if sys.platform == "win32":
                r = ctypes.windll.powrprof.SetSuspendState(False, True, False)
                return (False, "睡眠指令未生效，可能系统未开启睡眠功能") if r else (True, "电脑已进入睡眠")
            return False, "睡眠目前仅支持 Windows"

        if action == "logout":
            if sys.platform != "win32":
                return False, "注销目前仅支持 Windows"
            rc, txt = _run_shutdown_proc(["/l"])
            return (True, "正在注销当前 Windows 账户…") if rc == 0 else (False, "注销失败：" + _shutdown_error_hint(rc, txt))

        if action in ("shutdown", "reboot"):
            flag = "/s" if action == "shutdown" else "/r"
            verb = "关机" if action == "shutdown" else "重启"
            if sys.platform == "win32":
                # 先取消旧的待执行关机，避免 error 1190「另一个关机正在运行」导致点了没反应
                _run_shutdown_proc(["/a"])
                cmd_args = [flag, "/t", str(dsec), "/c", "Phone PC Monitor 远程" + verb]
                rc, txt = _run_shutdown_proc(cmd_args)
                if rc != 0:
                    _enable_shutdown_privilege()
                    rc, txt = _run_shutdown_proc(cmd_args)
                if rc != 0:
                    return False, verb + "指令被拒绝：" + _shutdown_error_hint(rc, txt)
                if dsec <= 0:
                    return True, "电脑正在立即" + verb + "…"
                return True, "电脑将在 %d 秒后%s（点「取消关机」可撤回）" % (dsec, verb)
            else:
                cmd = ["shutdown", "-h" if action == "shutdown" else "-r", "+" + str(max(1, dsec // 60))]
                p = subprocess.run(cmd, capture_output=True, timeout=15)
                if p.returncode != 0:
                    return False, verb + "失败：" + p.stderr.decode("utf-8", "ignore")[:100]
                return True, "电脑将执行" + verb

        if action == "cancel_shutdown":
            if sys.platform == "win32":
                rc, txt = _run_shutdown_proc(["/a"])
                if rc == 0:
                    return True, "已取消排定的关机/重启"
                # 没有正在进行的关机时 shutdown /a 返回 1116/1117/2 等，不算故障
                if rc in (1116, 1117, 2, 87) or "没有" in txt or "无法中止" in txt:
                    return True, "当前没有正在等待的关机任务"
                return False, "取消失败：" + _shutdown_error_hint(rc, txt)
            p = subprocess.run(["shutdown", "-c"], capture_output=True, timeout=15)
            return (True, "已取消排定的关机") if p.returncode == 0 else (False, "当前没有正在等待的关机任务")
    except Exception as e:
        log.error("动作 %s 失败: %s", action, e)
        return False, labels[action] + "异常：" + str(e)
    return False, "未处理的动作：" + action

def open_path(target):
    target = (target or "").strip()
    if not target:
        return False, "请先输入网址、程序或文件路径"
    if "://" not in target and not os.path.exists(target) and not target.startswith(("\\", "/", ".")):
        target = "https://" + target
    try:
        if sys.platform == "win32":
            os.startfile(target)
        elif sys.platform == "darwin":
            p = subprocess.run(["open", target], capture_output=True, timeout=10)
            if p.returncode != 0:
                return False, "打开失败：" + p.stderr.decode("utf-8", "ignore")[:80]
        else:
            p = subprocess.run(["xdg-open", target], capture_output=True, timeout=10)
            if p.returncode != 0:
                return False, "打开失败：路径不存在或系统无法打开"
        return True, "已打开电脑：" + target[:60]
    except Exception as e:
        log.error("打开 %s 失败: %s", target, e)
        return False, "打开失败：" + str(e)


def run_command_text(command, timeout=15):
    """执行一条电脑命令并返回 (ok, output)。仅在 allow_commands=true 时由 dispatch 调用。"""
    command = str(command or "").strip()
    if not command:
        return False, "空命令"
    try:
        if sys.platform == "win32":
            proc = subprocess.run(["powershell", "-NoProfile", "-Command", command],
                                  capture_output=True, timeout=timeout)
        else:
            proc = subprocess.run(["/bin/sh", "-c", command],
                                  capture_output=True, timeout=timeout)
        out = (proc.stdout + proc.stderr).decode("utf-8", "replace")
        if len(out) > 20000:
            out = out[:20000] + "\n…（输出过长已截断）"
        return proc.returncode == 0, out
    except subprocess.TimeoutExpired:
        return False, "执行超时（%s 秒）" % timeout
    except Exception as e:
        return False, str(e)


def read_clipboard():
    """读取电脑剪贴板文本（供手机端「读取电脑剪贴板」）"""
    try:
        if sys.platform == "win32":
            r = subprocess.run(
                ["powershell", "-NoProfile", "-Command",
                 "[Console]::OutputEncoding=[Text.Encoding]::UTF8; Get-Clipboard -Raw"],
                capture_output=True, timeout=6)
            if r.returncode == 0:
                return r.stdout.decode("utf-8", "replace")
        box = {}
        ev = threading.Event()

        def work():
            try:
                box["text"] = _tk_root.clipboard_get()
            except Exception as e:
                box["err"] = str(e)
            finally:
                ev.set()

        _post(work)
        if ev.wait(2.0):
            return box.get("text", "")
    except Exception as e:
        log.warning("读取剪贴板失败: %s", e)
    return ""


def set_clipboard(text):
    def work():
        try:
            _tk_root.clipboard_clear()
            _tk_root.clipboard_append(text)
            _tk_root.update()
        except Exception as e:
            log.error("剪贴板失败: %s", e)
    _post(work)


# ---------- 输入锁：屏蔽物理鼠标/键盘，远程控制（注入事件）仍然有效 ----------

_input_lock = {"on": False, "thread": None, "thread_id": 0, "timer": None, "state": None}


def _input_lock_on():
    if sys.platform != "win32":
        log.warning("输入锁仅支持 Windows")
        return False
    if _input_lock["on"]:
        return True
    try:
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        WH_KEYBOARD_LL, WH_MOUSE_LL = 13, 14
        LLKHF_INJECTED, LLMHF_INJECTED = 0x10, 0x01
        LRESULT = ctypes.c_ssize_t
        HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)

        class KBDLLHOOKSTRUCT(ctypes.Structure):
            _fields_ = [("vkCode", wintypes.DWORD), ("scanCode", wintypes.DWORD),
                        ("flags", wintypes.DWORD), ("time", wintypes.DWORD),
                        ("dwExtraInfo", ctypes.c_void_p)]

        class POINT(ctypes.Structure):
            _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]

        class MSLLHOOKSTRUCT(ctypes.Structure):
            _fields_ = [("pt", POINT), ("mouseData", wintypes.DWORD),
                        ("flags", wintypes.DWORD), ("time", wintypes.DWORD),
                        ("dwExtraInfo", ctypes.c_void_p)]

        def kb_proc(nCode, wParam, lParam):
            if nCode == 0:
                try:
                    kb = ctypes.cast(lParam, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
                    if not (kb.flags & LLKHF_INJECTED):
                        return 1          # 物理键盘：吞掉
                except Exception:
                    pass
            return user32.CallNextHookEx(None, nCode, wParam, lParam)

        def ms_proc(nCode, wParam, lParam):
            if nCode == 0:
                try:
                    ms = ctypes.cast(lParam, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
                    if not (ms.flags & LLMHF_INJECTED):
                        return 1          # 物理鼠标：吞掉
                except Exception:
                    pass
            return user32.CallNextHookEx(None, nCode, wParam, lParam)

        kb_cb = HOOKPROC(kb_proc)
        ms_cb = HOOKPROC(ms_proc)
        hk = user32.SetWindowsHookExW(WH_KEYBOARD_LL, kb_cb, None, 0)
        hm = user32.SetWindowsHookExW(WH_MOUSE_LL, ms_cb, None, 0)
        if not hk or not hm:
            log.error("安装输入钩子失败（错误码 %s）", kernel32.GetLastError())
            if hk:
                user32.UnhookWindowsHookEx(hk)
            if hm:
                user32.UnhookWindowsHookEx(hm)
            return False
        st = {"hooks": (hk, hm), "cbs": (kb_cb, ms_cb)}
        _input_lock["state"] = st

        def loop():
            _input_lock["thread_id"] = kernel32.GetCurrentThreadId()
            msg = wintypes.MSG()
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
            user32.UnhookWindowsHookEx(hk)
            user32.UnhookWindowsHookEx(hm)
            log.info("输入钩子已卸载")

        t = threading.Thread(target=loop, daemon=True, name="pcm-input-lock")
        t.start()
        timer = threading.Timer(600, lambda: _input_lock_off(auto=True))
        timer.daemon = True
        timer.start()
        _input_lock.update(on=True, thread=t, timer=timer)
        log.info("已屏蔽外部鼠标/键盘（手机远程控制不受影响；10 分钟自动解除）")
        return True
    except Exception as e:
        log.error("启用输入锁失败: %s", e)
        return False


def _input_lock_off(auto=False):
    tid = _input_lock.get("thread_id")
    if sys.platform == "win32" and tid:
        try:
            import ctypes
            ctypes.windll.user32.PostThreadMessageW(tid, 0x0012, 0, 0)   # WM_QUIT
        except Exception:
            pass
    timer = _input_lock.get("timer")
    if timer is not None:
        try:
            timer.cancel()
        except Exception:
            pass
    was = _input_lock["on"]
    _input_lock.update(on=False, thread=None, thread_id=0, timer=None)
    if was:
        log.info("已解除输入屏蔽%s", "（超时自动）" if auto else "")
    return True


def _input_lock_state():
    return {"type": "input_lock_state", "on": bool(_input_lock["on"]), "auto_unlock_sec": 600}


# ---------- 摄像头诊断 ----------

def _camera_privacy():
    """读 Windows 相机隐私开关（桌面应用）"""
    if sys.platform != "win32":
        return None
    out = {}
    try:
        import winreg
        targets = [
            ("HKCU", winreg.HKEY_CURRENT_USER,
             r"Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\webcam"),
            ("HKLM", winreg.HKEY_LOCAL_MACHINE,
             r"SOFTWARE\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\webcam"),
            ("HKCU-NonPackaged", winreg.HKEY_CURRENT_USER,
             r"Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\webcam\NonPackaged"),
            ("HKLM-NonPackaged", winreg.HKEY_LOCAL_MACHINE,
             r"SOFTWARE\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\webcam\NonPackaged"),
        ]
        for name, hive, path in targets:
            try:
                with winreg.OpenKey(hive, path) as k:
                    try:
                        v, _ = winreg.QueryValueEx(k, "Value")
                        out[name] = v
                    except Exception:
                        pass
            except Exception:
                pass
    except Exception as e:
        out["error"] = str(e)
    return out


def camera_probe(exclude_active_index=None):
    """扫描 0~5 号摄像头并返回完整检测报告（列出所有可用编号，方便区分实体与虚拟设备）。
    exclude_active_index：当前正在被推流使用的摄像头编号，直接标记可用而不再重复打开抢占。
    """
    report = {"platform": sys.platform, "cv2": None, "count": 0, "results": [],
              "ok_indices": [], "hint": "", "privacy": _camera_privacy()}
    try:
        import cv2
        report["cv2"] = cv2.__version__
    except Exception as e:
        report["error"] = "OpenCV 不可用: %s" % e
        report["hint"] = "更新到最新 exe（内置摄像头组件），或手动 pip install opencv-python-headless"
        return report
    backends = [("DSHOW", cv2.CAP_DSHOW), ("MSMF", cv2.CAP_MSMF), ("默认", cv2.CAP_ANY)]
    try:
        for idx in range(0, 6):
            if exclude_active_index is not None and idx == int(exclude_active_index):
                report["results"].append({"index": idx, "backend": "当前使用",
                                          "opened": True, "read": True, "active": True})
                report["count"] += 1
                report["ok_indices"].append(idx)
                continue
            found_for_idx = False
            for label, be in backends:
                if found_for_idx:
                    break
                cap = None
                try:
                    cap = cv2.VideoCapture(idx, be)
                    opened = bool(cap and cap.isOpened())
                    ok = False
                    if opened:
                        for _ in range(6):
                            ok, _frame = cap.read()
                            if ok:
                                break
                            time.sleep(0.1)
                    if cap is not None:
                        cap.release()
                    report["results"].append({"index": idx, "backend": label,
                                              "opened": opened, "read": bool(ok)})
                    if ok:
                        found_for_idx = True
                        report["count"] += 1
                        report["ok_indices"].append(idx)
                except Exception as e:
                    try:
                        if cap is not None:
                            cap.release()
                    except Exception:
                        pass
                    report["results"].append({"index": idx, "backend": label, "error": str(e)[:120]})
    except Exception as e:
        report["error"] = str(e)
    if report["ok_indices"]:
        idxs = report["ok_indices"]
        cur_cfg = int(CFG.get("camera_index", 0) or 0)
        if cur_cfg in idxs and len(idxs) > 1:
            report["hint"] = ("检测到可用摄像头编号：%s。当前使用编号 %d；若画面是「请切换至实体摄像头」等提示图，"
                              "说明 %d 是虚拟设备，请在画面页把编号切换为 %s 试试。"
                              % (idxs, cur_cfg, cur_cfg, [x for x in idxs if x != cur_cfg]))
        else:
            report["hint"] = ("检测到可用摄像头编号：%s。可在画面页「摄像头编号」下拉框中直接选择，选择后会自动保存。" % idxs)
    else:
        report["hint"] = ("没有检测到能出画面的摄像头。检查：1) Windows 设置 → 隐私和安全性 → 相机 → "
                          "允许桌面应用访问相机；2) 关掉微信/QQ/相机等占用摄像头的程序；"
                          "3) 设备管理器里摄像头是否正常；4) 台式机外接摄像头换个 USB 口后点「重连」")
    return report


def _mci(cmd):
    """执行一条 Windows MCI 命令，返回 (错误码, 输出/错误信息)"""
    try:
        import ctypes
        buf = ctypes.create_unicode_buffer(512)
        r = ctypes.windll.winmm.mciSendStringW(cmd, buf, 511, 0)
        if r != 0:
            err = ctypes.create_unicode_buffer(256)
            try:
                ctypes.windll.winmm.mciGetErrorStringW(r, err, 255)
                return r, err.value
            except Exception:
                return r, buf.value
        return 0, buf.value
    except Exception as e:
        return -1, str(e)


def _audio_open(path):
    _mci("close " + _audio_alias)
    ext = os.path.splitext(path)[1].lower()
    tries = ([" type waveaudio", " type mpegvideo", ""] if ext == ".wav"
             else [" type mpegvideo", "", " type waveaudio"])
    err = ""
    for extra in tries:
        r, err = _mci('open "%s"%s alias %s' % (path, extra, _audio_alias))
        if r == 0:
            return True
    log.error("音频打开失败: %s", err)
    return False


def audio_play(name, loop=False, volume=None):
    if sys.platform != "win32":
        log.warning("音频播放目前只支持 Windows：%s", name)
        return False
    safe = os.path.basename(str(name or ""))
    path = os.path.join(AUDIO_DIR, safe)
    if not safe or not os.path.isfile(path):
        log.warning("音频文件不存在: %s", path)
        return False
    try:
        audio_stop()
        if not _audio_open(path):
            return False
        if volume is not None:
            audio_set_volume(volume)
        r, err = _mci("play " + _audio_alias)
        if r != 0:
            log.error("播放音频失败: %s", err)
            _mci("close " + _audio_alias)
            return False
        _audio_state.update(playing=True, paused=False, name=safe, loop=bool(loop))
        log.info("播放音频: %s（循环=%s，音量=%s%%）", safe, bool(loop), _audio_state["volume"])
        return True
    except Exception as e:
        log.error("播放音频异常: %s", e)
        return False


def audio_pause():
    if sys.platform != "win32" or not _audio_state["playing"] or _audio_state["paused"]:
        return
    r, err = _mci("pause " + _audio_alias)
    if r != 0:
        log.error("暂停音频失败（MCI %s: %s）", r, err)
    _audio_state["paused"] = True
    log.info("音频已暂停")


def audio_resume():
    if sys.platform != "win32" or not _audio_state["playing"] or not _audio_state["paused"]:
        return
    r, err = _mci("resume " + _audio_alias)
    if r != 0:
        log.error("继续音频失败（MCI %s: %s）", r, err)
    _audio_state["paused"] = False
    log.info("音频已继续")


def audio_stop():
    if sys.platform != "win32":
        return False
    r1, e1 = _mci("stop " + _audio_alias)
    r2, e2 = _mci("close " + _audio_alias)
    if r1 != 0 and r2 != 0:
        log.warning("停止音频返回错误（stop %s:%s / close %s:%s），再试 close all",
                    r1, e1, r2, e2)
        _mci("close all")
    if _audio_state["playing"] or _audio_state["name"]:
        log.info("音频已停止")
    _audio_state.update(playing=False, paused=False, name="")
    return True


def _kill_orphan_tts():
    """结束以前残留的 TTS 朗读进程（app 重启后旧 PowerShell 可能还在念）"""
    if sys.platform != "win32":
        return
    try:
        subprocess.run([
            "powershell", "-NoProfile", "-Command",
            "Get-CimInstance Win32_Process -Filter \"Name='powershell.exe'\" | "
            "Where-Object { $_.CommandLine -like '*SpeechSynthesizer*' } | "
            "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
        ], capture_output=True, timeout=15)
    except Exception as e:
        log.warning("清理残留 TTS 失败: %s", e)


def audio_force_stop():
    """强制停止所有由本程序发出的声音：MCI 播放 + TTS 朗读（关不掉时的兜底）"""
    stopped = False
    for cmd in ("stop " + _audio_alias, "close " + _audio_alias, "close all"):
        try:
            r, _err = _mci(cmd)
            if r == 0:
                stopped = True
        except Exception:
            pass
    if _audio_state.get("playing") or _audio_state.get("name"):
        stopped = True
    _audio_state.update(playing=False, paused=False, name="")
    for proc in list(_tts_procs):
        try:
            if proc.poll() is None:
                proc.terminate()
                stopped = True
        except Exception:
            pass
    _tts_procs.clear()
    _kill_orphan_tts()
    if stopped:
        log.info("已强制停止所有声音（MCI + TTS + 残留进程）")
    return stopped


def audio_set_volume(level):
    try:
        level = max(0, min(100, int(level)))
    except Exception:
        return
    _audio_state["volume"] = level
    if sys.platform != "win32":
        return
    r, _ = _mci("setaudio %s volume to %d" % (_audio_alias, level * 10))
    if r != 0:
        # 某些格式不支持 MCI 音量，退回系统波形音量（注意：会影响电脑全局音量）
        try:
            import ctypes
            v = int(level / 100 * 0xFFFF)
            ctypes.windll.winmm.waveOutSetVolume(0, v | (v << 16))
        except Exception:
            pass
    log.info("音频音量: %s%%", level)


async def _send_audio_state(link):
    msg = dict(_audio_state)
    msg["type"] = "audio_state"
    await link_send(link, msg)


# ======================================================================
# 本机引擎：推流 / 状态 / 存证 / 启动
# ======================================================================


def get_screen_size():
    """优先用 mss 的真实像素尺寸（否则高分屏缩放时手机点击坐标会偏）"""
    try:
        import mss
        sct = mss.MSS() if hasattr(mss, "MSS") else mss.mss()
        try:
            mon = sct.monitors[1]
            return int(mon["width"]), int(mon["height"])
        finally:
            try:
                sct.close()
            except Exception:
                pass
    except Exception:
        pass
    try:
        import ctypes
        user32 = ctypes.windll.user32
        return int(user32.GetSystemMetrics(0)), int(user32.GetSystemMetrics(1))
    except Exception:
        return 1920, 1080


def enable_dpi_awareness():
    """让 tkinter / mss / 鼠标坐标使用同一套真实像素"""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


# ---------- 合成画面（--demo，无屏幕环境自测用） ----------

def make_demo_grabber():
    from PIL import Image, ImageDraw
    state = {"n": 0, "bg": None, "bg_key": None, "font": None, "small": None}

    def _font(sz):
        try:
            from PIL import ImageFont
            return ImageFont.load_default(size=sz)
        except Exception:
            from PIL import ImageFont
            return ImageFont.load_default()

    def _build_bg(cw, ch, rich):
        bg = Image.new("RGB", (cw, ch), (13, 17, 26))
        d = ImageDraw.Draw(bg)
        f1 = _font(max(18, int(ch * 0.028)))
        f2 = _font(max(14, int(ch * 0.021)))
        fsmall = _font(max(12, int(ch * 0.017)))
        # 模拟左侧代码/终端窗口：大量彩色小号文字，最能体现 4:4:4 与 4:2:0 的文字清晰度差异
        d.rounded_rectangle([int(cw*0.03), int(ch*0.06), int(cw*0.66), int(ch*0.94)],
                            radius=14, fill=(20, 26, 38), outline=(60, 82, 120), width=2)
        d.rectangle([int(cw*0.03), int(ch*0.06), int(cw*0.66), int(ch*0.10)], fill=(30, 40, 58))
        d.text((int(cw*0.05), int(ch*0.068)), "editor.py  -  phone-pc-monitor  (UTF-8, Python 3)",
               fill=(210, 220, 240), font=fsmall)
        samples = [
            ("async def stream(link, state):", (130, 220, 160)),
            ("    # chroma 4:4:4 keeps colored text edges razor sharp", (120, 255, 130)),
            ("    target_fps = auto_fps_target(choice['fps'], fit_hz, host_hz)", (240, 195, 110)),
            ("    max_kbps = auto_kbps(target_w, target_h, target_fps)", (110, 195, 255)),
            ("    subsampling = 0 if yuv444 else 2  # 4:4:4 vs 4:2:0", (255, 120, 150)),
            ("    quality_state = resolve_target(w, h, fit_w, fit_h)", (215, 160, 255)),
        ]
        y = int(ch * 0.135)
        for i in range(22):
            txt, col = samples[i % len(samples)]
            d.text((int(cw*0.05), y), txt if rich else txt[:48], fill=col, font=f2 if rich else fsmall)
            y += int(ch * 0.034)
        # 右侧指标面板卡片
        rx0 = int(cw * 0.69)
        d.rounded_rectangle([rx0, int(ch*0.06), int(cw*0.97), int(ch*0.62)],
                            radius=14, fill=(22, 31, 46), outline=(70, 110, 170), width=2)
        d.text((rx0 + 24, int(ch*0.10)), "PHONE-PC  ·  DEMO DESKTOP", fill=(109, 165, 255), font=f2)
        d.text((rx0 + 24, int(ch*0.18)), "4K / 144Hz Ready", fill=(230, 238, 250), font=f1)
        for k, (label, col) in enumerate([("CPU  18%", (110, 220, 170)), ("GPU  42%", (255, 195, 90)),
                                          ("NET  18M", (110, 185, 255))]):
            yy = int(ch * (0.30 + k * 0.09))
            d.text((rx0 + 24, yy), label, fill=col, font=f2)
            d.rounded_rectangle([rx0 + 180, yy + 4, int(cw*0.94), yy + 20], radius=5, fill=(35, 45, 62))
            frac = (0.25, 0.48, 0.62)[k]
            d.rounded_rectangle([rx0 + 180, yy + 4, int(rx0 + 180 + (int(cw*0.94) - (rx0 + 180)) * frac), yy + 20],
                                radius=5, fill=col)
        return bg, f1, fsmall

    def grab(return_image=False):
        try:
            v2 = bool(_QENG.get("v2"))
            nw, nh = _qeng_native_dims()
            # 旧三档兼容模式保持 1280×720 基准画布（不破坏既有测试与旧客户端默认观感）
            tw = int(STREAM.get("target_w", 0) or 0) if v2 else 0
            th = int(STREAM.get("target_h", 0) or 0) if v2 else 0
            if v2 and tw > 0 and th > 0:
                # 直接按目标输出分辨率构建/缓存静态底图：免去每帧整图缩放（2560×1440 缩放一次 >30ms），且文字边缘更锐利
                cw, ch = tw, th
            else:
                cw, ch = (nw, nh) if v2 else (1280, 720)
            if state["bg"] is None or state["bg_key"] != (cw, ch, v2):
                state["bg"], state["font"], state["small"] = _build_bg(cw, ch, v2)
                state["bg_key"] = (cw, ch, v2)
            state["n"] += 1
            img = state["bg"].copy()
            d = ImageDraw.Draw(img)
            # 动态区域：状态时间、帧号、实时输出规格、进度脉冲条
            d.text((int(cw * 0.715), int(ch * 0.68)), time.strftime("%H:%M:%S"), fill=(235, 240, 250), font=state["font"])
            d.text((int(cw * 0.715), int(ch * 0.75)), "frame #%d" % state["n"], fill=(150, 175, 210), font=state["font"])
            tw = int(STREAM.get("target_w", 0) or 0) if v2 else 0
            th = int(STREAM.get("target_h", 0) or 0) if v2 else 0
            if v2 and tw > 0 and th > 0:
                ov = "%dx%d  q=%d" % (tw, th, int(STREAM.get("quality", 70)))
            else:
                ov = "max_dim=%d  q=%d" % (int(STREAM.get("max_dim", 1600)), int(STREAM.get("quality", 70)))
            d.text((int(cw * 0.715), int(ch * 0.84)), ov, fill=(120, 255, 175), font=state["small"])
            bar_w = int((state["n"] % 60) / 60.0 * (cw * 0.24))
            d.rectangle([int(cw * 0.715), int(ch * 0.91), int(cw * 0.715) + bar_w, int(ch * 0.93)], fill=(109, 165, 255))

            resample = getattr(Image, "Resampling", Image).BILINEAR
            if v2 and tw > 0 and th > 0:
                if (img.width, img.height) != (tw, th):
                    img = img.resize((tw, th), resample)
            else:
                limit = stream_max_dim()
                if limit and max(img.size) > limit:
                    ratio = limit / float(max(img.size))
                    img = img.resize((max(1, int(img.width * ratio)),
                                      max(1, int(img.height * ratio))), resample)
            if return_image:
                return img
            buf = io.BytesIO()
            sub = int(STREAM.get("subsampling", 2))
            if sub not in (0, 1, 2):
                sub = 2
            img.save(buf, "JPEG", quality=stream_quality(), subsampling=sub, optimize=False)
            return buf.getvalue()
        except Exception as e:
            log.error("合成画面失败: %s", e)
            return None

    return grab


def make_null_grabber():
    warned = {"done": False}

    def grab(return_image=False):
        if not warned["done"]:
            warned["done"] = True
            log.error("截屏不可用（缺 mss 或无图形界面）。远程控制仍可用；"
                      "要画面请先 pip install mss 后重启，或加 --demo 试试")
        return None

    return grab


async def listen(link, state, screen_grab, cam):
    """接收手机端下发的指令；任何一条指令出错都不影响后续指令"""
    async for kind, payload in link.agent_recv():
        if kind != "text":
            continue
        try:
            data = json.loads(payload)
        except Exception:
            continue
        try:
            await dispatch(link, state, screen_grab, cam, data)
        except Exception as e:
            log.error("处理手机指令失败（%s）: %s", data.get("type"), e)


async def dispatch(link, state, screen_grab, cam, data):
    t = data.get("type")
    if t == "set_source":
        src = str(data.get("source", "screen"))
        if src not in ("screen", "camera"):
            return
        _H264["keyframe_req"] = True
        if src == "screen":
            _H264["last_sent_init_raw"] = None
        if cam is None:
            if src == "screen":
                state["source"] = "screen"
            return
        if "camera_index" in data:
            try:
                ci = max(-1, min(9, int(data.get("camera_index"))))
                CFG["camera_index"] = ci
                _persist_camera_index(ci)
            except Exception as e:
                log.warning("保存摄像头编号失败: %s", e)
        if src == "camera":
            already_cam = (state.get("source") == "camera")
            target_ci = int(CFG.get("camera_index", 0) or 0)
            # 已经处于摄像头模式再点一次「摄像头」或点了「重连」= 手动强制重开；
            # 编号变了也必须先释放旧设备再开新设备。
            need_reopen = bool(data.get("reopen")) or already_cam
            if cam.index_in_use is not None and target_ci >= 0 and cam.index_in_use != target_ci:
                need_reopen = True
            state["source"] = "camera"
            opening = cam.status_info("camera")
            opening["state"] = "opening"
            opening["message"] = "正在打开摄像头…"
            await link_send(link, opening)
            if need_reopen:
                await run_capture(cam.release)
            ok = await run_capture(cam._ensure, True)
            if ok:
                state["source"] = "camera"
                await link_send(link, cam.status_info("camera"))
            else:
                # 关键：切摄像头失败立即回滚到屏幕源并继续推屏幕，绝不留黑/定格画面！
                state["source"] = "screen"
                await link_send(link, {"type": "toast",
                                       "text": cam.fail_reason or "摄像头不可用，已保持屏幕画面"})
                await link_send(link, cam.status_info("screen"))
        else:
            state["source"] = "screen"
            await run_capture(cam.release)   # 投递到采集线程释放，绝不在事件循环线程与 read 并发操作 cap
            await link_send(link, cam.status_info("screen"))
    elif t == "camera_query":
        if cam is not None:
            await link_send(link, cam.status_info(state.get("source", "screen")))
    elif t == "stream_mode":
        # 旧三档画质切换（流畅/均衡/省流）：保持原语义并退出四维精确尺寸，兼容旧客户端
        if apply_stream_mode(state, str(data.get("mode", ""))):
            _QENG["v2"] = False
            STREAM["target_w"] = 0
            STREAM["target_h"] = 0
            STREAM["subsampling"] = 2
            STREAM["yuv444"] = False
            _QENG["quality_gen"] += 1
            await link_send(link, {"type": "toast",
                                   "text": "画质已切换为 %s" % data.get("mode")})
            await link_send(link, build_quality_state(state))
    elif t == "video_codec_set":
        want = str(data.get("codec") or "h264").lower()
        if want not in ("h264", "jpeg"):
            want = "h264"
        CFG["video_codec"] = want
        try:
            _persist_cfg_key("video_codec", want)
        except Exception as e:
            log.warning("保存 video_codec 失败: %s", e)
        _h264_reset_encoder()
        _H264["last_state_notified"] = None
        _H264["last_sent_init_raw"] = None
        _H264["dyn_max_kbps"] = None
        if want == "jpeg":
            # 切回 JPEG 兼容模式时将编码长边收敛到 <=1920（避免 2K/4K 原图压缩慢、手机解码慢导致切回白屏等待）
            cur_md = int(STREAM.get("max_dim") or 0)
            if cur_md <= 0 or cur_md > 1920:
                STREAM["max_dim"] = 1600
                state["max_dim"] = 1600
            tw_j, th_j = int(STREAM.get("target_w") or 0), int(STREAM.get("target_h") or 0)
            if tw_j > 1920 and th_j > 0:
                ratio = 1920.0 / tw_j
                nw_j, nh_j = 1920, int(th_j * ratio)
                STREAM["target_w"], STREAM["target_h"] = nw_j - (nw_j % 2), nh_j - (nh_j % 2)
                STREAM["max_dim"] = max(nw_j, nh_j)
                state["target_w"], state["target_h"] = STREAM["target_w"], STREAM["target_h"]
        if want == "h264":
            _H264["available"] = None  # 用户主动切回时重新探测编码器可用性
            ok, reason = _h264_probe()
            _H264["keyframe_req"] = True
            if not ok:
                if link is not None: await link_send(link, {"type": "toast", "text": reason or "H.264 不可用，保持 JPEG 兼容模式"})
        else:
            if link is not None: await link_send(link, video_codec_state_payload(state))
        if link is not None: await link_send(link, build_quality_state(state))
    elif t == "snapshot_jpeg":
        src_now = state.get("source", "screen") if isinstance(state, dict) else "screen"
        jpg = None
        try:
            if src_now == "camera" and cam is not None:
                jpg = await run_capture(cam.grab)
            elif screen_grab is not None:
                jpg = await run_capture(screen_grab)
        except Exception as _se:
            log.warning("snapshot_jpeg 抓图失败: %s", _se)
        rid = str(data.get("req_id") or "")[:64]
        if jpg and link is not None:
            await link.agent_send_frame({"type": "snapshot_jpeg_result", "req_id": rid},
                                       jpg, important=True)
    elif t == "video_control":
        act = str(data.get("action") or "")
        if act == "keyframe":
            _H264["keyframe_req"] = True
        elif act == "subscribe":
            _H264["keyframe_req"] = True
            if _h264_cfg_mode() == "h264" and _H264.get("video_init_obj") is not None and link is not None:
                await link_send(link, _H264["video_init_obj"])
    elif t == "quality_set":
        apply_quality_set(state, data)
        await link_send(link, build_quality_state(state))
    elif t == "quality_query":
        handle_quality_query(state, data)
        await link_send(link, build_quality_state(state))
    elif t == "stream_feedback":
        # 手机端回传的往返延迟/收帧fps/码率：四维引擎走自动阶梯；旧模式走原闭环
        if _QENG.get("v2"):
            _ch = _qeng_on_feedback(state, data)
            await _maybe_push_stream_stats(link, state)
            if _ch:
                await link_send(link, build_quality_state(state))
        else:
            if _to_bool(CFG.get("adaptive_stream"), True):
                _apply_adaptive_v2(state, data)
            else:
                apply_stream_feedback(state, data.get("rtt"))
            await _maybe_push_stream_stats(link, state)
    elif t == "stream_stats_query":
        await link_send(link, _build_stream_stats_payload(state))
    elif t == "get_monitors":
        mons = await run_blocking(list_monitors)
        await link_send(link, {"type": "monitors", "list": mons,
                               "current": int(CFG.get("monitor_index", 1) or 0)})
    elif t == "set_monitor":
        try:
            idx = int(data.get("index", 1))
        except Exception:
            idx = -1
        mons = await run_blocking(list_monitors)
        if any(m.get("index") == idx for m in mons):
            CFG["monitor_index"] = idx
            state["restart_at"] = time.time() + 0.001
            await link_send(link, {"type": "monitors", "list": mons, "current": idx})
            await link_send(link, {"type": "toast", "text": "已切换显示器 %d" % idx})
        else:
            await link_send(link, {"type": "toast", "text": "显示器 %s 不存在" % idx})
    elif t == "get_clipboard":
        text = await run_blocking(read_clipboard)
        await link_send(link, {"type": "clipboard", "text": text})
    elif t == "run_command":
        if not CFG.get("allow_commands"):
            msg = "命令执行未启用：在电脑 config.json 里设 \"allow_commands\": true 后重启"
            await link_send(link, {"type": "toast", "text": msg})
            await link_send(link, {"type": "command_result", "ok": False, "output": msg})
        else:
            cmd = str(data.get("command", ""))[:4000]
            ok, out = await run_blocking(run_command_text, cmd)
            log.info("手机执行命令: %s", cmd[:200])
            await link_send(link, {"type": "command_result", "ok": ok,
                                   "output": out, "command": cmd})
    elif t == "record_start":
        # 屏幕录制：只录屏幕源；切到摄像头时先提示，不启动。
        if state.get("source") != "screen":
            await link_send(link, {"type": "toast", "text": "录制只支持屏幕画面，先切回屏幕再录"})
            await link_send(link, RECORDER.status())
        else:
            _want_a = _to_bool(data.get("with_audio", CFG.get("record_with_audio", True)), True)
            ok, msg = await run_blocking(
                RECORDER.start, int(state.get("stream_fps", CFG.get("fps", 3))), _want_a)
            await link_send(link, {"type": "toast", "text": msg})
            await link_send(link, RECORDER.status())
    elif t == "record_stop":
        ok, msg = await run_blocking(RECORDER.stop)
        await link_send(link, {"type": "toast", "text": msg})
        await link_send(link, RECORDER.status())
    elif t == "record_status":
        await link_send(link, RECORDER.status())
    elif t == "ink_start":
        if INK_TRACKER is None:
            await link_send(link, {"type": "ink_state", "running": False, "recording": False,
                                   "error": "书写痕迹模块未加载，请更新完整版本"})
        else:
            try:
                _ifps = float(data.get("fps", 12) or 12)
            except Exception:
                _ifps = 12.0
            try:
                _imd = int(data.get("max_dim", 1600) or 1600)
            except Exception:
                _imd = 1600
            try:
                _ith = int(data.get("threshold", 16) or 16)
            except Exception:
                _ith = 16
            _ok, _st = await run_blocking(INK_TRACKER.start, _ifps, _imd, _ith)
            _st["type"] = "ink_state"
            await link_send(link, _st)
    elif t == "ink_stop":
        if INK_TRACKER is None:
            await link_send(link, {"type": "ink_state", "running": False, "recording": False,
                                   "error": "书写痕迹模块未加载"})
        else:
            _ok, _st = await run_blocking(INK_TRACKER.stop)
            _st["type"] = "ink_state"
            await link_send(link, _st)
    elif t == "ink_status":
        # 纯只读静默查询：只回 ink_state，绝不发 toast 气泡
        if INK_TRACKER is not None:
            await link_send(link, INK_TRACKER.status())
        else:
            await link_send(link, {"type": "ink_state", "running": False, "recording": False,
                                   "error": "书写痕迹模块未加载"})
    elif t == "audio_loopback_start":
        # 声音推流：默认关闭，手机端手动打开才推；声卡不支持时报原因不崩溃。
        try:
            _LOOPBACK["volume"] = int(data.get("volume", _LOOPBACK["volume"]))
        except Exception:
            pass
        _apply_audio_opts(data)
        loopback_start(link)
        await link_send(link, _loopback_status())
    elif t == "audio_loopback_quality":
        # 运行中调整音质/压缩/门控无需重启声卡：重采样与编码在发送端按当前参数即时生效
        _apply_audio_opts(data)
        await link_send(link, _loopback_status())
    elif t == "lan_discover":
        try:
            _ld = _ext_mod("lan_discovery")
            _to = max(0.3, min(4.0, float(data.get("timeout", 1.2) or 1.2)))
            _lst = await _ld.discover_lan(
                port=45678, timeout=_to, token=str(CFG.get("token") or ""),
                target_addrs=["255.255.255.255", "127.255.255.255", "127.0.0.1"])
            for _it in _lst:
                _it["self"] = bool(
                    int(_it.get("port") or 0) == int(CFG.get("port") or 0)
                    and (_it.get("name") == socket.gethostname()
                         or _it.get("name") == (str(CFG.get("name") or socket.gethostname()))))
            await link_send(link, {"type": "lan_discover_result", "list": _lst, "error": ""})
        except Exception as e:
            await link_send(link, {"type": "lan_discover_result", "list": [], "error": str(e)})
    elif t == "ime_query":
        now_m = time.monotonic()
        cache = _IME_CACHE
        if now_m - float(cache.get("ts", 0.0)) >= 1.0:
            try:
                _ie, _wc = await run_blocking(_ext_mod("ime_probe").probe_foreground_edit)
                cache.update({"ts": now_m, "in_edit": bool(_ie), "window_class": str(_wc or "")})
            except Exception:
                cache.update({"ts": now_m, "in_edit": False, "window_class": ""})
        await link_send(link, {"type": "ime_state", "in_edit": bool(cache.get("in_edit")),
                              "window_class": str(cache.get("window_class") or "")})
    elif t == "hotkey":
        # 支持直接传组合串 spec（如 "Ctrl+Shift+Esc"）经服务端安全解析为组合键
        try:
            _ok, _res = _ext_mod("ime_probe").parse_hotkey_spec(str(data.get("spec", "")))
            if not _ok:
                await link_send(link, {"type": "toast", "text": "快捷键无效：" + str(_res)})
            else:
                await run_blocking(do_key, _res)
        except Exception as e:
            log.warning("自定义快捷键执行失败: %s", e)
    elif t == "audio_loopback_stop":
        loopback_stop()
        await link_send(link, _loopback_status())
    elif t == "audio_loopback_volume":
        try:
            _LOOPBACK["volume"] = max(0, min(100, int(data.get("level", 80))))
        except Exception:
            pass
        await link_send(link, _loopback_status())
    elif t == "audio_loopback_status":
        await link_send(link, _loopback_status())
    elif t == "quick":
        # 快捷指令：锁屏/息屏/关机/重启/打开软件，执行结果通过 quick_result 回显到手机卡片内联状态
        ok, msg = await run_blocking(run_quick, str(data.get("action", "")),
                                     str(data.get("name", "")), data.get("delay"))
        await link_send(link, {"type": "quick_result", "ok": bool(ok), "text": msg})
    elif t == "overlay":
        _ov_kw = {k: v for k, v in data.items() if k != "type"}
        show_overlay(**_ov_kw)
        if str(_ov_kw.get("text") or "").strip():
            await link_send(link, {"type": "action_ack", "kind": "overlay", "ok": True, "text": "横幅已显示在电脑屏幕上"})
    elif t == "notice_clear":
        notice_clear(str(data.get("kind", "all")))
        await link_send(link, {"type": "action_ack", "kind": "notice", "ok": True,
                               "text": "已清空电脑屏幕上的横幅与气泡"})
    elif t == "exec":
        _act = str(data.get("action", ""))
        ok, msg = await run_blocking(run_action, _act, data.get("delay", 15))
        await link_send(link, {"type": "action_ack", "kind": "power", "action": _act,
                               "ok": bool(ok), "text": msg})
    elif t == "open_path":
        _target = str(data.get("target", "")).strip()
        if _target:
            ok, msg = await run_blocking(open_path, _target)
            await link_send(link, {"type": "action_ack", "kind": "open", "ok": bool(ok), "text": msg})
        else:
            await link_send(link, {"type": "action_ack", "kind": "open", "ok": False, "text": "请先输入要打开的网址或路径"})
    elif t == "clipboard":
        # 文-15/17/18：文本合法性校验 + 指纹防回环（刚由电脑同步给手机又原样推回的内容不重复写）
        _ctext = str(data.get("text", "") or "")
        try:
            _st = _ext_mod("sys_tools")
            _ok, _reason = _st.validate_clip_text(_ctext)
            if not _ok:
                await link_send(link, {"type": "toast", "text": "剪贴板未写入：" + _reason})
            else:
                _h = _st.fnv1a_64(_ctext)
                # 手机主动发来的写入指令始终执行；防回环由写入时间宽限与指纹对齐负责
                set_clipboard(_ctext)
                _CLIP_SYNC["last_applied_hash"] = _h
                _CLIP_SYNC["last_sent_hash"] = _h
                _CLIP_SYNC["last_apply_ts"] = time.monotonic()
                _CLIP_SYNC["seq"] += 1
                await link_send(link, {"type": "clipboard_state",
                                      "auto": _to_bool(CFG.get("clipboard_auto_sync"), False),
                                      "last_hash": _CLIP_SYNC["last_sent_hash"],
                                      "seq": _CLIP_SYNC["seq"]})
                await link_send(link, {"type": "action_ack", "kind": "clipboard", "ok": True,
                                       "text": "已写入电脑剪贴板（%d 字）" % len(_ctext)})
        except Exception as e:
            log.warning("处理剪贴板推送失败: %s", e)
            set_clipboard(_ctext)
    elif t == "clipboard_auto_sync":
        if "on" in data:
            CFG["clipboard_auto_sync"] = _to_bool(data.get("on"), False)
            save_config(CFG)
        await link_send(link, {"type": "clipboard_state",
                              "auto": _to_bool(CFG.get("clipboard_auto_sync"), False),
                              "last_hash": _CLIP_SYNC["last_sent_hash"],
                              "seq": _CLIP_SYNC["seq"]})
    elif t == "privacy_config":
        _dirty = False
        if not data.get("query"):
            if "auto_blackout" in data and data.get("auto_blackout") is not None:
                CFG["privacy_auto_blackout"] = _to_bool(data.get("auto_blackout"), False)
                _dirty = True
            if "lock_disconnect" in data and data.get("lock_disconnect") is not None:
                CFG["privacy_lock_disconnect"] = _to_bool(data.get("lock_disconnect"), False)
                _dirty = True
        if _dirty:
            save_config(CFG)
        await link_send(link, {"type": "privacy_state",
                              "auto_blackout": _to_bool(CFG.get("privacy_auto_blackout"), False),
                              "lock_disconnect": _to_bool(CFG.get("privacy_lock_disconnect"), False),
                              "viewers": int(_PRIVACY_LAST_COUNT["n"])})
    elif t == "window_list":
        _wins = []
        _werr = ""
        try:
            _wins = await run_blocking(_ext_mod("sys_tools").list_windows)
        except Exception as e:
            _werr = str(e)
        await link_send(link, {"type": "window_list", "windows": _wins, "error": _werr})
    elif t == "window_focus":
        _wok, _wmsg = await run_blocking(_ext_mod("sys_tools").focus_window, data.get("id"))
        if _wok:
            await link_send(link, {"type": "toast", "text": "已把窗口置前：%s" % _wmsg})
            try:
                _wins2 = await run_blocking(_ext_mod("sys_tools").list_windows)
                await link_send(link, {"type": "window_list", "windows": _wins2, "error": ""})
            except Exception:
                pass
        else:
            await link_send(link, {"type": "toast", "text": "窗口置前失败：%s" % _wmsg})
    elif t == "blackout":
        _bo = bool(data.get("on", False))
        set_blackout(_bo)
        await link_send(link, {"type": "action_ack", "kind": "blackout", "ok": True,
                               "text": ("电脑黑屏已开启（在电脑上按 Esc 可立即恢复）" if _bo else "已关闭电脑黑屏，画面恢复")})
    elif t == "mouse":
        if state.get("source") == "camera":
            # 摄像头画面下只观看、不控鼠标；放行 release:"all" 以释放可能按住的按键
            if data.get("release") == "all":
                release_all()
            else:
                _last_cam_mouse_block[0] = _last_cam_mouse_block[0] + 1
                now_m = time.time()
                if now_m - _last_cam_mouse_block_log[0] > 3.0:
                    _last_cam_mouse_block_log[0] = now_m
                    log.info("当前处于摄像头画面，已忽略鼠标触控指令（累计拦截 %d 次）", _last_cam_mouse_block[0])
        else:
            do_mouse(data)
    elif t == "list_dir":
        res = await run_blocking(list_dir, data.get("path", ""))
        res["type"] = "dir_list"
        await link_send(link, res)
    elif t == "download":
        res = await run_blocking(read_file_b64, data.get("path", ""))
        res["type"] = "file_data"
        await link_send(link, res)
    elif t == "chat":
        handle_chat(data.get("text", ""),
                    sender_name=str(data.get("nick") or ""),
                    bubble=bool(data.get("bubble_notify", False)),
                    sound=data.get("sound", True))
    elif t == "chat_history":
        await link_send(link, {"type": "chat_history", "items": _CHAT_LOG[-100:]})
    elif t == "wallpaper":
        ok = await run_blocking(set_wallpaper, data.get("data", ""))
        await link_send(link, {"type": "toast",
                               "text": "壁纸已更换" if ok else "换壁纸失败（看电脑端日志）"})
    elif t == "wallpaper_restore":
        ok = await run_blocking(restore_wallpaper)
        await link_send(link, {"type": "toast",
                               "text": "已恢复原壁纸" if ok else "恢复失败：没有找到原壁纸记录"})
    elif t == "snapshot":
        await take_snapshot(link, screen_grab, cam, state["source"])
    elif t == "key":
        # 键盘注入可能很慢（整段文字逐字符模拟），放到线程池，别卡住推流
        await run_blocking(do_key, data)
    elif t == "input_release":
        # 前端退出全屏/切页/失焦时主动兜底：抬起所有按住的东西
        rel = await run_blocking(release_all)
        await link_send(link, {"type": "input_state", "released": rel, "held": held_state()})
    elif t == "input_state":
        await link_send(link, {"type": "input_state", "held": held_state()})
    elif t == "vdisplay_viewers":
        mgr = get_vd_manager(create=True)
        if mgr is not None:
            await run_blocking(mgr.note_viewers, int(data.get("count", 0)))
        await _privacy_on_viewer_count(int(data.get("count", 0)))
    elif t == "vdisplay_install_driver":
        # 驱动自动安装：管理员运行则后台静默；普通权限返回引导（allow_uac=True 时弹一次 UAC）
        if _vd_installer is None and _vds is None:
            await link_send(link, {"type": "vdisplay_install_progress", "state": "failed", "stage": "failed",
                                   "message": "安装模块未加载（仅支持 Windows）", "percent": 0, "running": False})
        else:
            try:
                loop = asyncio.get_running_loop()
                _vd_install_sinks[id(link)] = (loop, link)
            except Exception:
                pass
            inst = get_vd_installer(create=True)
            allow_uac = bool(data.get("allow_uac", False))
            force_zip = bool(data.get("force_zip", False))
            accepted, msg, need_elev = inst.start(allow_uac=allow_uac, force_zip=force_zip)
            await link_send(link, dict(inst.snapshot(), type="vdisplay_install_progress"))
            if msg:
                await link_send(link, {"type": "toast", "text": msg})
    elif t == "vdisplay_install_status":
        try:
            _vd_install_sinks[id(link)] = (asyncio.get_running_loop(), link)
        except Exception:
            pass
        inst = get_vd_installer(create=True)
        if inst is None:
            await link_send(link, {"type": "vdisplay_install_progress", "state": "failed", "stage": "failed",
                                   "message": "安装模块未加载", "percent": 0, "running": False})
        else:
            await link_send(link, dict(inst.snapshot(), type="vdisplay_install_progress"))
    elif t == "vdisplay_status":
        # 只读状态查询（前端定时刷新插槽与宽限倒计时用）：静默返回状态，不弹「操作完成」toast 遮挡画面
        mgr = get_vd_manager(create=True)
        if mgr is not None:
            await link_send(link, await run_blocking(mgr.status))
        else:
            await link_send(link, {"type": "vdisplay_state", "supported": False,
                                   "reason": "虚拟屏模块未加载", "slots": [], "outputs": []})
    elif t in ("vdisplay_enable", "vdisplay_disable", "vdisplay_config",
               "vdisplay_set_mode", "vdisplay_release_now"):
        mgr = get_vd_manager(create=True)
        if mgr is None:
            await link_send(link, {"type": "toast", "text": "虚拟屏模块不可用（仅支持 Windows 且需安装虚拟显示驱动）"})
            await link_send(link, {"type": "vdisplay_state", "supported": False,
                                   "reason": "虚拟屏模块未加载", "slots": [], "outputs": []})
        else:
            ok, msg = True, ""
            sid = str(data.get("id", data.get("slot", "vd1")))
            if t == "vdisplay_enable":
                ok, msg = await run_blocking(
                    mgr.enable_slot, sid,
                    data.get("width"), data.get("height"), data.get("refresh"), False)
                if ok:
                    dev_name = next((s["device"] for s in mgr.status()["slots"] if s["id"] == sid), None)
                    mss_idx = await run_blocking(lambda: mgr.backend.find_mss_index(dev_name)) if dev_name else None
                    if mss_idx:
                        CFG["monitor_index"] = int(mss_idx)
                        save_config(CFG)
                        state["source"] = "screen"
                        state["restart_at"] = time.time() + 0.001
                        mons = await run_blocking(list_monitors)
                        await link_send(link, {"type": "monitors", "list": mons, "current": int(mss_idx)})
                        # 启用新插槽若导致其它插槽进入宽限，这里不动；当前 viewer 在线，状态机会保持 active
                        mgr.note_viewers(max(1, len(hub.viewers)))
                    msg = "虚拟屏 %s 已启用%s" % (sid, ("并切到该屏推流" if mss_idx else "（未找到采集序号，请手动切换显示器）"))
                else:
                    # 启用失败：把上一轮可能被切走的配置不动，只回报原因
                    pass
            elif t == "vdisplay_disable":
                ok, msg = await run_blocking(mgr.disable_slot, sid, "用户手动关闭")
                msg = "虚拟屏 %s 已关闭" % sid if ok else msg
                # 如果当前正在推流的显示器已经不是活动显示器，切回主屏
                cur = int(CFG.get("monitor_index", 1) or 0)
                mons = await run_blocking(list_monitors)
                if not any(m.get("index") == cur for m in mons):
                    CFG["monitor_index"] = 1
                    save_config(CFG)
                    state["restart_at"] = time.time() + 0.001
                    await link_send(link, {"type": "monitors", "list": mons, "current": 1})
            elif t == "vdisplay_set_mode":
                ok, msg = await run_blocking(mgr.set_slot_mode, sid,
                                             data.get("width"), data.get("height"), data.get("refresh"))
            elif t == "vdisplay_config":
                ok, msg = await run_blocking(
                    mgr.configure,
                    data.get("grace_seconds"), data.get("auto_reclaim"), data.get("auto_disconnect_physical"))
                if ok:
                    CFG["vdisplay_grace_seconds"] = mgr.grace_seconds
                    CFG["vdisplay_auto_reclaim"] = mgr.auto_reclaim
                    CFG["vdisplay_disconnect_physical"] = mgr.auto_disconnect_physical
                    save_config(CFG)
            elif t == "vdisplay_release_now":
                ok, msg = True, "已释放全部虚拟屏"
                for s in list(mgr.status()["slots"]):
                    if s["state"] != "idle":
                        await run_blocking(mgr.disable_slot, s["id"], "手动立即回收")
                cur = int(CFG.get("monitor_index", 1) or 0)
                mons = await run_blocking(list_monitors)
                if not any(m.get("index") == cur for m in mons):
                    CFG["monitor_index"] = 1
                    save_config(CFG)
                    state["restart_at"] = time.time() + 0.001
                    await link_send(link, {"type": "monitors", "list": mons, "current": 1})
            await link_send(link, await run_blocking(mgr.status))
            await link_send(link, {"type": "toast", "text": msg if msg else ("操作完成" if ok else "操作失败")})
    elif t == "brightness":
        await run_blocking(do_brightness, data.get("level", 50))
    elif t == "process_list":
        procs = await run_blocking(list_processes)
        await link_send(link, {"type": "process_list", "processes": procs})
    elif t == "kill_process":
        await run_blocking(kill_process, data.get("pid", 0))
    elif t == "proof_interval":
        try:
            state["proof_interval"] = max(0, int(data.get("seconds", 0)))
        except Exception:
            state["proof_interval"] = 0
        log.info("自动存证间隔: %s秒", state["proof_interval"])
    elif t == "tts":
        await run_blocking(do_tts, data.get("text", ""))
        await link_send(link, {"type": "action_ack", "kind": "tts", "ok": True, "text": "电脑正在朗读：" + str(data.get("text", ""))[:30]})
    elif t == "audio_play":
        ok = await run_blocking(audio_play, data.get("name", ""),
                                bool(data.get("loop", False)), data.get("volume"))
        if not ok:
            await link_send(link, {"type": "action_ack", "kind": "audio", "ok": False,
                                   "text": "音频播放失败：文件不存在，或电脑端不支持该格式"})
        await _send_audio_state(link)
    elif t == "audio_pause":
        await run_blocking(audio_pause)
        await _send_audio_state(link)
    elif t == "audio_resume":
        await run_blocking(audio_resume)
        await _send_audio_state(link)
    elif t == "audio_stop":
        await run_blocking(audio_stop)
        await _send_audio_state(link)
    elif t == "audio_volume":
        await run_blocking(audio_set_volume, data.get("level", 80))
        await _send_audio_state(link)
    elif t == "audio_loop":
        _audio_state["loop"] = bool(data.get("loop", False))
        await _send_audio_state(link)
    elif t == "audio_force_stop":
        await run_blocking(audio_force_stop)
        await _send_audio_state(link)
    elif t == "input_lock":
        on = bool(data.get("on", False))
        if on:
            await run_blocking(_input_lock_on)
        else:
            await run_blocking(_input_lock_off)
        await link_send(link, _input_lock_state())
    elif t == "input_lock_query":
        await link_send(link, _input_lock_state())
    elif t == "camera_probe":
        active_idx = cam.index_in_use if (cam is not None and cam.cap is not None) else None
        report = await run_capture(camera_probe, active_idx)
        log.info("摄像头检测结果: %s", report.get("hint", report))
        await link_send(link, {"type": "camera_probe", "report": report})
    elif t == "popup":
        _pop_kw = {k: v for k, v in data.items() if k not in ("type", "text", "duration")}
        do_popup(data.get("text", ""), data.get("duration", 5), **_pop_kw)
        await link_send(link, {"type": "action_ack", "kind": "popup", "ok": True, "text": "气泡已弹出到电脑屏幕"})
    elif t == "alarm":
        _al_delay = data.get("delay", 60)
        do_alarm(_al_delay, data.get("text", ""), **{k: v for k, v in data.items() if k not in ("type", "delay", "text")})
        try:
            _al_sec = int(float(_al_delay))
        except Exception:
            _al_sec = 60
        _al_desc = ("%.1f 分钟后" % (_al_sec / 60.0)) if _al_sec >= 60 and _al_sec % 60 else ("%d 秒后" % _al_sec)
        if _al_sec >= 60 and _al_sec % 60 == 0:
            _al_desc = "%d 分钟后" % (_al_sec // 60)
        await link_send(link, {"type": "action_ack", "kind": "alarm", "ok": True, "text": "已订好闹钟，%s在电脑弹出提醒" % _al_desc})
    elif t == "alarm_cancel":
        _n = await run_blocking(cancel_all_alarms)
        await link_send(link, {"type": "action_ack", "kind": "alarm", "ok": True,
                               "text": ("已取消 %d 个未触发的闹钟" % _n) if _n else "当前没有未触发的闹钟"})
    elif t == "draw":
        draw_segment(data.get("x1", 0), data.get("y1", 0), data.get("x2", 0),
                     data.get("y2", 0), data.get("color", "#ff3b30"))
    elif t == "draw_clear":
        draw_clear()
    elif t == "stream_ctrl":
        on = bool(data.get("on", True))
        state["stream_on"] = on
        if on:
            state["stream_event"].set()
            state["stats_event"].set()   # 有人看了，立刻补一次状态
        else:
            state["stream_event"].clear()
        log.info("推流%s", "恢复" if on else "暂停（无人观看，静默节能）")


def _net_io():
    """读网络收发字节数；个别系统/容器读不到就返回 None"""
    try:
        import psutil
        return psutil.net_io_counters()
    except Exception:
        return None


async def report_stats(link, state):
    """定时上报 CPU/内存/网速（读不到的项显示 --，任务本身永不退出）"""
    psutil_missing_logged = False
    last = _net_io()
    last_t = time.time()
    start = time.time()
    while True:
        # 无人观看时降频到 60s 一次（静默节能），有人观看 3s 一次；
        # 有人刚连上来（stats_event）则立刻补一次，手机打开就能看到数据
        interval = 3 if state.get("stream_on", True) else 60
        try:
            await asyncio.wait_for(state["stats_event"].wait(), timeout=interval)
            state["stats_event"].clear()
        except asyncio.TimeoutError:
            pass
        now = time.time()
        up = down = -1.0
        net = _net_io()
        if net is not None:
            if last is not None:
                dt = max(now - last_t, 0.001)
                up = (net.bytes_sent - last.bytes_sent) / dt / 1024
                down = (net.bytes_recv - last.bytes_recv) / dt / 1024
            last = net
        last_t = now
        cpu = mem = -1
        try:
            import psutil
            cpu = round(psutil.cpu_percent(interval=0), 1)
            mem = round(psutil.virtual_memory().percent, 1)
        except ImportError:
            if not psutil_missing_logged:
                psutil_missing_logged = True
                log.warning("未安装 psutil，状态栏 CPU/内存显示 --（不影响其它功能）")
        except Exception:
            pass
        try:
            await link_send(link, {
                "type": "stats",
                "cpu": cpu,
                "mem": mem,
                "up_kbps": round(up, 1),
                "down_kbps": round(down, 1),
                "uptime": int(now - start),
                "active": (now - last_activity) < 30,
            })
        except Exception:
            return


async def stream(link, state, screen_grab, cam):
    """推流 + 移动侦测；切到屏幕时自动释放摄像头。

    采集（截屏/摄像头编码）在采集线程里跑，事件循环只负责转发；
    采用 monotonic 周期补偿（把采集编码耗时计入周期预算，高帧率不再虚标）；
    开启 skip_still_frames 时静止画面跳过发送，跳帧分支只走统一的周期剩余 sleep，绝不双睡；
    画质参数变更（quality_gen 自增）立即清除跳帧哈希缓存，保证新画质下一帧立即可见。
    """
    prev_small = None
    frame_count = 0
    motion_cooldown = 0
    last_src = state["source"]
    last_restart = state.get("restart_at", 0)
    last_proof = time.time()
    last_jpg_hash = None
    last_quality_gen = _QENG.get("quality_gen", 0)
    last_frame_at = 0.0
    unchanged_frames = 0
    next_tick = time.monotonic()
    last_dim_ts = 0.0
    _ensure_clip_poll_task(link)
    while True:
        if state.get("stream_on", True):
            await _maybe_push_stream_stats(link, state)
        if state.get("restart_at", 0) != last_restart:
            last_restart = state.get("restart_at", 0)
            try:
                await run_capture(cam.release)
            except Exception:
                pass
            if state["source"] == "camera":
                await run_capture(cam._ensure, True)
            prev_small = None
            frame_count = 0
            last_jpg_hash = None
            last_frame_at = 0.0
            unchanged_frames = 0
            next_tick = time.monotonic()
            log.info("推流已按看门狗要求重新开始")
        if not state.get("stream_on", True):
            # 无人观看：完全静默，阻塞等待有人观看（零 CPU 占用）
            await state["stream_event"].wait()
            next_tick = time.monotonic()
            continue
        src = state["source"]
        if src != last_src:
            if src == "screen":
                await run_capture(cam.release)
            last_src = src
            last_jpg_hash = None
            last_frame_at = 0.0
            unchanged_frames = 0
            next_tick = time.monotonic()

        gen_now = _QENG.get("quality_gen", 0)
        if gen_now != last_quality_gen:
            last_jpg_hash = None
            next_tick = time.monotonic()

        # 屏幕源默认优先尝试 H.264 视频流（内嵌编码器；浏览器 MSE 硬解；失败自动回退 JPEG）
        _h264_done = False
        if src == "screen" and _h264_cfg_mode() == "h264":
            _h264_done = await _stream_h264_tick(link, state, screen_grab)
        if not _h264_done:
            state["_active_codec"] = "jpeg"
            if _H264.get("last_state_notified") not in (None, (_h264_cfg_mode(), "jpeg")):
                _H264["last_state_notified"] = (_h264_cfg_mode(), "jpeg")
                await link_send(link, video_codec_state_payload(state))
            # 采集在采集线程里做，不阻塞事件循环里的控制指令和状态上报。
            _cap_t0 = time.perf_counter()
            jpg = await run_capture(screen_grab) if src == "screen" else await run_capture(cam.grab)
            _cap_ms = (time.perf_counter() - _cap_t0) * 1000.0
            if _QENG.get("v2") and _QENG.get("stepper") is not None:
                try:
                    _QENG["stepper"].observe(_cap_ms)
                except Exception:
                    pass

            skipped = False
            if jpg:
                # 更新真实输出宽高供 stream_stats 使用（只读 JPEG 头不解码，轻量节流）
                now_wall = time.time()
                if now_wall - last_dim_ts >= 1.5:
                    last_dim_ts = now_wall
                    try:
                        from PIL import Image
                        with Image.open(io.BytesIO(jpg)) as _im:
                            state["stream_width"], state["stream_height"] = int(_im.size[0]), int(_im.size[1])
                    except Exception:
                        pass

                if src == "screen":
                    RECORDER.feed(jpg)
                    max_min = int(CFG.get("record_max_minutes", 60) or 0)
                    if (RECORDER.recording and max_min > 0 and RECORDER.started_at
                            and time.time() - RECORDER.started_at > max_min * 60):
                        ok, msg = await run_blocking(RECORDER.stop)
                        await link_send(link, {"type": "toast",
                                               "text": "录制已到 %s 分钟上限，自动停止：%s" % (max_min, msg)})
                        await link_send(link, RECORDER.status())

                # 静止画面跳帧（默认关）：跳帧只记录 skipped，统一走循环末尾的周期补偿 sleep
                # 注意：哈希与时间戳只在「真正发送成功后」才提交，避免被外环码率整形丢弃的帧被误判为已发送而卡画面
                cur_digest = None
                if src == "screen" and CFG.get("skip_still_frames", False):
                    cur_digest = hashlib.sha256(jpg).digest()
                    try:
                        keepalive = max(0.2, float(CFG.get("frame_keepalive_seconds", 1.0) or 1.0))
                    except Exception:
                        keepalive = 1.0
                    now = time.time()
                    if (cur_digest == last_jpg_hash and gen_now == last_quality_gen
                            and now - last_frame_at < keepalive):
                        unchanged_frames += 1
                        skipped = True
                        try:
                            _get_stream_stats().record_skipped(1)
                        except Exception:
                            pass

                # 四维双环码控：内环每帧观测编码器原始输出字节调 JPEG quality（不看节流后字节防误判）；
                # 外环令牌桶按 max_kbps 硬限发送流量，超预算帧记 dropped 丢弃、走末尾统一周期 sleep。
                if not skipped and _QENG.get("v2"):
                    if _QENG.get("limiter") is not None and _QENG.get("max_kbps", 0) > 0:
                        try:
                            active_in = (time.time() - float(last_activity)) < 0.6
                            q_next = _QENG["limiter"].on_sent(
                                len(jpg), time.monotonic(), _QENG["max_kbps"], active=active_in)
                            STREAM["quality"] = int(q_next)
                            state["stream_quality"] = int(q_next)
                        except Exception:
                            pass
                    if _QENG.get("shaper") is not None and _QENG.get("max_kbps", 0) > 0:
                        try:
                            if not _QENG["shaper"].allow(len(jpg), time.monotonic(), _QENG["max_kbps"]):
                                skipped = True
                                try:
                                    _get_stream_stats().record_dropped(1)
                                except Exception:
                                    pass
                        except Exception:
                            pass

                if not skipped:
                    try:
                        await link.agent_send_frame({"type": "frame", "source": src}, jpg)
                        last_quality_gen = gen_now
                        if cur_digest is not None:
                            last_jpg_hash = cur_digest
                            last_frame_at = time.time()
                        try:
                            _get_stream_stats().record_frame(len(jpg), _cap_ms)
                        except Exception:
                            pass
                        frame_count += 1
                        if frame_count % 15 == 0 and src == "camera":
                            small = getattr(cam, "last_small", None)
                            if small and prev_small and len(small) == len(prev_small):
                                diff = sum(abs(a - b) for a, b in zip(small, prev_small)) / len(small)
                                if diff > CFG.get("motion_threshold", 8.0) and motion_cooldown == 0:
                                    await link_send(link, {"type": "motion",
                                                           "text": "摄像头检测到画面变化"})
                                    motion_cooldown = 10
                            if small:
                                prev_small = small
                        if motion_cooldown > 0:
                            motion_cooldown -= 1
                    except Exception as e:
                        log.error("推流失败: %s", e)
                        try:
                            _get_stream_stats().record_dropped(1)
                        except Exception:
                            pass
                        await asyncio.sleep(1)
                        next_tick = time.monotonic()
                        continue

        # 自动存证截图
        proof_sec = state.get("proof_interval", 0)
        if proof_sec > 0 and time.time() - last_proof > proof_sec:
            last_proof = time.time()
            await take_snapshot(link, screen_grab, cam, state["source"])

        if (not _h264_done) and _QENG.get("v2"):
            await _qeng_periodic_step(state, link)

        # 周期补偿：fps 预算扣除本轮已消耗的采集/编码/发送耗时，消除「编码耗时 + 完整周期 sleep」掉帧
        fps_now = max(1, int(state.get("stream_fps", CFG.get("fps", 3)) or 1))
        period = 1.0 / fps_now
        now_m = time.monotonic()
        if next_tick < now_m - period:
            next_tick = now_m
        next_tick += period
        _delay = next_tick - now_m
        if _delay > 0:
            await asyncio.sleep(_delay)
        else:
            await asyncio.sleep(0)


async def take_snapshot(link, screen_grab, cam, source):
    """手机点「存证截图」时，截一张当前画面交给 Hub 保存"""
    jpg = await run_capture(screen_grab) if source == "screen" else await run_capture(cam.grab)
    if jpg:
        await link.agent_send_frame({"type": "proof", "ts": int(time.time())}, jpg, important=True)


# ======================================================================
# ---------- 屏幕录制 / 声音推流 / 文件同步 / 快捷指令（v4.3 新增） ----------
# 只在 lan（本机一体版）实现；server/agent 端暂不支持，见 README 说明。
# 录制、同步、快捷指令都不改鉴权和已有接口；声音推流默认关闭。

def _recordings_dir():
    """录制保存目录：config.json 的 recordings_dir，留空=程序目录/recordings"""
    cfg = str(CONFIG.get("recordings_dir") or "").strip()
    p = os.path.abspath(os.path.expanduser(cfg)) if cfg else RECORDINGS_DIR_DEFAULT
    os.makedirs(p, exist_ok=True)
    return p


def _sync_dir():
    """同步基准目录：config.json 的 sync_dir，留空=程序目录/sync"""
    cfg = str(CONFIG.get("sync_dir") or "").strip()
    p = os.path.abspath(os.path.expanduser(cfg)) if cfg else SYNC_DIR_DEFAULT
    os.makedirs(p, exist_ok=True)
    return p


def _safe_rel_path(rel):
    """同步用的相对路径：只允许在同步目录内部，拦住 ../ 和绝对路径。
    返回清理后的相对路径，不合法返回 None。"""
    rel = str(rel or "").replace("\\", "/").strip().strip("/")
    if not rel or rel in (".", ".."):
        return None
    parts = []
    for part in rel.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            return None
        parts.append(part)
    if not parts:
        return None
    return "/".join(parts)


def _file_sha256(path):
    """流式算文件 sha256（大文件也不整块进内存），读失败返回 ''"""
    h = hashlib.sha256()
    try:
        with open(path, "rb") as f:
            while True:
                chunk = f.read(1024 * 1024)
                if not chunk:
                    break
                h.update(chunk)
        return h.hexdigest()
    except Exception:
        return ""


# 同步清单的 sha256 缓存：path -> (size, mtime_ns, digest)
_SYNC_HASH_CACHE = {}


def _sync_list_files():
    """电脑端同步目录的文件清单：相对路径、大小、修改时间、sha256。

    sha256 走缓存（size+mtime 没变就直接用上次的结果），只有新增/改动过的文件才重算；
    清单扫完把缓存整体换成本次目录里真实存在的文件，已删除的文件自然淘汰。
    手机每次刷新清单都会调这里，几 GB 的目录全量重算会让手机干等好几秒。
    """
    global _SYNC_HASH_CACHE
    root = _sync_dir()
    items = []
    cache = {}
    prev = _SYNC_HASH_CACHE
    for dirpath, _dirnames, filenames in os.walk(root):
        for fn in filenames:
            path = os.path.join(dirpath, fn)
            rel = os.path.relpath(path, root).replace("\\", "/")
            try:
                st = os.stat(path)
            except Exception:
                continue
            key = (st.st_size, getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9)))
            hit = prev.get(path)
            if hit and hit[0] == key:
                digest = hit[1]
            else:
                digest = _file_sha256(path)
            if digest:
                cache[path] = (key, digest)
            items.append({"rel": rel, "size": st.st_size,
                          "mtime": st.st_mtime, "sha256": digest})
    _SYNC_HASH_CACHE = cache
    items.sort(key=lambda x: x["rel"])
    return items


# ---------- 屏幕录制 ----------
# 复用已有 mss 截屏管线：推流循环每帧把 JPEG 交给录制器，录制器在自己
# 的线程里解码、写入 mp4（cv2.VideoWriter，优先 H.264，拿不到再回退 mp4v），
# 不阻塞推流；队列满了就丢最旧的帧，保证画面不卡。只录屏幕源，不录摄像头。

def _open_mp4_writer(cv2, path, fps, size):
    """按顺序尝试 mp4 编码器，返回 (writer, codec)。

    优先 H.264（avc1 / H264）：iOS Safari 和绝大多数手机浏览器都能直接播放；
    mp4v（MPEG-4 Part 2）在 Windows 上几乎总能打开，但 iOS Safari 播不了，
    所以只当兜底。实际用的是哪个写日志，出问题好排查。
    """
    for code in ("avc1", "H264", "mp4v"):
        try:
            writer = cv2.VideoWriter(path, cv2.VideoWriter_fourcc(*code), float(fps), size)
        except Exception as e:
            log.warning("录制编码器 %s 初始化失败: %s", code, e)
            continue
        if writer is not None and writer.isOpened():
            return writer, code
        try:
            if writer is not None:
                writer.release()
        except Exception:
            pass
        log.info("录制编码器 %s 不可用，尝试下一个", code)
    return None, ""


def _find_ffmpeg():
    """查找 ffmpeg 可执行文件：env FFMPEG_PATH -> PATH -> 程序目录 -> Python 同级目录。"""
    env_p = str(os.environ.get("FFMPEG_PATH") or "").strip()
    if env_p and os.path.isfile(env_p):
        return env_p
    w = shutil.which("ffmpeg")
    if w:
        return w
    cands = [
        os.path.join(BASE_DIR, "ffmpeg.exe"),
        os.path.join(BASE_DIR, "ffmpeg"),
        os.path.join(os.path.dirname(sys.executable), "ffmpeg.exe"),
        os.path.join(os.path.dirname(sys.executable), "ffmpeg"),
    ]
    for p in cands:
        if p and os.path.isfile(p):
            return p
    return None


class _RecAudioCapture:
    """单次录制的音频采集器（独立线程写 48kHz/2ch s16le PCM 文件，不与声音推流互抢队列）。

    - Windows 正式模式：独立 WASAPI loopback 采集（与用户是否开着声音推流无关，WASAPI 支持共享采集）；
    - --demo 非 Windows 环境：按真实录制时长合成轻柔测试音轨 PCM，便于无 Windows 环境验证混音链路。
    """

    def __init__(self, pcm_path):
        self.pcm_path = pcm_path
        self.stop_event = threading.Event()
        self.thread = None
        self.mode = "none"
        self.error = ""
        self.bytes_written = 0

    def start(self):
        try:
            if sys.platform == "win32":
                import numpy as np
                import soundcard  # noqa: F401
                self.mode = "wasapi"
            elif CFG.get("demo"):
                self.mode = "demo_sine"
            else:
                self.error = "电脑声音采集仅支持 Windows（WASAPI loopback）"
                return False
        except Exception as e:
            self.error = "声音组件不可用: %s" % e
            return False
        # 预创建空文件验证目录可写
        try:
            with open(self.pcm_path, "wb"):
                pass
        except Exception as e:
            self.error = "临时音频文件不可写: %s" % e
            return False
        self.thread = threading.Thread(target=self._run, daemon=True, name="pcm-rec-audio")
        self.thread.start()
        return True

    def _run(self):
        try:
            if self.mode == "wasapi":
                import numpy as np
                mic = _loopback_mic()
                if mic is None:
                    self.error = "找不到默认扬声器回环设备"
                    return
                with mic.recorder(samplerate=48000, channels=2) as rec:
                    with open(self.pcm_path, "wb") as f:
                        while not self.stop_event.is_set():
                            data = rec.record(numframes=4800)
                            if data is None or len(data) == 0:
                                continue
                            pcm = (np.clip(np.asarray(data, dtype=np.float32), -1.0, 1.0) * 32767.0)
                            raw = pcm.astype("<i2").tobytes()
                            f.write(raw)
                            self.bytes_written += len(raw)
            else:
                import math
                import struct
                with open(self.pcm_path, "wb") as f:
                    phase = 0.0
                    while not self.stop_event.is_set():
                        n = 4800  # 100ms @48k
                        out = []
                        for i in range(n):
                            t0 = (i / 48000.0) + phase
                            # 轻柔双音和弦（440Hz + 554.37Hz），音量很小不刺耳
                            v = int(1800.0 * math.sin(2 * math.pi * 440.0 * t0)
                                    + 1200.0 * math.sin(2 * math.pi * 554.37 * t0))
                            out.append(struct.pack("<hh", v, v))
                        phase += n / 48000.0
                        blob = b"".join(out)
                        f.write(blob)
                        self.bytes_written += len(blob)
                        self.stop_event.wait(0.1)
        except Exception as e:
            self.error = "音频采集异常: %s" % e
            log.warning("录制音频采集异常: %s", e)

    def stop(self):
        self.stop_event.set()
        if self.thread is not None:
            self.thread.join(timeout=3.0)


def _mux_audio_into_mp4(video_path, pcm_path):
    """用 ffmpeg 把原始 PCM 混成 AAC 音轨并封装进 mp4（视频流 copy 不重编码）。返回 (ok, note)。"""
    ff = _find_ffmpeg()
    if not ff:
        return False, "未找到 ffmpeg"
    tmp_out = video_path[:-4] + ".mux.mp4"
    cmd = [ff, "-y", "-i", video_path,
           "-f", "s16le", "-ar", "48000", "-ac", "2", "-i", pcm_path,
           "-map", "0:v:0", "-map", "1:a:0",
           "-c:v", "copy", "-c:a", "aac", "-b:a", "128k", "-shortest", tmp_out]
    try:
        p = subprocess.run(cmd, capture_output=True, timeout=180)
        if p.returncode == 0 and os.path.isfile(tmp_out) and os.path.getsize(tmp_out) > 0:
            os.replace(tmp_out, video_path)
            return True, "已混入电脑声音（AAC 128k）"
        err = (p.stderr or b"").decode("utf-8", errors="ignore")[-400:]
        log.warning("ffmpeg 混音失败 rc=%s: %s", p.returncode, err)
        return False, "音频合成失败，已保留无声视频"
    except Exception as e:
        log.warning("ffmpeg 混音异常: %s", e)
        return False, "音频合成异常（%s），已保留无声视频" % e
    finally:
        try:
            if os.path.isfile(tmp_out):
                os.remove(tmp_out)
        except Exception:
            pass


class ScreenRecorder:
    def __init__(self):
        self._lock = threading.Lock()
        self._thread = None
        self._queue = None
        self._stop = None
        self._writer = None
        self.recording = False
        self.filename = ""
        self.path = ""
        self.started_at = 0.0
        self.frames = 0
        self.error = ""
        self.with_audio = False
        self.audio_note = ""
        self._acap = None

    def status(self):
        size = 0
        if self.path:
            try:
                size = os.path.getsize(self.path)
            except Exception:
                size = 0
        return {"type": "recording_state", "recording": bool(self.recording),
                "filename": self.filename, "seconds": int(time.time() - self.started_at)
                if self.recording and self.started_at else 0,
                "frames": self.frames, "size": size, "error": self.error,
                "with_audio": bool(self.with_audio), "audio_note": str(self.audio_note or "")}

    def start(self, fps, with_audio=None):
        """开始录制。返回 (ok, message)。已在录就直接返回当前状态。"""
        with self._lock:
            if self.recording:
                return True, "正在录制：%s" % self.filename
            try:
                import cv2
            except ImportError:
                return False, "录制不可用：缺少 opencv（pip install opencv-python-headless）"
            self.error = ""
            self.audio_note = ""
            self.with_audio = False
            self._acap = None
            root = _recordings_dir()
            name = time.strftime("rec-%Y%m%d-%H%M%S.mp4", time.localtime())
            path = os.path.join(root, name)
            self._queue = _queue.Queue(maxsize=30)
            self._stop = threading.Event()
            self._writer = None
            self.filename, self.path = name, path
            self.started_at, self.frames = time.time(), 0
            self.recording = True

            want_audio = _to_bool(CFG.get("record_with_audio", True), True) if with_audio is None else bool(with_audio)
            if want_audio:
                if not _find_ffmpeg():
                    self.audio_note = "未找到 ffmpeg，本次为无声录制"
                else:
                    pcm_path = os.path.join(root, ".rec_audio_%d_%d.pcm" % (int(time.time() * 1000), os.getpid()))
                    cap = _RecAudioCapture(pcm_path)
                    if cap.start():
                        self._acap = cap
                        self.with_audio = True
                    else:
                        self.audio_note = cap.error or "电脑声音采集不可用，本次为无声录制"

            t = threading.Thread(target=self._writer_loop, args=(cv2, path, max(1, int(fps))),
                                 daemon=True, name="pcm-recorder")
            self._thread = t
            t.start()
            log.info("开始屏幕录制: %s（fps=%s, with_audio=%s）", path, fps, self.with_audio)
            tail = "（含系统声音）" if self.with_audio else ""
            return True, "开始录制：%s%s" % (name, tail)

    def feed(self, jpg_bytes):
        """推流循环每帧调用：把 JPEG 交给录制线程（不阻塞，队列满丢旧帧）。"""
        if not self.recording or self._queue is None:
            return
        try:
            self._queue.put_nowait(jpg_bytes)
        except _queue.Full:
            try:
                self._queue.get_nowait()
                self._queue.put_nowait(jpg_bytes)
            except Exception:
                pass

    def _writer_loop(self, cv2, path, fps):
        writer = None
        size = None
        try:
            import numpy as np
            while not self._stop.is_set() or not self._queue.empty():
                try:
                    jpg = self._queue.get(timeout=0.2)
                except _queue.Empty:
                    continue
                try:
                    arr = np.frombuffer(jpg, dtype=np.uint8)
                    frame = cv2.imdecode(arr, cv2.IMREAD_COLOR)
                    if frame is None:
                        continue
                    h, w = frame.shape[:2]
                    if size is None:
                        size = (w, h)
                        writer, codec = _open_mp4_writer(cv2, path, fps, size)
                        if writer is None:
                            self.error = "打不开 mp4 编码器（H.264 / mp4v 都不可用），录制失败"
                            self.recording = False
                            log.error(self.error)
                            break
                        log.info("录制编码器: %s", codec)
                    if (w, h) != size:
                        frame = cv2.resize(frame, size)
                    writer.write(frame)
                    self.frames += 1
                except Exception as e:
                    log.warning("录制写帧失败: %s", e)
        except Exception as e:
            self.error = "录制失败: %s" % e
            log.error(self.error)
        finally:
            try:
                if writer is not None:
                    writer.release()
            except Exception:
                pass
            # 0 帧或编码器没打开：删掉空文件，别留个打不开的 mp4
            if self.frames == 0 and os.path.exists(path):
                try:
                    os.remove(path)
                except Exception:
                    pass
            log.info("屏幕录制结束: %s（%s 帧）", path, self.frames)

    def stop(self):
        """停止录制并等写盘线程收尾；开启有声录制时混入 AAC 音轨。返回 (ok, message)。"""
        with self._lock:
            if not self.recording:
                return False, "现在没有在录制"
            self.recording = False
            if self._stop is not None:
                self._stop.set()
            thread = self._thread
            acap = self._acap
            self._acap = None
        if thread is not None:
            thread.join(timeout=5)
        pcm_path = acap.pcm_path if acap is not None else ""
        if acap is not None:
            try:
                acap.stop()
            except Exception:
                pass
        # 若录制期间因编码器异常提前终止（self.frames==0 文件已删），按无声处理
        if self.with_audio and pcm_path and self.frames > 0 and os.path.isfile(self.path):
            pcm_size = 0
            try:
                pcm_size = os.path.getsize(pcm_path)
            except Exception:
                pcm_size = 0
            if pcm_size >= 4800:  # 至少 25ms 数据避免空文件封装报错
                _ok, _note = _mux_audio_into_mp4(self.path, pcm_path)
                self.audio_note = _note
                self.with_audio = bool(_ok)
            else:
                self.with_audio = False
                self.audio_note = self.audio_note or "未采集到有效声音数据，保留无声视频"
        elif self.with_audio:
            self.with_audio = False
            self.audio_note = self.audio_note or "本次录制无有效画面帧，未生成有声文件"
        if pcm_path:
            try:
                if os.path.isfile(pcm_path):
                    os.remove(pcm_path)
            except Exception:
                pass
        name, frames = self.filename, self.frames
        size = 0
        try:
            size = os.path.getsize(self.path)
        except Exception:
            pass
        log.info("屏幕录制已保存: %s（%s 帧，%.1f MB，with_audio=%s）",
                 self.path, frames, size / 1048576, self.with_audio)
        msg = "录制已保存：%s（%s 帧）" % (name, frames)
        if self.audio_note and ("失败" in self.audio_note or "未找到" in self.audio_note or "不支持" in self.audio_note):
            msg += "；" + self.audio_note
        return True, msg


RECORDER = ScreenRecorder()


def _ink_out_dir():
    return _recordings_dir()


def _make_ink_grabber():
    """书写痕迹专用抓屏器（返回 PIL.Image 原图；在采样线程内独占创建与释放 mss，不干扰推流管线）。"""
    if CFG.get("demo"):
        demo_grab = make_demo_grabber()
        lk = threading.Lock()

        def _grab_demo():
            with lk:
                try:
                    return demo_grab(return_image=True)
                except Exception as e:
                    log.error("demo 书写痕迹抓屏失败: %s", e)
                    return None
        return _grab_demo

    holder = {"sct": None}

    def grab():
        try:
            import mss
            from PIL import Image
            sct = holder["sct"]
            if sct is None:
                sct = mss.MSS() if hasattr(mss, "MSS") else mss.mss()
                holder["sct"] = sct
            mons = sct.monitors
            idx = int(CFG.get("monitor_index", 1) or 0)
            if idx < 0 or idx >= len(mons):
                idx = 1 if len(mons) > 1 else 0
            shot = sct.grab(mons[idx])
            # 不叠画闪烁鼠标光标，避免光标移动被当成满屏细碎笔迹；保留原始分辨率交由会话统一缩放
            return Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
        except Exception as e:
            log.error("书写痕迹截屏失败: %s", e)
            return None

    def _close():
        sct = holder.get("sct")
        holder["sct"] = None
        if sct is not None:
            try:
                sct.close()
            except Exception:
                pass

    grab.close = _close
    return grab


INK_TRACKER = (_ink_mod.InkTraceManager(
    out_dir_getter=_ink_out_dir, grabber_factory=_make_ink_grabber
) if _ink_mod is not None else None)


def _recordings_list():
    root = _recordings_dir()
    items = []
    try:
        for fn in sorted(os.listdir(root), reverse=True):
            if not fn.lower().endswith(".mp4"):
                continue
            p = os.path.join(root, fn)
            if not os.path.isfile(p):
                continue
            try:
                items.append({"name": fn, "size": os.path.getsize(p),
                              "mtime": os.path.getmtime(p)})
            except Exception:
                pass
    except Exception as e:
        log.error("录制列表失败: %s", e)
    return items


# ---------- 声音推流（电脑系统声音 -> 手机） ----------
# 方案：Windows 上用 soundcard 的 WASAPI loopback 抓系统输出（不是麦克风），
# 100ms 一块 PCM（48kHz 双声道 16bit），base64 后走已有 WebSocket 文本通道
# 发给手机，手机用 Web Audio API 排队播放。默认关闭，手机端手动打开才推。
# 前置条件：Windows + soundcard（已进 requirements）；声卡不支持 loopback、
# 没有默认播放设备、或不是 Windows 时，状态会报 unavailable 并给原因，
# 不会崩溃，也不会偷偷改用麦克风。

_IME_CACHE = {"ts": 0.0, "in_edit": False, "window_class": ""}

_LOOPBACK = {"on": False, "status": "off", "reason": "",
             "volume": 80, "link": None, "task": None, "thread": None,
             "queue": None, "stop": None,
             "mode": "standard", "compress": True, "gate": True, "silent": False}


def _apply_audio_opts(data):
    if not isinstance(data, dict):
        return
    m = data.get("mode")
    if m in ("high", "standard", "saver"):
        _LOOPBACK["mode"] = m
    if "compress" in data and data["compress"] is not None:
        _LOOPBACK["compress"] = _to_bool(data["compress"], True)
    if "gate" in data and data["gate"] is not None:
        _LOOPBACK["gate"] = _to_bool(data["gate"], True)


def _loopback_status():
    return {"type": "audio_loopback_state", "on": bool(_LOOPBACK["on"]),
            "status": _LOOPBACK["status"], "reason": _LOOPBACK["reason"],
            "volume": int(_LOOPBACK["volume"]),
            "mode": _LOOPBACK.get("mode", "standard"),
            "compress": bool(_LOOPBACK.get("compress", True)),
            "gate": bool(_LOOPBACK.get("gate", True)),
            "silent": bool(_LOOPBACK.get("silent", False))}


def _loopback_mic():
    """返回默认扬声器对应的 WASAPI loopback 设备；找不到返回 None"""
    import soundcard as sc
    spk = None
    try:
        spk = sc.default_speaker()
    except Exception:
        spk = None
    mic = None
    if spk is not None:
        try:
            mic = sc.get_microphone(id=str(spk.name), include_loopback=True)
        except Exception:
            mic = None
    if mic is None:
        try:
            for m in sc.all_microphones(include_loopback=True):
                if getattr(m, "isloopback", False) and (spk is None or str(spk.name) in str(m.name)):
                    mic = m
                    break
        except Exception:
            mic = None
    return mic


def _loopback_capture():
    """采集线程：用 soundcard 的 WASAPI loopback 抓系统输出，100ms 一块放进队列。
    注意：sounddevice 的 WasapiSettings 没有 loopback 参数，不能用来抓系统声音。"""
    if sys.platform != "win32":
        _LOOPBACK["reason"] = "声音推流只支持 Windows（WASAPI loopback）"
        _LOOPBACK["status"] = "unavailable"
        return
    try:
        import numpy as np
        import soundcard  # noqa: F401
    except Exception as e:
        _LOOPBACK["reason"] = "缺少音频组件 soundcard（请更新到完整 exe）: %s" % e
        _LOOPBACK["status"] = "unavailable"
        return
    try:
        mic = _loopback_mic()
    except Exception as e:
        _LOOPBACK["reason"] = "声卡不支持 loopback：%s" % e
        _LOOPBACK["status"] = "unavailable"
        log.warning("声音推流打不开 loopback: %s", e)
        return
    if mic is None:
        _LOOPBACK["reason"] = "声卡不支持 loopback（找不到默认扬声器的回环设备）"
        _LOOPBACK["status"] = "unavailable"
        log.warning("声音推流不可用：%s", _LOOPBACK["reason"])
        return
    try:
        with mic.recorder(samplerate=48000, channels=2) as rec:
            _LOOPBACK["status"] = "on"
            log.info("声音推流已启动：%s", getattr(mic, "name", "loopback"))
            stop = _LOOPBACK["stop"]
            while stop is not None and not stop.is_set():
                data = rec.record(numframes=4800)      # 100ms
                if data is None or len(data) == 0:
                    continue
                pcm = (np.clip(np.asarray(data, dtype=np.float32), -1.0, 1.0) * 32767.0)
                raw = pcm.astype("<i2").tobytes()
                q = _LOOPBACK.get("queue")
                if q is not None:
                    try:
                        q.put_nowait(raw)
                    except _queue.Full:
                        pass
    except Exception as e:
        _LOOPBACK["reason"] = "声音推流中断或声卡不支持 loopback：%s" % e
        _LOOPBACK["status"] = "unavailable"
        log.warning("声音推流中断: %s", e)
    finally:
        if _LOOPBACK.get("status") != "unavailable":
            _LOOPBACK["status"] = "off"


async def _loopback_sender(link):
    """发送协程：队列取 48kHz 双声道 PCM 块，按当前音质重采样 -> 可选 ADPCM 压缩 -> 静音门控发送。

    - high/standard/saver -> (48000,2)/(32000,2)/(24000,1)；
    - compress=True 走 IMA ADPCM 4:1（codec="ima_adpcm"），否则裸 PCM（codec="pcm"）；
    - gate=True 时静音保留 hold 尾音后跳过发送，静音期每 2s 发 audio_silence 保活；刚恢复声音首包 resync=True。
    """
    last_status = None
    gate_obj = None
    try:
        gate_obj = _ext_mod("audio_codec").SilenceGate()
    except Exception:
        gate_obj = None
    while _LOOPBACK["on"]:
        status = _LOOPBACK["status"]
        if status != last_status:
            last_status = status
            try:
                await link_send(link, _loopback_status())
            except Exception:
                return
        q = _LOOPBACK.get("queue")
        try:
            chunk = q.get_nowait() if q is not None else None
        except Exception:
            chunk = None
        if chunk is None:
            await asyncio.sleep(0.03)
            continue
        try:
            ac = _ext_mod("audio_codec")
            resumed = False
            if gate_obj is not None:
                gate_obj.enabled = bool(_LOOPBACK.get("gate", True))
                action, resumed = gate_obj.feed(chunk, time.monotonic())
                if action == "skip":
                    _LOOPBACK["silent"] = True
                    continue
                if action == "keepalive":
                    _LOOPBACK["silent"] = True
                    await link_send(link, {"type": "audio_silence", "silent": True})
                    continue
                _LOOPBACK["silent"] = False
            else:
                _LOOPBACK["silent"] = False

            mcfg = ac.QUALITY_MODES.get(_LOOPBACK.get("mode", "standard"), ac.QUALITY_MODES["standard"])
            sr, ch = int(mcfg["sr"]), int(mcfg["ch"])
            if (sr, ch) != (48000, 2):
                out_pcm = ac.resample_pcm16(chunk, 48000, 2, sr, ch)
            else:
                out_pcm = chunk
            out_pcm = out_pcm[: len(out_pcm) & ~3]
            if not out_pcm:
                continue
            if _LOOPBACK.get("compress", True):
                payload = ac.encode_adpcm(out_pcm)
                codec = "ima_adpcm"
            else:
                payload = out_pcm
                codec = "pcm"
            await link_send(link, {"type": "audio_chunk", "sr": sr, "ch": ch,
                                   "codec": codec, "resync": bool(resumed),
                                   "data": base64.b64encode(payload).decode("ascii")})
        except Exception:
            await asyncio.sleep(0.05)


def loopback_start(link):
    """手机点开声音推流。返回 True/False，状态由 _loopback_status() 回传。"""
    if _LOOPBACK["on"]:
        return True
    _LOOPBACK["queue"] = _queue.Queue(maxsize=50)
    _LOOPBACK["stop"] = threading.Event()
    _LOOPBACK["link"] = link
    _LOOPBACK["on"] = True
    _LOOPBACK["silent"] = False
    _LOOPBACK["status"] = "starting"
    _LOOPBACK["reason"] = ""
    t = threading.Thread(target=_loopback_capture, daemon=True, name="pcm-loopback")
    _LOOPBACK["thread"] = t
    t.start()
    try:
        loop = asyncio.get_running_loop()
        _LOOPBACK["task"] = loop.create_task(_loopback_sender(link))
    except Exception as e:
        _LOOPBACK["reason"] = "启动发送失败: %s" % e
        _LOOPBACK["status"] = "unavailable"
        return False
    return True


def loopback_stop():
    if not _LOOPBACK["on"]:
        return
    _LOOPBACK["on"] = False
    _LOOPBACK["silent"] = False
    try:
        if _LOOPBACK["stop"] is not None:
            _LOOPBACK["stop"].set()
    except Exception:
        pass
    task = _LOOPBACK.get("task")
    if task is not None:
        try:
            task.cancel()
        except Exception:
            pass
    _LOOPBACK["task"] = None
    _LOOPBACK["status"] = "off"
    _LOOPBACK["reason"] = ""


# ---------- 快捷指令 ----------
# 锁屏/关机/重启沿用已有的 run_action；息屏是新加的（Windows 下发
# SC_MONITORPOWER 关显示器，不锁屏）。打开软件走 open_path，路径在
# config.json 的 quick_apps 里配（名字 -> 网址或程序路径/命令）。

def do_display_off():
    """息屏：只关显示器，不锁屏、不关机。非 Windows 返回 False。"""
    if sys.platform != "win32":
        log.warning("息屏只支持 Windows")
        return False
    try:
        import ctypes
        HWND_BROADCAST, WM_SYSCOMMAND, SC_MONITORPOWER = 0xFFFF, 0x0112, 0xF170
        ctypes.windll.user32.SendMessageW(HWND_BROADCAST, WM_SYSCOMMAND,
                                          SC_MONITORPOWER, 2)
        return True
    except Exception as e:
        log.error("息屏失败: %s", e)
        return False


def run_quick(action, name="", delay=None):
    """执行一条快捷指令，返回 (ok, message)，手机端回显用（不再强制弹中央 toast）。"""
    try:
        if action == "display_off":
            ok = do_display_off()
            return ok, "已息屏（动鼠标或按键盘恢复）" if ok else "息屏失败：仅支持 Windows"
        if action == "app":
            apps = (CFG.get("quick_apps") or {})
            target = apps.get(name)
            if not target:
                return False, "没有这个快捷软件：%s（在 config.json 的 quick_apps 里配）" % name
            ok, msg = open_path(target)
            return (True, "已打开：" + str(name)) if ok else (False, msg)
        if action in ("lock", "sleep", "shutdown", "reboot", "cancel_shutdown", "logout"):
            d = 15 if delay is None else delay
            return run_action(action, d)
        return False, "没有这个快捷指令：%s" % action
    except Exception as e:
        log.error("快捷指令 %s 失败: %s", action, e)
        return False, "执行失败: %s" % e


# ---------- 本机地址 / 访问提示 ----------

def local_ipv4():
    """本机所有非回环 IPv4（名字, 地址）"""
    found = []
    try:
        import psutil
        for ifname, addrs in psutil.net_if_addrs().items():
            for a in addrs:
                try:
                    if a.family == socket.AF_INET and a.address and not a.address.startswith("127."):
                        found.append((ifname, a.address))
                except Exception:
                    pass
    except Exception:
        pass
    if not found:
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.settimeout(0.2)
            try:
                s.connect(("8.8.8.8", 80))
                found.append(("", s.getsockname()[0]))
            finally:
                s.close()
        except Exception:
            pass
    # 去重 + 私有地址优先 + 热点网段（Windows 移动热点 192.168.137.x）最优先
    seen = set()
    uniq = []
    for ifname, ip in found:
        if ip in seen or ip.startswith("169.254."):
            continue
        seen.add(ip)
        uniq.append((ifname, ip))

    def rank(item):
        ip = item[1]
        if ip.startswith("192.168.137."):
            return 0
        if ip.startswith(("192.168.", "10.")) or ip.startswith("172."):
            return 1
        return 2

    virtual_hints = ("vethernet", "vmware", "virtualbox", "hyper-v", "wsl",
                     "tailscale", "zerotier", "loopback", "tap-", "tun", "vpn",
                     "docker", "br-", "utun")

    def full_rank(item):
        ifname, ip = item
        r = rank(item)
        name = (ifname or "").lower()
        if any(h in name for h in virtual_hints):
            r += 10
        return r

    uniq.sort(key=full_rank)
    return uniq


def access_urls(ips=None):
    if ips is None:
        ips = local_ipv4()
    port = CONFIG["port"]
    token = quote(str(CONFIG["token"]), safe="")
    scheme = "https" if HTTPS_ENABLED else "http"
    if not ips:
        ips = [("", "127.0.0.1")]
    return [f"{scheme}://{ip}:{port}/?token={token}" for _, ip in ips]


def write_access_file(urls):
    try:
        lines = [
            "手机监控电脑 · 局域网版",
            "",
            "手机和电脑连同一个热点（或同一个局域网）后，",
            "用手机浏览器打开下面任意一个地址（token 已带在地址里，自动登录）：",
            "",
        ]
        lines += ["  " + u for u in urls]
        lines += [
            "",
            "打不开时检查：1) 电脑防火墙是否放行（可运行 开放防火墙.bat）",
            "              2) 手机和电脑是否真的在同一个热点/局域网",
            "              3) config.json 里的端口是否被占用",
            "",
            "更新时间: " + time.strftime("%Y-%m-%d %H:%M:%S"),
        ]
        tmp = ACCESS_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8-sig") as f:
            f.write("\n".join(lines) + "\n")
        os.replace(tmp, ACCESS_FILE)
    except Exception as e:
        log.error("写访问地址文件失败: %s", e)


def print_urls(urls):
    log.info("=" * 62)
    log.info("手机访问地址（手机与电脑在同一热点/局域网）：")
    for u in urls:
        log.info("  %s", u)
    log.info("上面地址里已含 token，打开自动登录；完整列表也写进了「访问地址.txt」")
    log.info("=" * 62)


async def network_watch():
    """网络变化时刷新访问地址（比如启动后才开热点 / 换网）"""
    last = None
    while True:
        try:
            ips = local_ipv4()
            key = tuple(sorted(ip for _, ip in ips))
            if key != last:
                last = key
                urls = access_urls(ips)
                print_urls(urls)
                write_access_file(urls)
        except Exception as e:
            log.error("刷新网络地址失败: %s", e)
        await asyncio.sleep(10)


# ---------- 启动 ----------

async def supervise(name, coro_factory, delay=2.0):
    """后台任务崩了别拖着整个程序：记录原因并自动重启（带退避，避免刷屏）"""
    backoff = delay
    while True:
        started = time.time()
        try:
            await coro_factory()
            log.warning("任务 %s 结束，%.0f 秒后重启", name, backoff)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.error("任务 %s 异常: %s（%.0f 秒后重启）", name, e, backoff)
        if time.time() - started > 30:
            backoff = delay          # 稳定跑过一阵子，重置退避
        await asyncio.sleep(backoff)
        backoff = min(backoff * 2, 30)


ENGINE_STATE = {}
HTTPS_ENABLED = False


def ensure_https_cert():
    """生成/复用自签证书（手机浏览器用麦克风需要安全上下文）"""
    cert_path = os.path.join(BASE_DIR, "cert.pem")
    key_path = os.path.join(BASE_DIR, "key.pem")
    if os.path.isfile(cert_path) and os.path.isfile(key_path):
        return cert_path, key_path
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now = datetime.datetime.utcnow()
    san = [x509.IPAddress(ipaddress.ip_address("127.0.0.1")),
           x509.DNSName("localhost")]
    try:
        san.append(x509.DNSName(socket.gethostname().lower()))
    except Exception:
        pass
    for _ifname, ip in local_ipv4():
        try:
            san.append(x509.IPAddress(ipaddress.ip_address(ip)))
        except Exception:
            pass
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Phone PC Monitor")])
    cert = (x509.CertificateBuilder()
            .subject_name(subject).issuer_name(subject)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + datetime.timedelta(days=3650))
            .add_extension(x509.SubjectAlternativeName(san), critical=False)
            .sign(key, hashes.SHA256()))
    with open(key_path, "wb") as f:
        f.write(key.private_bytes(serialization.Encoding.PEM,
                                  serialization.PrivateFormat.PKCS8,
                                  serialization.NoEncryption()))
    with open(cert_path, "wb") as f:
        f.write(cert.public_bytes(serialization.Encoding.PEM))
    try:
        os.chmod(key_path, 0o600)
    except Exception:
        pass
    log.info("已生成自签 HTTPS 证书（手机首次打开需要点“继续前往”）")
    return cert_path, key_path


async def stream_watchdog():
    """兜底：手机在看着、却超过 15 秒没收到画面时，主动恢复推流"""
    while True:
        await asyncio.sleep(5)
        try:
            now = time.time()
            for name in list(hub.agents):
                if sum(1 for v in hub.viewers if viewer_wants(v, name)) <= 0:
                    continue
                if hub.agent_stream.get(name, 0) <= 0:
                    continue
                last = hub.last_frame_ts.get(name, 0)
                if last and now - last <= 15:
                    continue
                log.warning("设备 %s 超过 %d 秒没有画面，正在恢复推流",
                            name, 0 if not last else int(now - last))
                hub.last_frame_ts[name] = now
                try:
                    await hub.agents[name]["link"].server_send_json(
                        {"type": "stream_ctrl", "on": True})
                except Exception as e:
                    log.error("恢复推流指令失败: %s", e)
                st = ENGINE_STATE.get("state")
                if st is not None:
                    st["stream_event"].set()
                    st["restart_at"] = now      # 让 stream 重新开摄像头/采集
                await broadcast_devices()
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.error("推流看门狗异常: %s", e)


async def audio_monitor(link):
    """跟踪电脑端音频播放状态，状态变化时同步给手机（播完/循环）"""
    last = None
    while True:
        await asyncio.sleep(1.2)
        if sys.platform != "win32":
            continue
        try:
            st = dict(_audio_state)
            if st.get("playing"):
                r, mode = _mci("status %s mode" % _audio_alias)
                if r == 0 and mode.strip() == "stopped" and not st.get("paused"):
                    if st.get("loop"):
                        _mci("seek %s to start" % _audio_alias)
                        _mci("play %s" % _audio_alias)
                    else:
                        _mci("close %s" % _audio_alias)
                        _audio_state.update(playing=False, paused=False, name="")
                        st = dict(_audio_state)
            key = (st.get("playing"), st.get("paused"), st.get("name"), st.get("loop"), st.get("volume"))
            if key != last:
                last = key
                msg = dict(st)
                msg["type"] = "audio_state"
                await link_send(link, msg)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.error("音频状态同步失败: %s", e)


async def start_engine():
    """启动本机采集引擎，返回需要随服务关闭的任务列表"""
    if CFG.get("demo"):
        log.warning("DEMO 模式：使用合成画面，不采集真实屏幕")
        screen_grab = make_demo_grabber()
    else:
        screen_grab = make_screen_grabber()
        if screen_grab is None:
            screen_grab = make_null_grabber()

    cam = Camera()
    state = {
        "source": CFG.get("source", "screen"),
        "stream_on": True,
        "stream_event": asyncio.Event(),
        "stats_event": asyncio.Event(),
        "proof_interval": 0,
    }
    state.update(new_stream_state())
    state["stream_event"].set()
    if state["source"] == "camera":
        ok_cam = await run_capture(cam._ensure, True)
        if not ok_cam:
            state["source"] = "screen"
            log.warning("启动时默认摄像头打开失败，已回退屏幕采集：%s", cam.fail_reason)

    link = LocalLink()
    set_ws(link, asyncio.get_running_loop())
    name = str(CFG.get("name") or "").strip() or socket.gethostname()
    sw, sh = get_screen_size()

    hello = {
        "type": "hello", "role": "agent", "name": name,
        "os": platform.system().lower(), "screen_w": sw, "screen_h": sh,
    }

    async def local_agent_loop():
        # 每次（重新）进入都先注册，崩溃重启后页面能自动恢复
        await link_send(link, hello)
        await agent_loop(link)

    start_presence_listener()
    tasks = [
        asyncio.create_task(supervise("agent-loop", local_agent_loop), name="agent-loop"),
        asyncio.create_task(supervise("listen", lambda: listen(link, state, screen_grab, cam)),
                             name="agent-listen"),
        asyncio.create_task(supervise("stream", lambda: stream(link, state, screen_grab, cam)),
                             name="agent-stream"),
        asyncio.create_task(supervise("stats", lambda: report_stats(link, state)),
                             name="agent-stats"),
    ]
    ENGINE_STATE["state"] = state
    ENGINE_STATE["cam"] = cam
    tasks.append(asyncio.create_task(supervise("audio", lambda: audio_monitor(link)),
                                     name="agent-audio"))
    log.info("本机采集已启动: %s（%sx%s，屏幕 %s）", name, sw, sh, "摄像头" if state["source"] == "camera" else "屏幕")
    return tasks


AUDIO_EXTS = {".wav", ".mp3", ".wma", ".m4a", ".ogg", ".flac", ".aac"}
AUDIO_MAX_BYTES = 30 * 1024 * 1024


class _UploadTooLarge(Exception):
    """流式上传时累计大小超过上限：调用方删掉已写的部分文件后返回 413。"""


def _safe_audio_name(filename):
    # 浏览器/ multipart 可能把中文文件名做百分号编码，先还原
    base = os.path.basename(unquote(str(filename or "")))
    stem, ext = os.path.splitext(base)
    ext = ext.lower()
    if ext not in AUDIO_EXTS:
        return None
    stem = re.sub(r"[^0-9A-Za-z_\u4e00-\u9fa5-]+", "_", stem).strip("_")[:48] or "audio"
    return stem + ext


async def upload_audio(request):
    """手机上传音频到电脑（限 30MB，token 校验）"""
    if not check_token(request):
        return web.Response(status=401, text="unauthorized")
    try:
        form = await request.post()
    except Exception as e:
        return web.json_response({"error": "上传解析失败: %s" % e}, status=400)
    f = form.get("file")
    if f is None or not getattr(f, "filename", ""):
        return web.json_response({"error": "没有收到音频文件"}, status=400)
    name = _safe_audio_name(f.filename)
    if not name:
        return web.json_response({"error": "格式不支持，请用 mp3 / wav / wma / m4a"}, status=400)
    try:
        # 分块流式读/写：文件不再整块进内存，边读边写边累计大小。
        total = 0
        os.makedirs(AUDIO_DIR, exist_ok=True)
        stem, ext = os.path.splitext(name)
        path = os.path.join(AUDIO_DIR, name)
        n = 1
        while os.path.exists(path):
            path = os.path.join(AUDIO_DIR, "%s-%d%s" % (stem, n, ext))
            n += 1
        try:
            with open(path, "wb") as fp:
                while True:
                    chunk = f.file.read(1024 * 1024)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > AUDIO_MAX_BYTES:
                        raise _UploadTooLarge("文件太大（最大 30MB）")
                    fp.write(chunk)
                    # 让出事件循环，避免大文件上传期间画面/控制全卡住
                    await asyncio.sleep(0)
        except _UploadTooLarge:
            try:
                os.remove(path)
            except Exception:
                pass
            return web.json_response({"error": "文件太大（最大 30MB）"}, status=413)
    except Exception as e:
        return web.json_response({"error": "读取上传内容失败: %s" % e}, status=400)
    if not total:
        try:
            os.remove(path)
        except Exception:
            pass
        return web.json_response({"error": "文件是空的"}, status=400)
    os.makedirs(AUDIO_DIR, exist_ok=True)
    log.info("收到音频: %s（%.1f KB）", os.path.basename(path), total / 1024)
    return web.json_response({"ok": True, "name": os.path.basename(path), "size": total})


async def audio_list(request):
    """已上传的音频列表（token 校验）"""
    if not check_token(request):
        return web.Response(status=401, text="unauthorized")
    os.makedirs(AUDIO_DIR, exist_ok=True)
    items = []
    try:
        for fn in os.listdir(AUDIO_DIR):
            p = os.path.join(AUDIO_DIR, fn)
            if not os.path.isfile(p):
                continue
            try:
                items.append({"name": fn, "size": os.path.getsize(p), "mtime": os.path.getmtime(p)})
            except Exception:
                pass
    except Exception as e:
        log.error("音频列表失败: %s", e)
    items.sort(key=lambda x: -x["mtime"])
    return web.json_response({"files": items[:50],
                              "state": dict(_audio_state)})


# ---------- 存证/音频/更新文件保留清理 ----------
# 默认只保留最近 7 天（config.json 的 proof_retention_days 可改，0=不自动清理），
# 当天的内容永远不删；清理按文件修改时间算，超限的按时间删。

def cleanup_old_files(root, retention_days, *, skip_names=()):
    """删掉 root 下超过保留天数的文件，返回 (删掉个数, 释放字节数)。
    当天修改过的文件不删；skip_names 里的文件名不删；空子目录顺手清掉。"""
    if retention_days <= 0 or not os.path.isdir(root):
        return 0, 0
    today = datetime.date.today()
    cutoff = time.time() - retention_days * 86400
    deleted = 0
    freed = 0
    for dirpath, dirnames, filenames in os.walk(root, topdown=False):
        for fn in filenames:
            if fn in skip_names:
                continue
            path = os.path.join(dirpath, fn)
            try:
                st = os.stat(path)
            except Exception:
                continue
            if datetime.date.fromtimestamp(st.st_mtime) == today:
                continue
            if st.st_mtime >= cutoff:
                continue
            try:
                freed += st.st_size
                os.remove(path)
                deleted += 1
            except Exception as e:
                log.warning("清理旧文件失败 %s: %s", path, e)
        # 顺手清掉空子目录（不删 root 本身）
        if dirpath != root:
            try:
                os.rmdir(dirpath)
            except Exception:
                pass
    return deleted, freed


def cleanup_retention():
    """按保留天数清理 proof/、audio/、updates/，返回 (个数, 字节数)。
    updates/ 里的 pending.json / payload.bin 是待应用的更新，不删。"""
    days = int(CFG.get("proof_retention_days", 7))
    if days <= 0:
        return 0, 0
    total_n, total_b = 0, 0
    for root, skip in ((PROOF_DIR, ()),
                       (AUDIO_DIR, ()),
                       (UPDATES_DIR, ("pending.json", "payload.bin"))):
        n, b = cleanup_old_files(root, days, skip_names=skip)
        total_n += n
        total_b += b
    if total_n:
        log.info("保留清理：删掉 %d 个超过 %d 天的文件，释放 %.1f MB",
                 total_n, days, total_b / 1048576)
    return total_n, total_b


async def retention_cleanup_loop():
    """后台定期清理：启动时跑一次，之后每 6 小时跑一次。"""
    while True:
        try:
            await run_blocking(cleanup_retention)
        except Exception as e:
            log.error("保留清理失败: %s", e)
        await asyncio.sleep(6 * 3600)


async def proof_cleanup(request):
    """一键清空旧存证（token 校验）：只删超过保留天数的文件，当天的不删。"""
    if not check_token(request):
        return web.Response(status=401, text="unauthorized")
    try:
        n, b = await run_blocking(cleanup_retention)
    except Exception as e:
        return web.json_response({"error": "清理失败: %s" % e}, status=500)
    return web.json_response({"ok": True, "deleted": n,
                              "freed_mb": round(b / 1048576, 1),
                              "retention_days": int(CFG.get("proof_retention_days", 7))})


# ---------- 录制 / 同步 / 快捷指令 的 HTTP 接口（v4.3 新增） ----------
# 录制文件和同步文件都不进 proof 保留清理：录制是用户主动保存的，
# 同步目录是双向同步的基准，都只能在手机端列表里手动删除。

def _safe_media_name(name):
    """录制文件名：只允许 recordings/ 下的 .mp4，拦住路径穿越。"""
    base = os.path.basename(unquote(str(name or "")))
    if not base.lower().endswith(".mp4") or base in (".", ".."):
        return None
    return base


async def recordings_list(request):
    """录制列表（token 校验）：电脑 recordings/ 下的 mp4，按时间倒序。"""
    if not check_token(request):
        return web.Response(status=401, text="unauthorized")
    return web.json_response({"files": _recordings_list(),
                              "dir": _recordings_dir(),
                              "recording": RECORDER.status()})


async def recording_file(request):
    """下载一个录制文件（token 校验，FileResponse 流式，不整块进内存）。"""
    if not check_token(request):
        return web.Response(status=401, text="unauthorized")
    name = _safe_media_name(request.query.get("name", ""))
    if not name:
        return web.Response(status=400, text="文件名不对（只要 .mp4）")
    path = os.path.join(_recordings_dir(), name)
    if not os.path.isfile(path):
        return web.Response(status=404, text="没有这个录制文件")
    return web.FileResponse(path, headers={
        "Content-Disposition": 'attachment; filename="%s"' % name})


async def recording_delete(request):
    """删除一个录制文件（token 校验，POST + JSON {"name": ...}）。"""
    if not check_token(request):
        return web.Response(status=401, text="unauthorized")
    try:
        data = await request.json()
    except Exception:
        data = {}
    name = _safe_media_name(data.get("name", ""))
    if not name:
        return web.json_response({"error": "文件名不对（只要 .mp4）"}, status=400)
    path = os.path.join(_recordings_dir(), name)
    if RECORDER.recording and RECORDER.filename == name:
        return web.json_response({"error": "正在录这个文件，先点停止再删"}, status=400)
    try:
        os.remove(path)
    except FileNotFoundError:
        return web.json_response({"error": "没有这个录制文件"}, status=404)
    except Exception as e:
        return web.json_response({"error": "删除失败: %s" % e}, status=500)
    return web.json_response({"ok": True, "name": name})


async def ink_sessions_list(request):
    """书写痕迹列表 + 当前记录状态（token 校验）。"""
    if not check_token(request):
        return web.Response(status=401, text="unauthorized")
    if INK_TRACKER is None:
        return web.json_response({"sessions": [], "ink": {"type": "ink_state", "running": False, "error": "模块未加载"}})
    sessions = await run_blocking(INK_TRACKER.list_sessions)
    return web.json_response({"sessions": sessions, "ink": INK_TRACKER.status()})


async def ink_session_meta(request):
    """单个书写记录元数据与全量轻量事件索引（token 校验）。"""
    if not check_token(request):
        return web.Response(status=401, text="unauthorized")
    if INK_TRACKER is None:
        return web.json_response({"error": "模块未加载"}, status=503)
    path = INK_TRACKER.path_for(request.query.get("id", ""))
    if not path:
        return web.json_response({"error": "没有这个书写记录"}, status=404)
    try:
        meta = await run_blocking(_ink_mod.read_meta, path)
        return web.json_response(meta)
    except Exception as e:
        return web.json_response({"error": "读取失败: %s" % e}, status=500)


async def ink_session_images(request):
    """按需批量取补丁图片 dataURL（token 校验，POST JSON {id, files:[...]}）。"""
    if not check_token(request):
        return web.Response(status=401, text="unauthorized")
    if INK_TRACKER is None:
        return web.json_response({"error": "模块未加载"}, status=503)
    try:
        data = await request.json()
    except Exception:
        data = {}
    path = INK_TRACKER.path_for((data or {}).get("id"))
    if not path:
        return web.json_response({"error": "没有这个书写记录"}, status=404)
    try:
        imgs = await run_blocking(_ink_mod.read_images_b64, path, (data or {}).get("files") or [], 400)
        return web.json_response({"images": imgs})
    except Exception as e:
        return web.json_response({"error": "读取图片失败: %s" % e}, status=500)


async def ink_export_html(request):
    """导出离线自包含 HTML 书写回放文件（token 校验）。"""
    if not check_token(request):
        return web.Response(status=401, text="unauthorized")
    if INK_TRACKER is None:
        return web.json_response({"error": "模块未加载"}, status=503)
    raw_id = request.query.get("id", "")
    path = INK_TRACKER.path_for(raw_id)
    if not path:
        return web.json_response({"error": "没有这个书写记录"}, status=404)
    try:
        html = await run_blocking(_ink_mod.build_standalone_html, path)
        fname = "ink-%s-replay.html" % (_ink_mod.safe_session_id(raw_id) or "trace")
        return web.Response(text=html, content_type="text/html", charset="utf-8",
                            headers={"Content-Disposition": 'attachment; filename="%s"' % fname})
    except Exception as e:
        return web.json_response({"error": "导出失败: %s" % e}, status=500)


async def ink_session_delete(request):
    """删除一个书写痕迹文件（token 校验，POST JSON {id}）。"""
    if not check_token(request):
        return web.Response(status=401, text="unauthorized")
    if INK_TRACKER is None:
        return web.json_response({"error": "模块未加载"}, status=503)
    try:
        data = await request.json()
    except Exception:
        data = {}
    ok, msg = await run_blocking(INK_TRACKER.delete, (data or {}).get("id"))
    return web.json_response({"ok": ok, "error": msg}, status=200 if ok else 400)


async def sync_list(request):
    """同步清单（token 校验）：电脑端 sync/ 的文件（相对路径/大小/mtime/sha256）。"""
    if not check_token(request):
        return web.Response(status=401, text="unauthorized")
    try:
        items = await run_blocking(_sync_list_files)
    except Exception as e:
        return web.json_response({"error": "读取同步目录失败: %s" % e}, status=500)
    return web.json_response({"dir": _sync_dir(), "files": items,
                              "sync_delete": bool(CONFIG.get("sync_delete", False))})


async def sync_download(request):
    """下载同步目录里的一个文件（token 校验，FileResponse 流式）。"""
    if not check_token(request):
        return web.Response(status=401, text="unauthorized")
    rel = _safe_rel_path(request.query.get("rel", ""))
    if not rel:
        return web.Response(status=400, text="路径不对")
    path = os.path.join(_sync_dir(), *rel.split("/"))
    if not os.path.isfile(path):
        return web.Response(status=404, text="没有这个文件")
    return web.FileResponse(path, headers={
        "Content-Disposition": 'attachment; filename="%s"' % os.path.basename(path)})


async def sync_upload(request):
    """手机上传一个文件到同步目录（token 校验，分块流式写盘，单文件最多 200MB）。
    表单：file=<文件>，rel=<同步目录里的相对路径，如 子目录/笔记.txt>。"""
    if not check_token(request):
        return web.Response(status=401, text="unauthorized")
    try:
        form = await request.post()
    except Exception as e:
        return web.json_response({"error": "上传解析失败: %s" % e}, status=400)
    rel = _safe_rel_path(form.get("rel") or "")
    f = form.get("file")
    if not rel or f is None or not getattr(f, "filename", ""):
        return web.json_response({"error": "需要 rel（相对路径）和 file（文件）"}, status=400)
    dest = os.path.join(_sync_dir(), *rel.split("/"))
    try:
        os.makedirs(os.path.dirname(dest), exist_ok=True)
    except Exception as e:
        return web.json_response({"error": "创建文件夹失败: %s" % e}, status=400)
    total = 0
    try:
        with open(dest, "wb") as fp:
            while True:
                chunk = f.file.read(1024 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > UPLOAD_MAX_BYTES:
                    raise _UploadTooLarge()
                fp.write(chunk)
                await asyncio.sleep(0)
    except _UploadTooLarge:
        try:
            os.remove(dest)
        except Exception:
            pass
        return web.json_response({"error": "文件太大（单文件最多 200MB）"}, status=413)
    except Exception as e:
        return web.json_response({"error": "保存失败: %s" % e}, status=500)
    return web.json_response({"ok": True, "rel": rel, "size": total,
                              "sha256": await run_blocking(_file_sha256, dest)})


async def sync_delete(request):
    """删同步目录里的一个文件（token 校验，POST + JSON {"rel": ..., "confirm": true}）。
    默认配置 sync_delete=False 时拒绝：同步默认只加、不删，除非用户在
    config.json 里打开 sync_delete 并在手机端明确点了删除。"""
    if not check_token(request):
        return web.Response(status=401, text="unauthorized")
    if not CONFIG.get("sync_delete", False):
        return web.json_response(
            {"error": "同步删除未开启：config.json 的 sync_delete 改成 true 才能删"},
            status=403)
    try:
        data = await request.json()
    except Exception:
        data = {}
    if not data.get("confirm"):
        return web.json_response({"error": "删除需要 confirm=true"}, status=400)
    rel = _safe_rel_path(data.get("rel", ""))
    if not rel:
        return web.json_response({"error": "路径不对"}, status=400)
    path = os.path.join(_sync_dir(), *rel.split("/"))
    try:
        os.remove(path)
    except FileNotFoundError:
        return web.json_response({"error": "没有这个文件"}, status=404)
    except Exception as e:
        return web.json_response({"error": "删除失败: %s" % e}, status=500)
    return web.json_response({"ok": True, "rel": rel})


async def quick_apps(request):
    """快捷软件列表（token 校验）：config.json 的 quick_apps，手机端画按钮用。"""
    if not check_token(request):
        return web.Response(status=401, text="unauthorized")
    return web.json_response({"apps": dict(CONFIG.get("quick_apps") or {})})


# ---------- 热更新：手机浏览器上传更新包，电脑端自己替换/重启 ----------

UPDATE_MANIFEST_NAMES = ("update-manifest.json", "manifest.json")


def _sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _runtime_mode():
    return "exe" if FROZEN else "source"


# ---------- 版本号比较（语义化版本；开发版一律不算正式更新） ----------

def _parse_version(raw):
    """把版本号解析成 (数字元组, 是否开发版)；解析不出返回 None。
    接受 "v4.3"、"4.3"、"4.3.0"、"dev-xxxx" 等形式；"4.3" 和 "4.3.0" 视为同一版本。"""
    if raw is None:
        return None
    s = str(raw).strip()
    if not s:
        return None
    if s.lower() == "dev" or s.lower().startswith("dev-"):
        return ((), True)
    if s[:1] in ("v", "V"):
        s = s[1:]
    # 只比数字部分，去掉预发布/构建后缀（-beta、+build 之类）
    s = re.split(r"[-+]", s, maxsplit=1)[0]
    parts = s.split(".")
    if not parts or any(not p.isdigit() for p in parts):
        return None
    return (tuple(int(p) for p in parts), False)


def _compare_versions(a, b):
    """比较两个版本号：1 = a 更新，0 = 相同，-1 = a 更旧。
    解析不出的版本号一律按更旧处理（不敢把它当成更新）。"""
    pa, pb = _parse_version(a), _parse_version(b)
    if pa is None or pb is None:
        return -1
    (na, da), (nb, db) = pa, pb
    if da and not db:
        return -1          # 开发版永远不算比正式版新
    if db and not da:
        return 1           # 正式版比开发版新
    if da and db:
        return 0
    n = max(len(na), len(nb))
    ta = na + (0,) * (n - len(na))
    tb = nb + (0,) * (n - len(nb))
    return (ta > tb) - (ta < tb)


def _version_relation(uploaded, current):
    """上传版本相对当前版本的关系：newer / same / older / dev / invalid。
    dev = 上传的是开发版；invalid = 版本号解析不出。"""
    parsed = _parse_version(uploaded)
    if parsed is None:
        return "invalid"
    if parsed[1]:
        return "dev"
    cmp = _compare_versions(uploaded, current)
    return "newer" if cmp > 0 else ("same" if cmp == 0 else "older")


_VERSION_REJECT_REASONS = {
    "older": "上传的版本比当前版本旧",
    "same": "上传的版本和当前版本相同",
    "dev": "开发版（dev-…）不作为正式更新",
    "invalid": "更新包里的版本号无法识别",
}


def _version_reject_response(uploaded):
    """旧版/同版/dev 版上传被拒绝时统一的返回体（400）。"""
    relation = _version_relation(uploaded, APP_VERSION)
    return web.json_response({
        "error": "%s：当前版本 %s，上传版本 %s；只有比当前版本更新的正式版才能覆盖" % (
            _VERSION_REJECT_REASONS.get(relation, "版本不符合更新要求"),
            APP_VERSION, uploaded),
        "current_version": APP_VERSION,
        "upload_version": str(uploaded),
        "reason": relation,
    }, status=400)


def _read_pending_update():
    path = os.path.join(UPDATES_DIR, "pending.json")
    if not os.path.isfile(path):
        return None
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def _write_pending_update(data):
    os.makedirs(UPDATES_DIR, exist_ok=True)
    tmp = os.path.join(UPDATES_DIR, "pending.json.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(tmp, os.path.join(UPDATES_DIR, "pending.json"))


def _clear_pending_update(keep_payload=False, keep_static=False):
    if not keep_static:
        try:
            shutil.rmtree(os.path.join(UPDATES_DIR, "static"), ignore_errors=True)
        except Exception:
            pass
    names = ["pending.json", "payload.tmp"]
    if not keep_payload:
        names.append("payload.bin")
    for name in names:
        try:
            os.remove(os.path.join(UPDATES_DIR, name))
        except Exception:
            pass


def _cleanup_updates_on_start():
    """启动时清掉上次没被用掉的更新文件（重启脚本已经用完）"""
    try:
        if not os.path.isfile(os.path.join(UPDATES_DIR, "pending.json")):
            shutil.rmtree(os.path.join(UPDATES_DIR, "static"), ignore_errors=True)
            for name in ("payload.bin", "upload-tmp.zip"):
                p = os.path.join(UPDATES_DIR, name)
                if os.path.isfile(p):
                    os.remove(p)
    except Exception:
        pass


def _safe_member(name):
    """拒绝绝对路径 / 目录穿越 / 盘符，返回安全相对路径"""
    name = (name or "").replace("\\", "/")
    if not name or name.startswith("/") or ":" in name.split("/")[0]:
        return None
    parts = [p for p in name.split("/") if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts):
        return None
    return "/".join(parts)


def _zip_read_manifest(zf):
    names = [n for n in zf.namelist() if not n.endswith("/")]
    for want in UPDATE_MANIFEST_NAMES:
        for n in names:
            if n == want or n.endswith("/" + want):
                try:
                    return json.loads(zf.read(n).decode("utf-8-sig"))
                except Exception:
                    return None
    return None


def _zip_find_payload(zf, wanted):
    base = os.path.basename(str(wanted or ""))
    for n in zf.namelist():
        if n.endswith("/"):
            continue
        if os.path.basename(n) == base:
            safe = _safe_member(n)
            if safe:
                return safe
    return None


def _is_writable_dir(path):
    try:
        os.makedirs(path, exist_ok=True)
        probe = os.path.join(path, ".pcm_write_test")
        with open(probe, "w") as f:
            f.write("x")
        os.remove(probe)
        return True
    except Exception:
        return False


async def update_info(request):
    """当前版本 + 待应用更新（token 校验）"""
    if not check_token(request):
        return web.Response(status=401, text="unauthorized")
    pending = _read_pending_update()
    if pending:
        pending = {k: pending.get(k) for k in
                   ("version", "file", "sha256", "size", "notes", "uploaded_at",
                    "has_payload", "static_files")}
        # 待应用版本的相对关系：前端据此显示“可更新 / 已是最新 / 已拒绝”
        relation = _version_relation(pending.get("version"), APP_VERSION)
        pending["relation"] = relation
        pending["is_newer"] = relation == "newer"
    return web.json_response({
        "version": APP_VERSION,
        "mode": _runtime_mode(),
        "exe": os.path.abspath(sys.executable) if FROZEN else os.path.abspath(__file__),
        "can_update": _is_writable_dir(BASE_DIR),
        "pending": pending,
    })


async def upload_update(request):
    """接收更新包（zip：update-manifest.json + exe/py，可选 static/）"""
    if not check_token(request):
        return web.Response(status=401, text="unauthorized")
    try:
        form = await request.post()
    except Exception as e:
        return web.json_response({"error": "上传解析失败: %s" % e}, status=400)
    f = form.get("file")
    if f is None or not getattr(f, "filename", ""):
        return web.json_response({"error": "没有收到更新包"}, status=400)
    os.makedirs(UPDATES_DIR, exist_ok=True)
    tmp_zip = os.path.join(UPDATES_DIR, "upload-tmp.zip")
    # 分块流式读/写：更新包不再整块进内存，边读边写边累计大小。
    total = 0
    first_chunk = None
    try:
        with open(tmp_zip, "wb") as fp:
            while True:
                chunk = f.file.read(1024 * 1024)
                if not chunk:
                    break
                if first_chunk is None:
                    first_chunk = chunk
                total += len(chunk)
                if total > UPDATE_MAX_BYTES:
                    raise _UploadTooLarge()
                fp.write(chunk)
                await asyncio.sleep(0)
    except _UploadTooLarge:
        try:
            os.remove(tmp_zip)
        except Exception:
            pass
        return web.json_response({"error": "更新包太大（最大 %d MB）" % (UPDATE_MAX_BYTES // 1048576)},
                                 status=413)
    except Exception as e:
        return web.json_response({"error": "读取上传内容失败: %s" % e}, status=400)
    if not total:
        return web.json_response({"error": "更新包是空的"}, status=400)
    if not (first_chunk or b"").startswith(b"PK"):
        return web.json_response({"error": "更新包必须是 zip 文件（从 Releases 下载的 zip）"}, status=400)

    # Actions 产物 phone-pc-monitor-windows.zip 里还包着一层
    # phone-pc-monitor-win.zip，manifest 在内层 zip 里：先在外层找，
    # 找不到就往内层一层 zip 里找（只处理一层嵌套）。
    zip_path = tmp_zip
    inner_zip = None
    try:
        with zipfile.ZipFile(tmp_zip) as zf:
            if _zip_read_manifest(zf) is None:
                nested = [n for n in zf.namelist()
                          if not n.endswith("/") and n.lower().endswith(".zip")]
                pick = None
                for n in nested:
                    if os.path.basename(n) == "phone-pc-monitor-win.zip":
                        pick = n
                        break
                if pick is None and len(nested) == 1:
                    pick = nested[0]
                if pick:
                    inner_zip = os.path.join(UPDATES_DIR, "upload-inner.zip")
                    with zf.open(pick) as src, open(inner_zip, "wb") as dst:
                        shutil.copyfileobj(src, dst, 1024 * 1024)
                    zip_path = inner_zip
                    log.info("更新包是嵌套 zip，使用内层：%s", pick)
    except zipfile.BadZipFile:
        try:
            os.remove(tmp_zip)
        except Exception:
            pass
        return web.json_response({"error": "zip 文件损坏"}, status=400)

    try:
        with zipfile.ZipFile(zip_path) as zf:
            manifest = _zip_read_manifest(zf)
            if not isinstance(manifest, dict) or not manifest.get("version"):
                return web.json_response(
                    {"error": "更新包里找不到 update-manifest.json：请上传 phone-pc-monitor-win.zip"
                              "（Releases 里那个）；如果下载的是 GitHub Actions 产物"
                              " phone-pc-monitor-windows.zip，请先解压，再传里面那个"
                              " phone-pc-monitor-win.zip"}, status=400)
            version = str(manifest.get("version"))[:64]
            # 版本守门：只有比当前版本更新的正式版才能上传；旧版/同版/dev 版
            # 直接拒绝，并且在拒绝之前不碰已有的待应用更新（不覆盖、不清空）。
            if _version_relation(version, APP_VERSION) != "newer":
                return _version_reject_response(version)
            wanted = str(manifest.get("file") or "")
            payload_name = _zip_find_payload(zf, wanted) if wanted else None
            if wanted and not payload_name:
                return web.json_response(
                    {"error": "更新包里找不到清单指定的文件：%s" % wanted}, status=400)
            payload_ext = os.path.splitext(payload_name)[1].lower() if payload_name else ""
            if payload_name and payload_ext not in UPDATE_PAYLOAD_EXTS:
                return web.json_response({"error": "更新包里的程序文件类型不支持：%s" % payload_ext},
                                         status=400)
            if payload_name and _runtime_mode() == "exe" and payload_ext != ".exe":
                return web.json_response(
                    {"error": "当前是 exe 版，请上传包含 phone-pc-monitor.exe 的更新包"}, status=400)
            if payload_name and _runtime_mode() == "source" and payload_ext != ".py":
                return web.json_response(
                    {"error": "当前是源码版，请上传包含 monitor-lan.py 的更新包"}, status=400)

            _clear_pending_update()
            payload_size = 0
            has_payload = False
            if payload_name:
                out = os.path.join(UPDATES_DIR, "payload.bin")
                with zf.open(payload_name) as src, open(out, "wb") as dst:
                    while True:
                        chunk = src.read(1024 * 1024)
                        if not chunk:
                            break
                        dst.write(chunk)
                        payload_size += len(chunk)
                has_payload = True
                log.info("更新包已接收：%s → payload.bin（%.1f MB）", payload_name, payload_size / 1048576)

            # 静态页面（有就热替换，不用改 exe）
            static_files = []
            for n in zf.namelist():
                if n.endswith("/") or not n.startswith("static/"):
                    continue
                rel = _safe_member(n[len("static/"):])
                if not rel or os.path.splitext(rel)[1].lower() not in UPDATE_STATIC_EXTS:
                    continue
                dst = os.path.join(UPDATES_DIR, "static", rel)
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                with zf.open(n) as src, open(dst, "wb") as out:
                    while True:
                        chunk = src.read(1024 * 1024)
                        if not chunk:
                            break
                        out.write(chunk)
                static_files.append(rel)

            digest = _sha256_file(os.path.join(UPDATES_DIR, "payload.bin")) if has_payload else ""
            want_hash = str(manifest.get("sha256") or "").strip().lower()
            if has_payload and want_hash and digest != want_hash:
                _clear_pending_update()
                return web.json_response(
                    {"error": "更新包校验失败：sha256 不一致（文件可能下载不完整）", "expect": want_hash,
                     "actual": digest}, status=400)

            info = {
                "version": version,
                "notes": str(manifest.get("notes") or "")[:500],
                "file": payload_name or "",
                "sha256": digest or want_hash,
                "size": payload_size,
                "has_payload": has_payload,
                "static_files": static_files,
                "uploaded_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            }
            _write_pending_update(info)
            log.info("更新包已就绪：版本 %s（程序 %s，静态文件 %d 个）",
                     version, has_payload, len(static_files))
            return web.json_response({"ok": True, "pending": info, "current_version": APP_VERSION})
    except zipfile.BadZipFile:
        return web.json_response({"error": "zip 文件损坏"}, status=400)
    except Exception as e:
        log.error("处理更新包失败: %s", e)
        return web.json_response({"error": "处理更新包失败: %s" % e}, status=500)
    finally:
        for _p in (tmp_zip, inner_zip):
            if not _p:
                continue
            try:
                os.remove(_p)
            except Exception:
                pass


def _restart_after_update():
    """响应发出后重启：exe 用 PowerShell 等本进程退出再替换（备份/校验/回滚）；源码版直接重载"""
    if FROZEN:
        target = os.path.abspath(sys.executable)
        payload = os.path.join(UPDATES_DIR, "payload.bin")
        backup = os.path.join(os.path.dirname(target), "phone-pc-monitor.old.exe")
        log_path = os.path.join(UPDATES_DIR, "apply-update.log")
        ps1 = os.path.join(UPDATES_DIR, "apply-update.ps1")
        port = int(CONFIG.get("port", 8000))
        contents = """$ErrorActionPreference = 'SilentlyContinue'
$logPath = '%s'
function Log($m) { Add-Content -LiteralPath $logPath -Value ((Get-Date -Format o) + ' ' + $m) }
$pidToWait = %d
$target = '%s'
$payload = '%s'
$backup = '%s'
$port = %d
$updatesDir = Split-Path -Parent $logPath
$staticSrc = Join-Path $updatesDir 'static'
$baseDir = Split-Path -Parent $target
Log ('update start; waiting pid ' + $pidToWait)
for ($i = 0; $i -lt 240; $i++) {
  if (-not (Get-Process -Id $pidToWait -ErrorAction SilentlyContinue)) { break }
  Start-Sleep -Milliseconds 500
}
Log 'old process gone'
Get-Process | Where-Object { $_.Path -eq $target } | Stop-Process -Force -ErrorAction SilentlyContinue
Start-Sleep -Milliseconds 500
if (Test-Path -LiteralPath $target) {
  for ($i = 0; $i -lt 5; $i++) {
    try { Copy-Item -LiteralPath $target -Destination $backup -Force -ErrorAction Stop; break }
    catch { Start-Sleep -Seconds 1 }
  }
  Log 'backup done'
}
$want = (Get-FileHash -LiteralPath $payload -Algorithm SHA256).Hash.ToLower()
$ok = $false
for ($i = 0; $i -lt 20; $i++) {
  try {
    Copy-Item -LiteralPath $payload -Destination $target -Force -ErrorAction Stop
    $got = (Get-FileHash -LiteralPath $target -Algorithm SHA256).Hash.ToLower()
    if ($got -eq $want) { $ok = $true; break }
    Log 'hash mismatch after copy'
  } catch { }
  Start-Sleep -Seconds 1
}
if (-not $ok) {
  Log 'copy/verify failed; rollback'
  if (Test-Path -LiteralPath $backup) { Copy-Item -LiteralPath $backup -Destination $target -Force }
  Start-Process -FilePath $target -WorkingDirectory (Split-Path -Parent $target)
  Remove-Item -LiteralPath $PSCommandPath -Force -ErrorAction SilentlyContinue
  exit 1
}
if (Test-Path -LiteralPath $staticSrc) {
  try {
    New-Item -ItemType Directory -Force -Path (Join-Path $baseDir 'static') | Out-Null
    Copy-Item -Path (Join-Path $staticSrc '*') -Destination (Join-Path $baseDir 'static') -Recurse -Force -ErrorAction Stop
    Log 'static files copied'
  } catch { Log ('static copy failed: ' + $_.Exception.Message) }
  Remove-Item -LiteralPath $staticSrc -Recurse -Force -ErrorAction SilentlyContinue
} else {
  # 更新包不含页面文件：把旧的热更新页面覆盖删掉，让新 exe 内置的新版页面生效
  $staleIndex = Join-Path (Join-Path $baseDir 'static') 'index.html'
  if (Test-Path -LiteralPath $staleIndex) {
    Remove-Item -LiteralPath $staleIndex -Force -ErrorAction SilentlyContinue
    Log 'update has no static files; removed stale static/index.html override'
  }
}
Log 'copied and verified; starting new version'
$env:_PYI_APPLICATION_HOME_DIR = $null
$env:_PYI_PARENT_PROCESS_LEVEL = $null
$env:_MEIPASS2 = $null
Start-Process -FilePath $target -WorkingDirectory (Split-Path -Parent $target)
$up = $false
for ($i = 0; $i -lt 60; $i++) {
  Start-Sleep -Milliseconds 500
  try {
    $c = New-Object System.Net.Sockets.TcpClient
    $c.Connect('127.0.0.1', $port)
    if ($c.Connected) { $up = $true; $c.Close(); break }
    $c.Close()
  } catch { }
}
if (-not $up) {
  Log 'new version did not listen; rollback'
  Get-Process | Where-Object { $_.Path -eq $target } | Stop-Process -Force -ErrorAction SilentlyContinue
  Start-Sleep -Seconds 1
  if (Test-Path -LiteralPath $backup) { Copy-Item -LiteralPath $backup -Destination $target -Force }
  Start-Process -FilePath $target -WorkingDirectory (Split-Path -Parent $target)
  Log 'rollback done'
} else {
  Log 'update success'
}
Remove-Item -LiteralPath $PSCommandPath -Force -ErrorAction SilentlyContinue
""" % (log_path.replace("'", "''"), os.getpid(), target.replace("'", "''"),
       payload.replace("'", "''"), backup.replace("'", "''"), port)
        with open(ps1, "w", encoding="utf-8-sig") as f:
            f.write(contents)
        flags = 0x08000000 if sys.platform == "win32" else 0
        log.info("热更新：等待进程退出后替换 %s（有备份回滚，日志 %s）", target, log_path)
        subprocess.Popen(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
                          "-WindowStyle", "Hidden", "-File", ps1],
                         creationflags=flags, close_fds=True,
                         env=clean_pyinstaller_env())
        time.sleep(0.5)
        log.info("热更新：退出旧进程，交给更新脚本替换文件")
        os._exit(42 if os.environ.get("PCM_GUARDIAN") == "1" else 0)
    else:
        log.info("热更新：重新加载源码")
        time.sleep(0.2)
        os.execv(sys.executable, [sys.executable, os.path.abspath(__file__)] + sys.argv[1:])


async def apply_update(request):
    """应用已上传的更新包（先热替换页面；有程序文件则重启）"""
    if not check_token(request):
        return web.Response(status=401, text="unauthorized")
    pending = _read_pending_update()
    if not pending:
        return web.json_response({"error": "没有待应用的更新包，请先上传"}, status=400)
    # 应用前再验一次版本：待应用记录可能是修复前上传的旧版/同版，
    # 绝不能让它覆盖当前版本；拒绝时清掉这条无效记录。
    if _version_relation(pending.get("version"), APP_VERSION) != "newer":
        _clear_pending_update()
        return _version_reject_response(pending.get("version"))

    applied_static = []
    defer_static = False
    static_root = os.path.join(UPDATES_DIR, "static")
    if pending.get("has_payload") and FROZEN and not (os.environ.get("PCM_NO_RESTART") == "1"):
        # exe 升级：先别动正在运行的页面文件，等更新脚本在退出后一起拷贝
        defer_static = bool(pending.get("static_files"))
        if defer_static:
            log.info("热更新：页面文件将在重启后应用（%d 个）", len(pending["static_files"]))
    else:
        for rel in pending.get("static_files") or []:
            src = os.path.join(static_root, rel)
            if not os.path.isfile(src):
                continue
            dst = os.path.join(STATIC_OVERRIDE_DIR, rel)
            try:
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                shutil.copyfile(src, dst)
                applied_static.append(rel)
            except Exception as e:
                log.error("热更新页面文件失败 %s: %s", rel, e)
        if applied_static:
            log.info("热更新：页面文件已替换 %s", applied_static)

    restart = False
    keep_payload = False
    if pending.get("has_payload") and not (pending.get("static_files") or []):
        log.info("更新包未包含页面文件，更新启动后将改用新版 exe 内置页面（旧页面覆盖会被移除）")
    if pending.get("has_payload"):
        payload = os.path.join(UPDATES_DIR, "payload.bin")
        if not os.path.isfile(payload):
            return web.json_response({"error": "更新文件丢失，请重新上传"}, status=400)
        digest = _sha256_file(payload)
        if pending.get("sha256") and digest != pending["sha256"]:
            return web.json_response({"error": "校验失败：更新文件被改动，请重新上传"}, status=400)
        if not (os.environ.get("PCM_NO_RESTART") == "1"):
            if FROZEN:
                if not _is_writable_dir(os.path.dirname(os.path.abspath(sys.executable))):
                    return web.json_response(
                        {"error": "程序目录没有写权限，无法自动替换；请把程序放到可写目录或用管理员运行"},
                        status=400)
                keep_payload = True     # 重启脚本要等进程退出后再用这个文件
            else:
                # 源码模式：先就地替换当前脚本，再重启进程
                try:
                    shutil.copyfile(payload, os.path.abspath(__file__))
                except Exception as e:
                    return web.json_response({"error": "替换源码失败: %s" % e}, status=500)
            restart = True
            asyncio.get_running_loop().call_later(0.8, _restart_after_update)
            log.info("热更新：版本 %s 即将重启生效", pending.get("version"))
        else:
            log.warning("PCM_NO_RESTART=1：只做校验，不真正重启")
    elif not applied_static:
        return web.json_response({"error": "更新包里没有可应用的内容"}, status=400)

    _clear_pending_update(keep_payload=keep_payload, keep_static=defer_static)
    return web.json_response({
        "ok": True,
        "version": pending.get("version"),
        "static": applied_static,
        "restart": restart,
        "message": ("正在重启并应用更新，几秒后手机会自动重连" if restart else "页面已更新，刷新即可"),
    })


async def discard_update(request):
    if not check_token(request):
        return web.Response(status=401, text="unauthorized")
    _clear_pending_update()
    return web.json_response({"ok": True})


_instance_mutex = None


def acquire_single_instance():
    """Windows 下用命名互斥量判断是否已有实例；重复启动静默退出，不弹任何窗"""
    global _instance_mutex
    if sys.platform != "win32":
        return True
    try:
        import ctypes
        kernel32 = ctypes.windll.kernel32
        _instance_mutex = kernel32.CreateMutexW(None, False, "PhonePCMonitor_SingleInstance")
        if kernel32.GetLastError() == 183:      # ERROR_ALREADY_EXISTS
            log.warning("检测到已有实例在运行，本次启动直接退出（不弹窗）")
            return False
    except Exception as e:
        log.warning("单实例检测失败（忽略）: %s", e)
    return True


def _mutex_exists():
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        kernel32 = ctypes.windll.kernel32
        h = kernel32.OpenMutexW(0x00100000, False, "PhonePCMonitor_SingleInstance")
        if h:
            kernel32.CloseHandle(h)
            return True
    except Exception:
        pass
    return False


def _guardian_logger():
    logg = logging.getLogger("guardian")
    if logg.handlers:
        return logg
    logg.setLevel(logging.INFO)
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s")
    try:
        if os.path.exists(GUARDIAN_LOG) and os.path.getsize(GUARDIAN_LOG) > 2 * 1024 * 1024:
            try:
                os.replace(GUARDIAN_LOG, GUARDIAN_LOG + ".1")
            except Exception:
                pass
        h = logging.FileHandler(GUARDIAN_LOG, encoding="utf-8")
    except Exception:
        h = logging.StreamHandler()
    h.setFormatter(fmt)
    logg.addHandler(h)
    return logg


def _heartbeat_alive(pid):
    """主程序是否还在正常打心跳（防卡死）"""
    try:
        with open(HEARTBEAT_FILE, encoding="utf-8") as f:
            data = json.load(f)
        if int(data.get("pid", -1)) != pid:
            return True     # 文件可能还是旧的，先不杀
        return (time.time() - float(data.get("ts", 0))) < 180
    except Exception:
        return True


def run_guardian(argv):
    """保底进程：守护主程序；崩溃/卡死自动拉起；更新退出时不干扰替换并让更新脚本接管"""
    g = _guardian_logger()
    current = {"proc": None}

    def _stop(signum, frame):
        g.info("收到退出信号 %s，正在结束主程序", signum)
        try:
            if current["proc"] is not None and current["proc"].poll() is None:
                current["proc"].terminate()
        except Exception:
            pass
        os._exit(0)

    try:
        import signal as _signal
        for _sig in (_signal.SIGINT, _signal.SIGTERM):
            try:
                _signal.signal(_sig, _stop)
            except Exception:
                pass
    except Exception:
        pass
    if _mutex_exists():
        g.info("已有实例在运行，守护进程退出（不弹窗）")
        return 0
    env = clean_pyinstaller_env(dict(os.environ, PCM_GUARDIAN="1"))
    if FROZEN:
        base = [sys.executable]
    else:
        base = [sys.executable, os.path.abspath(__file__)]
    extra = [a for a in argv if a not in ("--run", "--no-guardian")]
    cmd = base + ["--run"] + extra
    restarts = []
    g.info("守护进程启动，准备拉起主程序: %s", " ".join(cmd[:3]))
    while True:
        try:
            child = subprocess.Popen(cmd, cwd=BASE_DIR, env=env)
        except Exception as e:
            g.error("拉起主程序失败: %s", e)
            old_exe = os.path.join(BASE_DIR, "phone-pc-monitor.old.exe")
            if os.path.isfile(old_exe):
                g.warning("尝试用旧版本 %s 启动", old_exe)
                try:
                    subprocess.Popen([old_exe], cwd=BASE_DIR, env=clean_pyinstaller_env())
                    return 0
                except Exception as e2:
                    g.error("旧版本启动也失败: %s", e2)
            return 1
        current["proc"] = child
        g.info("主程序已启动，pid=%s", child.pid)
        rc = None
        while True:
            rc = child.poll()
            if rc is not None:
                break
            if not _heartbeat_alive(child.pid):
                g.error("主程序超过 180 秒无心跳，判定卡死，强制重启")
                try:
                    child.kill()
                except Exception:
                    pass
                rc = -9
                break
            time.sleep(2)
        if rc == 0:
            g.info("主程序正常退出，守护进程结束")
            return 0
        if rc == 42:
            g.info("主程序因热更新退出（code 42），守护进程退出并交由更新脚本替换文件")
            return 0
        now = time.time()
        restarts = [t for t in restarts if now - t < 600]
        g.warning("主程序异常退出 code=%s（近 10 分钟第 %d 次）", rc, len(restarts) + 1)
        if len(restarts) >= 5:
            g.error("10 分钟内崩溃超过 5 次，可能新版本有问题")
            old_exe = os.path.join(BASE_DIR, "phone-pc-monitor.old.exe")
            if os.path.isfile(old_exe):
                g.warning("尝试用旧版本 %s 启动", old_exe)
                try:
                    subprocess.Popen([old_exe], cwd=BASE_DIR, env=clean_pyinstaller_env())
                    return 0
                except Exception as e:
                    g.error("旧版本启动失败: %s", e)
            g.error("放弃重启，请查看 monitor-lan.log 和 guardian.log")
            return 1
        restarts.append(now)
        time.sleep(min(2 * len(restarts), 12))


async def heartbeat_loop():
    while True:
        try:
            tmp = HEARTBEAT_FILE + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"pid": os.getpid(), "ts": time.time()}, f)
            os.replace(tmp, HEARTBEAT_FILE)
        except Exception:
            pass
        await asyncio.sleep(10)


def run_camera_probe_cli():
    """--probe：写一份人可读的检测报告到程序目录，方便离线排查"""
    report = camera_probe()
    lines = ["手机监控电脑 · 摄像头检测", "时间: " + time.strftime("%Y-%m-%d %H:%M:%S")]
    lines.append("系统: %s   OpenCV: %s" % (report.get("platform"), report.get("cv2") or "不可用"))
    if report.get("error"):
        lines.append("错误: " + str(report["error"]))
    pr = report.get("privacy")
    if pr:
        lines.append("相机隐私设置: %s" % json.dumps(pr, ensure_ascii=False))
    lines.append("")
    lines.append("检测过程:")
    for r in report.get("results", []):
        lines.append("  编号 %s / 后端 %s: opened=%s read=%s %s" % (
            r.get("index"), r.get("backend"), r.get("opened"), r.get("read"),
            r.get("error") or ""))
    lines.append("")
    lines.append("结论: " + (report.get("hint") or "未知"))
    text = "\n".join(lines) + "\n"
    path = os.path.join(BASE_DIR, "摄像头检测.txt")
    try:
        with open(path, "w", encoding="utf-8-sig") as f:
            f.write(text)
        log.info("摄像头检测报告已写入 %s", path)
    except Exception as e:
        log.error("写入摄像头检测报告失败: %s", e)
    try:
        print(text)
    except Exception:
        pass


# ---------- 手机 → 电脑 文件上传 ----------

def _default_upload_dir():
    cfg = str(CONFIG.get("upload_dir") or "").strip()
    if cfg:
        p = os.path.abspath(os.path.expanduser(cfg))
        if os.path.isdir(p):
            return p
    home = os.path.expanduser("~")
    for name in ("Downloads", "Desktop", "Documents", "Pictures"):
        p = os.path.join(home, name)
        if os.path.isdir(p):
            return p
    return BASE_DIR


def _upload_dirs():
    home = os.path.expanduser("~")
    dirs = []
    for label, folder in (("下载", "Downloads"), ("桌面", "Desktop"),
                          ("文档", "Documents"), ("图片", "Pictures")):
        p = os.path.join(home, folder)
        dirs.append({"label": label, "path": p, "exists": os.path.isdir(p)})
    dirs.append({"label": "程序目录", "path": BASE_DIR, "exists": True})
    return dirs, _default_upload_dir()


def _safe_upload_name(filename):
    try:
        from urllib.parse import unquote
        filename = unquote(str(filename or ""))
    except Exception:
        pass
    name = os.path.basename(str(filename or "").replace("\\", "/"))
    name = "".join(ch for ch in name if ch not in '<>:"|?*' and ord(ch) >= 32).strip().strip(".")
    if not name:
        name = "upload.bin"
    reserved = {"CON", "PRN", "AUX", "NUL"} | {"COM%d" % i for i in range(1, 10)} | \
               {"LPT%d" % i for i in range(1, 10)}
    stem = os.path.splitext(name)[0].upper()
    if stem in reserved:
        name = "_" + name
    return name[:180]


async def upload_dirs(request):
    """返回可选的电脑文件夹（手机上传目标）"""
    if not check_token(request):
        return web.Response(status=401, text="unauthorized")
    dirs, default = _upload_dirs()
    return web.json_response({"dirs": dirs, "default": default,
                              "max_mb": UPLOAD_MAX_BYTES // 1048576})


async def upload_file(request):
    """手机上传文件到电脑指定文件夹（token 校验，单次最多 200MB / 20 个文件）"""
    if not check_token(request):
        return web.Response(status=401, text="unauthorized")
    try:
        form = await request.post()
    except Exception as e:
        return web.json_response({"error": "上传解析失败: %s" % e}, status=400)
    dest = str(form.get("dir") or "").strip()
    if not dest:
        dest = _default_upload_dir()
    dest = os.path.abspath(os.path.expanduser(dest))
    if not os.path.isdir(dest):
        return web.json_response({"error": "目标文件夹不存在：%s" % dest}, status=400)
    if not os.access(dest, os.W_OK):
        return web.json_response({"error": "目标文件夹没有写权限：%s" % dest}, status=400)
    files = form.getall("file", [])
    if not files:
        return web.json_response({"error": "没有收到文件"}, status=400)
    if len(files) > UPLOAD_MAX_FILES:
        return web.json_response({"error": "一次最多上传 %d 个文件" % UPLOAD_MAX_FILES}, status=400)
    saved = []
    total = 0
    try:
        for f in files:
            name = _safe_upload_name(getattr(f, "filename", "upload.bin"))
            stem, ext = os.path.splitext(name)
            path = os.path.join(dest, name)
            n = 1
            while os.path.exists(path):
                path = os.path.join(dest, "%s-%d%s" % (stem, n, ext))
                n += 1
            # 分块流式读/写：单个文件不再整块进内存，累计总量超限就删掉
            # 当前这个没写完的文件并返回 413（之前已存好的文件保留）。
            size = 0
            try:
                with open(path, "wb") as fp:
                    while True:
                        chunk = f.file.read(1024 * 1024)
                        if not chunk:
                            break
                        size += len(chunk)
                        total += len(chunk)
                        if total > UPLOAD_MAX_BYTES:
                            raise _UploadTooLarge()
                        fp.write(chunk)
                        await asyncio.sleep(0)
            except _UploadTooLarge:
                try:
                    os.remove(path)
                except Exception:
                    pass
                return web.json_response({"error": "文件太大（单次最多 %dMB）" % (UPLOAD_MAX_BYTES // 1048576)},
                                         status=413)
            saved.append({"name": os.path.basename(path), "size": size, "path": path})
            log.info("收到手机上传文件: %s（%.1f KB）", path, size / 1024)
    except Exception as e:
        log.error("保存上传文件失败: %s", e)
        return web.json_response({"error": "保存失败: %s" % e}, status=500)
    return web.json_response({"ok": True, "dir": dest, "saved": saved})


def _upload_folder_and_name(dest, name, sub):
    """解析上传目标：dest/子目录/文件名。返回 (folder, safe_name, resolved_name, final, part)"""
    safe = _safe_upload_name(name)
    folder = dest
    if sub:
        rel = _safe_rel_path(sub)
        if not rel:
            raise ValueError("子文件夹路径不合法")
        folder = os.path.join(dest, *rel.split("/"))
        base = os.path.abspath(dest)
        if not (os.path.abspath(folder) == base or
                os.path.abspath(folder).startswith(base + os.sep)):
            raise ValueError("子文件夹越界")
    if not os.path.isdir(folder):
        os.makedirs(folder, exist_ok=True)
    stem, ext = os.path.splitext(safe)
    for n in range(0, 2000):
        cand = safe if n == 0 else "%s-%d%s" % (stem, n, ext)
        final = os.path.join(folder, cand)
        part = os.path.join(folder, "." + cand + ".part")
        if os.path.exists(part) or not os.path.exists(final):
            return folder, safe, cand, final, part
    raise ValueError("目标重名太多")


async def upload_status(request):
    """查询某文件已上传的字节数（用于断点续传）"""
    if not check_token(request):
        return web.Response(status=401, text="unauthorized")
    dest = str(request.query.get("dir") or "").strip() or _default_upload_dir()
    dest = os.path.abspath(os.path.expanduser(dest))
    if not os.path.isdir(dest):
        return web.json_response({"ok": False, "error": "目标文件夹不存在：%s" % dest}, status=400)
    try:
        _folder, _safe, cand, _final, part = _upload_folder_and_name(
            dest, request.query.get("name", ""), request.query.get("sub", ""))
    except ValueError as e:
        return web.json_response({"ok": False, "error": str(e)}, status=400)
    offset = os.path.getsize(part) if os.path.isfile(part) else 0
    return web.json_response({"ok": True, "name": cand, "offset": offset,
                              "dir": dest, "max_bytes": UPLOAD_CHUNK_MAX_BYTES})


async def upload_chunk(request):
    """断点续传分块上传：POST 原始字节，query: dir,name,sub,offset,total。
    offset 必须等于服务器已有 .part 大小，否则返回 409 + 当前 offset，客户端重新对齐后续传。"""
    if not check_token(request):
        return web.Response(status=401, text="unauthorized")
    dest = str(request.query.get("dir") or "").strip() or _default_upload_dir()
    dest = os.path.abspath(os.path.expanduser(dest))
    if not os.path.isdir(dest):
        return web.json_response({"ok": False, "error": "目标文件夹不存在：%s" % dest}, status=400)
    if not os.access(dest, os.W_OK):
        return web.json_response({"ok": False, "error": "目标文件夹没有写权限"}, status=400)
    try:
        offset = int(request.query.get("offset", "0"))
        total = int(request.query.get("total", "0"))
    except Exception:
        return web.json_response({"ok": False, "error": "offset/total 不是整数"}, status=400)
    if total < 0 or total > UPLOAD_CHUNK_MAX_BYTES:
        return web.json_response({"ok": False, "error": "文件太大（上限 %dMB）" % (UPLOAD_CHUNK_MAX_BYTES // 1048576)},
                                 status=413)
    try:
        _folder, _safe, cand, final, part = _upload_folder_and_name(
            dest, request.query.get("name", ""), request.query.get("sub", ""))
    except ValueError as e:
        return web.json_response({"ok": False, "error": str(e)}, status=400)
    cur = os.path.getsize(part) if os.path.isfile(part) else 0
    if offset != cur:
        return web.json_response({"ok": False, "error": "offset mismatch", "offset": cur}, status=409)
    if offset > total:
        return web.json_response({"ok": False, "error": "offset 超过 total", "offset": cur}, status=400)
    cl = request.content_length
    if cl is None:
        cl = 0
    if offset + cl > total:
        return web.json_response({"ok": False, "error": "分块超过 total", "offset": cur}, status=400)
    try:
        mode = "r+b" if os.path.isfile(part) else "wb"
        with open(part, mode) as fp:
            fp.seek(offset)
            fp.truncate(offset)
            written = 0
            if cl > 0:
                async for block in request.content.iter_chunked(256 * 1024):
                    if not block:
                        break
                    fp.write(block)
                    written += len(block)
                    if written > cl:
                        raise ValueError("分块大小与 Content-Length 不符")
                    await asyncio.sleep(0)
            fp.flush()
            os.fsync(fp.fileno())
        newsize = os.path.getsize(part)
        if newsize > total:
            return web.json_response({"ok": False, "error": "上传数据超过 total", "offset": 0}, status=400)
        done = newsize >= total
        if done:
            try:
                os.replace(part, final)
            except Exception as e:
                return web.json_response({"ok": False, "error": "保存失败: %s" % e}, status=500)
            log.info("手机分块上传完成: %s（%.1f MB）", final, newsize / 1048576.0)
        return web.json_response({"ok": True, "name": cand, "offset": newsize,
                                  "done": done, "path": final})
    except Exception as e:
        log.error("分块保存失败: %s", e)
        return web.json_response({"ok": False, "error": "保存失败: %s" % e}, status=500)


async def upload_cancel(request):
    """取消上传并删除服务端 .part 残留文件（前端「取消」按钮调用；「暂停」不调用以保留断点）。"""
    if not check_token(request):
        return web.json_response({"ok": False, "error": "unauthorized"}, status=401)
    params = dict(request.query)
    if request.method == "POST":
        try:
            if request.content_type and "form" in request.content_type:
                _form = await request.post()
                for _k, _v in _form.items():
                    params.setdefault(_k, str(_v))
        except Exception:
            pass
    dest = str(params.get("dir") or "").strip() or _default_upload_dir()
    dest = os.path.abspath(os.path.expanduser(dest))
    if not os.path.isdir(dest):
        return web.json_response({"ok": False, "error": "目标文件夹不存在"}, status=400)
    try:
        _folder, _safe, _cand, _final, part = _upload_folder_and_name(
            dest, params.get("name", ""), params.get("sub", ""))
    except ValueError as e:
        return web.json_response({"ok": False, "error": str(e)}, status=400)
    base = os.path.abspath(dest)
    pabs = os.path.abspath(part)
    if not pabs.startswith(base + os.sep):
        return web.json_response({"ok": False, "error": "路径越界"}, status=400)
    removed = False
    if os.path.isfile(pabs) and not os.path.islink(pabs):
        try:
            os.remove(pabs)
            removed = True
        except Exception as e:
            return web.json_response({"ok": False, "error": "删除失败: %s" % e}, status=500)
    return web.json_response({"ok": True, "removed": removed})


async def folder_download(request):
    """整文件夹打包 zip 流式下载（保留空目录、跳过符号链接、响应后自动清理临时 zip）。"""
    if not check_token(request):
        return web.json_response({"ok": False, "error": "unauthorized"}, status=401)
    path = os.path.abspath(os.path.expanduser(str(request.query.get("path") or "")))
    if not path or not os.path.isdir(path):
        return web.json_response({"ok": False, "error": "目录不存在"}, status=404)
    zip_name = (os.path.basename(path.rstrip(os.sep)) or "folder") + ".zip"
    fd, tmp_zip = __import__("tempfile").mkstemp(suffix=".zip", prefix="pcm_zip_")
    os.close(fd)
    try:
        n_files, _sz = await run_blocking(_make_folder_zip, path, tmp_zip)
    except ValueError as e:
        try:
            os.remove(tmp_zip)
        except Exception:
            pass
        return web.json_response({"ok": False, "error": str(e)}, status=400)
    except Exception as e:
        try:
            os.remove(tmp_zip)
        except Exception:
            pass
        return web.json_response({"ok": False, "error": "打包失败: %s" % e}, status=500)
    log.info("整文件夹打包下载: %s（%d 个文件）", path, n_files)
    try:
        from aiohttp.web import BackgroundTask
        bg = BackgroundTask(lambda: os.path.exists(tmp_zip) and os.remove(tmp_zip))
    except Exception:
        bg = None
    headers = {
        "Content-Disposition": "attachment; filename*=UTF-8''" + quote(zip_name),
        "X-File-Count": str(n_files),
    }
    try:
        return web.FileResponse(tmp_zip, headers=headers, background=bg)
    except TypeError:
        # 兼容老版本 aiohttp 不支持 background 参数的情况：读入响应后延迟删除
        with open(tmp_zip, "rb") as _f:
            body = _f.read()
        try:
            os.remove(tmp_zip)
        except Exception:
            pass
        headers["Content-Type"] = "application/zip"
        return web.Response(body=body, headers=headers)


async def diag_report(request):
    """一键诊断报告导出（工-9）：依赖/网络/中转/端口状态 + 脱敏日志尾部，纯文本可下载可粘贴。"""
    if not check_token(request):
        return web.Response(status=401, text="unauthorized")
    try:
        text = await build_diag_report_text()
    except Exception as e:
        text = "诊断报告生成异常：%s" % e
    filename = quote("PhonePCMonitor-诊断报告.txt")
    return web.Response(
        text=text, content_type="text/plain", charset="utf-8",
        headers={"Content-Disposition": "attachment; filename*=UTF-8''" + filename})


async def file_download(request):
    """按原路径下载电脑文件（支持 Range/断点续传，浏览器下载管理器显示进度）"""
    if not check_token(request):
        return web.Response(status=401, text="unauthorized")
    path = str(request.query.get("path") or "")
    if not path or not os.path.isfile(path):
        return web.Response(status=404, text="没有这个文件")
    filename = os.path.basename(path)
    headers = {"Content-Disposition": "attachment; filename*=UTF-8''" + quote(filename)}
    try:
        return web.FileResponse(path, headers=headers)
    except Exception as e:
        return web.Response(status=500, text="下载失败: %s" % e)


# ---------- 公网隧道：同一程序的手机页面/接口，经公网机端口转发 ----------
# 公网机: python monitor-lan.py --tunnel-server --tunnel-token <token> --tunnel-control-port 7001 --tunnel-public-port 8000
# 电脑端: python monitor-lan.py --tunnel-client ws://公网IP:7001 --tunnel-token <token>
# 手机访问: http://公网IP:8000/?token=<电脑端token> （和局域网地址访问完全相同的功能）

_TUNNEL = {"control": None, "pending": {}, "data_done": {}, "counter": 0, "token": ""}


def _tunnel_token():
    return str(ARGS.tunnel_token or CONFIG.get("tunnel_token") or CONFIG.get("token") or "")


def _tunnel_client_url():
    return str(ARGS.tunnel_client or CONFIG.get("tunnel_client") or "").strip()


def _tunnel_control_port():
    return int(ARGS.tunnel_control_port or CONFIG.get("tunnel_control_port") or 7001)


def _tunnel_public_port():
    return int(ARGS.tunnel_public_port or CONFIG.get("tunnel_public_port") or 8000)


def _tunnel_auth(request):
    try:
        return secrets.compare_digest(request.query.get("token", ""), _tunnel_token())
    except Exception:
        return False


async def tunnel_ctrl(request):
    if not _tunnel_auth(request):
        return web.Response(status=401, text="unauthorized")
    ws = web.WebSocketResponse(heartbeat=30)
    await ws.prepare(request)
    old = _TUNNEL.get("control")
    _TUNNEL["control"] = ws
    if old is not None and old is not ws:
        try:
            await old.close()
        except Exception:
            pass
    log.info("公网隧道：电脑端已连接 (%s)", request.remote)
    try:
        async for _ in ws:
            pass
    finally:
        if _TUNNEL.get("control") is ws:
            _TUNNEL["control"] = None
            log.info("公网隧道：电脑端已断开")
    return ws


async def tunnel_data(request):
    if not _tunnel_auth(request):
        return web.Response(status=401, text="unauthorized")
    cid = str(request.query.get("id", ""))
    ws = web.WebSocketResponse(heartbeat=30, max_msg_size=64 * 1024 * 1024)
    await ws.prepare(request)
    fut = _TUNNEL["pending"].pop(cid, None)
    if fut is None or fut.done():
        await ws.close()
        return ws
    done = asyncio.get_running_loop().create_future()
    _TUNNEL["data_done"][cid] = done
    fut.set_result(ws)
    try:
        await done
    finally:
        _TUNNEL["data_done"].pop(cid, None)
    return ws


async def _pipe_tcp_ws(reader, writer, ws, cid=None):
    async def tcp_to_ws():
        while True:
            data = await reader.read(65536)
            if not data:
                break
            await ws.send_bytes(data)

    async def ws_to_tcp():
        async for msg in ws:
            if msg.type == aiohttp.WSMsgType.BINARY:
                writer.write(msg.data)
                await writer.drain()
            elif msg.type in (aiohttp.WSMsgType.ERROR, aiohttp.WSMsgType.CLOSE,
                              aiohttp.WSMsgType.CLOSED):
                break

    t1 = asyncio.create_task(tcp_to_ws())
    t2 = asyncio.create_task(ws_to_tcp())
    try:
        await asyncio.wait({t1, t2}, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for t in (t1, t2):
            if not t.done():
                t.cancel()
        try:
            await ws.close()
        except Exception:
            pass
        try:
            writer.close()
        except Exception:
            pass
        if cid is not None:
            done_fut = _TUNNEL.get("data_done", {}).pop(cid, None)
            if done_fut is not None and not done_fut.done():
                done_fut.set_result(None)


async def _tunnel_handle_tcp(reader, writer):
    ctrl = _TUNNEL.get("control")
    if ctrl is None or ctrl.closed:
        try:
            writer.close()
        except Exception:
            pass
        return
    _TUNNEL["counter"] += 1
    cid = "c%d" % _TUNNEL["counter"]
    loop = asyncio.get_running_loop()
    fut = loop.create_future()
    _TUNNEL["pending"][cid] = fut
    try:
        await ctrl.send_str(json.dumps({"type": "open", "id": cid}))
        ws = await asyncio.wait_for(fut, 10)
    except Exception as e:
        _TUNNEL["pending"].pop(cid, None)
        log.warning("公网隧道：请求电脑端数据连接失败: %s", e)
        try:
            writer.close()
        except Exception:
            pass
        return
    try:
        await _pipe_tcp_ws(reader, writer, ws, cid)
    except Exception as e:
        log.warning("公网隧道数据转发中断: %s", e)


async def run_tunnel_server():
    """公网机模式：TCP 端口 -> 电脑端同一程序（页面/接口/WebSocket 全透明）"""
    token = _tunnel_token()
    if not token:
        log.error("公网隧道：缺少 --tunnel-token / config.json token")
        return
    _TUNNEL["token"] = token
    app = web.Application()
    app.router.add_get("/tunnel_ctrl", tunnel_ctrl)
    app.router.add_get("/tunnel_data", tunnel_data)
    runner = web.AppRunner(app)
    await runner.setup()
    ssl_ctx = None
    cert = ARGS.tunnel_cert or CONFIG.get("tunnel_cert") or ""
    key = ARGS.tunnel_key or CONFIG.get("tunnel_key") or ""
    if cert and key:
        try:
            ssl_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ssl_ctx.load_cert_chain(cert, key)
        except Exception as e:
            log.error("公网隧道 TLS 证书加载失败: %s", e)
            ssl_ctx = None
    cport, pport = _tunnel_control_port(), _tunnel_public_port()
    bind = str(ARGS.tunnel_bind or CONFIG.get("tunnel_bind") or "0.0.0.0")
    site = web.TCPSite(runner, bind, cport, ssl_context=ssl_ctx)
    await site.start()
    server = await asyncio.start_server(_tunnel_handle_tcp, bind, pport)
    log.info("公网隧道已启动：控制端口 %s，公网访问端口 %s（%s）",
             cport, pport, "TLS" if ssl_ctx else "明文（公网建议加 TLS）")
    log.info("电脑端运行: monitor-lan.py --tunnel-client %s://<本机公网地址>:%s --tunnel-token <token>",
             "wss" if ssl_ctx else "ws", cport)
    try:
        await asyncio.Event().wait()
    finally:
        server.close()
        await runner.cleanup()


async def _tunnel_data_conn(base_url, token, cid, local_host, local_port, insecure):
    url = base_url.rstrip("/") + "/tunnel_data?token=" + quote(token) + "&id=" + quote(str(cid))
    ssl_arg = False if insecure else None
    try:
        async with aiohttp.ClientSession() as session:
            async with session.ws_connect(url, heartbeat=30, ssl=ssl_arg,
                                          max_msg_size=64 * 1024 * 1024) as ws:
                reader, writer = await asyncio.open_connection(local_host, local_port)

                async def tcp_to_ws():
                    while True:
                        data = await reader.read(65536)
                        if not data:
                            break
                        await ws.send_bytes(data)

                async def ws_to_tcp():
                    async for msg in ws:
                        if msg.type == aiohttp.WSMsgType.BINARY:
                            writer.write(msg.data)
                            await writer.drain()
                        elif msg.type in (aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.CLOSE,
                                          aiohttp.WSMsgType.ERROR):
                            break

                t1 = asyncio.create_task(tcp_to_ws())
                t2 = asyncio.create_task(ws_to_tcp())
                try:
                    await asyncio.wait({t1, t2}, return_when=asyncio.FIRST_COMPLETED)
                finally:
                    for t in (t1, t2):
                        if not t.done():
                            t.cancel()
                    try:
                        writer.close()
                    except Exception:
                        pass
    except asyncio.CancelledError:
        raise
    except Exception as e:
        log.warning("公网隧道：数据连接失败: %s", e)


def next_tunnel_backoff(current, connected_at, now=None, min_s=2.0, max_s=30.0):
    """隧道重连退避：连接稳定存活 >=30s 后断开则重置为 2s，连续失败则 2→4→8→16→30s 封顶。"""
    now = time.time() if now is None else now
    if connected_at is not None and (now - connected_at) >= 30.0:
        return float(min_s)
    try:
        cur = float(current)
    except Exception:
        cur = min_s
    if cur < min_s:
        cur = min_s
    return float(min(max_s, cur * 2))


async def tunnel_client_loop():
    base = _tunnel_client_url().rstrip("/")
    token = _tunnel_token()
    local_port = int(CONFIG["port"])
    local_host = str(CONFIG.get("host") or "127.0.0.1")
    if local_host in ("0.0.0.0", "::", ""):
        local_host = "127.0.0.1"
    insecure = bool(ARGS.tunnel_insecure or CONFIG.get("tunnel_insecure"))
    ssl_arg = False if insecure else None
    log.info("公网隧道：正在连接 %s（本机端口 %s）", base, local_port)
    backoff = 2.0
    while True:
        connected_at = None
        try:
            ctrl_url = base + "/tunnel_ctrl?token=" + quote(token)
            async with aiohttp.ClientSession() as session:
                async with session.ws_connect(ctrl_url, heartbeat=30, ssl=ssl_arg) as ws:
                    connected_at = time.time()
                    log.info("公网隧道已连接")
                    async for msg in ws:
                        if msg.type == aiohttp.WSMsgType.TEXT:
                            try:
                                data = json.loads(msg.data)
                            except Exception:
                                continue
                            if data.get("type") == "open":
                                asyncio.create_task(_tunnel_data_conn(
                                    base, token, data.get("id"), local_host, local_port, insecure))
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.warning("公网隧道连接失败: %s", e)
        backoff = next_tunnel_backoff(backoff, connected_at)
        log.info("公网隧道 %.0f 秒后重连", backoff)
        await asyncio.sleep(backoff)


def _maybe_run_cli_early() -> bool:
    """在启动事件循环与守护进程之前处理 CLI 一次性动作；返回 True 表示已处理并退出。"""
    # 开机自启服务化 CLI 独立处理：不触发远程连接、不取单实例锁
    if ARGS.install_service or ARGS.uninstall_service or ARGS.service_status:
        class _NullOut:
            def write(self, _s):
                return len(_s or "")
            def flush(self):
                pass
        if sys.stdout is None:
            sys.stdout = _NullOut()
        if sys.stderr is None:
            sys.stderr = _NullOut()
        _act = "install" if ARGS.install_service else ("uninstall" if ARGS.uninstall_service else "status")
        rc = _ext_mod("service_install").service_cli(_act)
        sys.exit(int(rc or 0))
    if not (ARGS.doctor or ARGS.cli_exec is not None or ARGS.devices
            or ARGS.shot is not None or ARGS.download
            or getattr(ARGS, "cli_vdisplay", None) is not None or getattr(ARGS, "diag", False)):
        return False
    _cli_argv = []
    if ARGS.doctor:
        _cli_argv.append("--doctor")
    if ARGS.cli_exec is not None:
        _cli_argv += ["--exec=" + str(ARGS.cli_exec)]
    if ARGS.devices:
        _cli_argv.append("--devices")
    if ARGS.shot is not None:
        _shot_path = ARGS.out if (ARGS.shot == "screenshot.jpg" and ARGS.out) else ARGS.shot
        _cli_argv += ["--shot=" + str(_shot_path)]
    if ARGS.download:
        _cli_argv += ["--download=" + str(ARGS.download)]
    if getattr(ARGS, "cli_vdisplay", None):
        _cli_argv += ["--vdisplay=" + str(ARGS.cli_vdisplay)]
        if getattr(ARGS, "vd_id", ""):
            _cli_argv += ["--id=" + str(ARGS.vd_id)]
        if getattr(ARGS, "vd_width", 0):
            _cli_argv += ["--width=" + str(str(ARGS.vd_width))]
        if getattr(ARGS, "vd_height", 0):
            _cli_argv += ["--height=" + str(str(ARGS.vd_height))]
        if getattr(ARGS, "vd_refresh", 0):
            _cli_argv += ["--refresh=" + str(str(ARGS.vd_refresh))]
    if getattr(ARGS, "diag", False):
        _cli_argv.append("--diag")
    if ARGS.url:
        _cli_argv += ["--url=" + str(ARGS.url)]
    _ctok = ARGS.cli_token or str(CONFIG.get("token") or "")
    if _ctok:
        _cli_argv += ["--token=" + str(_ctok)]
    if ARGS.out:
        _cli_argv += ["--out=" + str(ARGS.out)]
    if ARGS.cli_json:
        _cli_argv.append("--json")
    if getattr(ARGS, "cli_timeout", 0):
        _cli_argv.append("--timeout=" + str(ARGS.cli_timeout))
    _cli = _ext_mod("cli_remote")
    # Windows --noconsole 单文件 exe 下 sys.stdout/stderr 可能为 None，防止模块内部 print 崩溃
    class _NullOut:
        def write(self, _s):
            return len(_s or "")
        def flush(self):
            pass
    if sys.stdout is None:
        sys.stdout = _NullOut()
    if sys.stderr is None:
        sys.stderr = _NullOut()
    rc = _cli.main(_cli_argv)
    sys.exit(int(rc or 0))


async def main():
    enable_dpi_awareness()
    if getattr(ARGS, "probe", False):
        run_camera_probe_cli()
        return
    if ARGS.tunnel_server or CONFIG.get("tunnel_server"):
        await run_tunnel_server()
        return
    if not acquire_single_instance():
        os._exit(0)
    _cleanup_updates_on_start()
    _kill_orphan_tts()
    # 启动时按保留天数清一次旧存证/音频/更新文件（当天的不删）
    try:
        cleanup_retention()
    except Exception as e:
        log.error("启动保留清理失败: %s", e)

    app = web.Application(client_max_size=max(UPDATE_MAX_BYTES, UPLOAD_MAX_BYTES) + 16 * 1024 * 1024)
    app.router.add_get("/", index)
    app.router.add_get("/ws", ws_handler)
    app.router.add_get("/health", health)
    app.router.add_get("/qr.png", qr_png)
    app.router.add_get("/proof_list", proof_list)
    app.router.add_get("/proof_file", proof_file)
    app.router.add_post("/proof_cleanup", proof_cleanup)
    app.router.add_get("/recordings_list", recordings_list)
    app.router.add_get("/recording_file", recording_file)
    app.router.add_post("/recording_delete", recording_delete)
    app.router.add_get("/ink_list", ink_sessions_list)
    app.router.add_get("/ink_meta", ink_session_meta)
    app.router.add_post("/ink_images", ink_session_images)
    app.router.add_get("/ink_export_html", ink_export_html)
    app.router.add_post("/ink_delete", ink_session_delete)
    app.router.add_get("/sync_list", sync_list)
    app.router.add_get("/sync_download", sync_download)
    app.router.add_post("/sync_upload", sync_upload)
    app.router.add_post("/sync_delete", sync_delete)
    app.router.add_get("/quick_apps", quick_apps)
    app.router.add_post("/upload_audio", upload_audio)
    app.router.add_get("/audio_list", audio_list)
    app.router.add_get("/upload_dirs", upload_dirs)
    app.router.add_post("/upload_file", upload_file)
    app.router.add_get("/upload_status", upload_status)
    app.router.add_post("/upload_chunk", upload_chunk)
    app.router.add_get("/file_download", file_download)
    app.router.add_post("/upload_cancel", upload_cancel)
    app.router.add_get("/upload_cancel", upload_cancel)
    app.router.add_get("/folder_download", folder_download)
    app.router.add_get("/diag_report", diag_report)
    app.router.add_get("/version", update_info)
    app.router.add_post("/upload_update", upload_update)
    app.router.add_post("/apply_update", apply_update)
    app.router.add_post("/discard_update", discard_update)

    ssl_ctx = None
    global HTTPS_ENABLED
    if CONFIG.get("https"):
        try:
            cert_path, key_path = ensure_https_cert()
            ssl_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ssl_ctx.load_cert_chain(cert_path, key_path)
            HTTPS_ENABLED = True
            log.info("已启用 HTTPS（自签证书）：手机首次打开会提示不安全，点“高级 → 继续前往”即可")
        except Exception as e:
            log.error("HTTPS 启用失败（%s），回退到 HTTP", e)
            ssl_ctx = None
            HTTPS_ENABLED = False

    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, CONFIG["host"], CONFIG["port"], ssl_context=ssl_ctx)
    try:
        await site.start()
    except OSError as e:
        log.warning("端口 %s 被占用（可能已有实例在运行），本次启动退出: %s", CONFIG["port"], e)
        await runner.cleanup()
        os._exit(0)

    log.info("服务已启动: 监听 %s:%s（版本 %s，%s 模式）", CONFIG["host"], CONFIG["port"],
             APP_VERSION, _runtime_mode())
    if NO_AGENT:
        log.warning("--no-agent：只提供中继服务器，不采集本机画面")

    tasks = []
    if not NO_AGENT:
        try:
            tasks = await start_engine()
        except Exception as e:
            log.error("本机采集启动失败（服务器继续运行）: %s", e)
    tasks.append(asyncio.create_task(network_watch(), name="net-watch"))
    tasks.append(asyncio.create_task(stream_watchdog(), name="stream-watchdog"))
    tasks.append(asyncio.create_task(heartbeat_loop(), name="heartbeat"))
    tasks.append(asyncio.create_task(retention_cleanup_loop(), name="retention-cleanup"))
    if _tunnel_client_url():
        tasks.append(asyncio.create_task(tunnel_client_loop(), name="tunnel-client"))

    # 局域网自动发现应答器（UDP 45678）：仅回应持有正确 token HMAC 证明的探测，报文不含 token
    discovery_responder = None
    try:
        discovery_responder = _ext_mod("lan_discovery").DiscoveryResponder(
            token_getter=lambda: str(CFG.get("token") or ""),
            port_getter=lambda: int(CFG.get("port") or 8000),
            bind_port=45678, version=APP_VERSION,
        )
        await discovery_responder.start()
        log.info("局域网发现应答已启动（UDP 45678）")
    except Exception as e:
        log.warning("局域网发现应答器未启动（不影响其他功能）: %s", e)
        discovery_responder = None

    try:
        await asyncio.Event().wait()
    finally:
        try:
            if discovery_responder is not None:
                await discovery_responder.stop()
        except Exception:
            pass
        try:
            if RECORDER.recording:
                RECORDER.stop()
        except Exception:
            pass
        try:
            loopback_stop()
        except Exception:
            pass
        try:
            audio_force_stop()
        except Exception:
            pass
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await runner.cleanup()


def _run_codec_selftest(out_path):
    """无界面自检内嵌 H.264 编码器（用于 CI 验证 PyInstaller 打包后 PyAV/libx264 可加载并真实编码）。"""
    import traceback as _tb
    res = {"ok": False, "version": APP_VERSION, "h264_available": False, "error": ""}
    try:
        _h264_reset_encoder()
        ok, reason = _h264_probe()
        res["h264_available"] = bool(ok)
        if not ok:
            res["error"] = reason
        else:
            from PIL import Image as _Img, ImageDraw as _Dr
            import av as _av
            res["av_version"] = getattr(_av, "__version__", "?")
            hs = _h264_mod()
            enc = hs.H264Encoder(320, 180, fps=30, max_kbps=4000, crf=None, preset="veryfast")
            segs = []
            init_bytes = None
            t0 = time.perf_counter()
            for i in range(30):
                im = _Img.new("RGB", (320, 180), (18, 32, 56))
                dr = _Dr.Draw(im)
                x = 8 + (i * 7) % 200
                dr.rectangle([x, 50, x + 40, 90], fill=(240, 200, 30))
                dr.text((12, 12), "Frame %03d" % i, fill=(240, 240, 240))
                r = enc.encode_packet(im, force_idr=(i == 0))
                if r:
                    seg, isk, _ninit = r
                    segs.append((seg, isk))
                    if init_bytes is None and enc.init_bytes:
                        init_bytes = enc.init_bytes
            dt_ms = (time.perf_counter() - t0) * 1000.0
            # 解码回读验证：init + 所有 segment 拼成完整 fMP4 用 PyAV 解码
            import tempfile
            tmp_mp4 = os.path.join(os.path.dirname(os.path.abspath(out_path)), "_selftest_decode.mp4")
            with open(tmp_mp4, "wb") as f:
                f.write(init_bytes)
                for seg, _k in segs:
                    f.write(seg)
            decoded = 0
            try:
                with _av.open(tmp_mp4) as container:
                    for frame in container.decode(video=0):
                        decoded += 1
            finally:
                try:
                    os.remove(tmp_mp4)
                except Exception:
                    pass
            enc.close()
            res.update({
                "frames_encoded": len(segs),
                "first_frame_is_key": bool(segs and segs[0][1]),
                "frames_decoded": decoded,
                "avg_encode_ms": round(dt_ms / max(1, len(segs)), 2),
                "total_encoded_bytes": sum(len(s) for s, _ in segs),
            })
            # 顺带验证官方虚拟屏离线驱动包已随 exe 内嵌打包（避免漏打 drivers_vdd）
            bundled_ok = False
            try:
                bz = _vds.default_bundled_driver_zip() if _vds is not None else None
                if bz:
                    import zipfile as _zf
                    with _zf.ZipFile(bz) as _z:
                        bundled_ok = "MttVDD.inf" in _z.namelist() and "MttVDD.cat" in _z.namelist()
            except Exception:
                bundled_ok = False
            res["vdd_bundled_ok"] = bool(bundled_ok)
            ink_ok = False
            try:
                ink_ok = bool(_ink_mod.run_self_test()) if _ink_mod is not None else False
            except Exception:
                ink_ok = False
            res["ink_module_ok"] = bool(ink_ok)
            notice_ok = False
            try:
                notice_ok = bool(_sn.run_self_test()) if _sn is not None else False
            except Exception:
                notice_ok = False
            res["notice_module_ok"] = bool(notice_ok)
            res["ok"] = bool(len(segs) >= 25 and decoded >= 25 and segs[0][1] and init_bytes and bundled_ok and ink_ok and notice_ok)
            if not ink_ok:
                res["error"] = (res["error"] + ";" if res["error"] else "") + "书写痕迹 ink_trace 模块自检失败或缺失"
            if not notice_ok:
                res["error"] = (res["error"] + ";" if res["error"] else "") + "横幅气泡 screen_notice 模块自检失败或缺失"
            if not bundled_ok:
                res["error"] = (res["error"] + ";" if res["error"] else "") + "内置虚拟屏驱动包缺失或不完整"
            if not res["ok"]:
                res["error"] = "编码或解码回读帧数异常: %s" % res
    except Exception:
        res["error"] = _tb.format_exc()
    try:
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(res, f, ensure_ascii=False, indent=2)
    except Exception:
        pass
    try:
        if sys.stdout is not None:
            sys.stdout.write(json.dumps(res, ensure_ascii=False) + "\n")
            sys.stdout.flush()
    except Exception:
        pass
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    if getattr(ARGS, "vd_install_worker", None):
        # UAC 提权安装子进程入口：必须在 CLI、守护进程、单实例锁与网络服务启动之前执行并退出
        _code = 3
        if _vds is not None:
            try:
                _code = _vds.run_worker_job(ARGS.vd_install_worker, list_monitors_fn=list_monitors)
            except Exception:
                log.exception("虚拟屏提权安装 worker 异常")
                _code = 3
        sys.exit(_code)
    if getattr(ARGS, "self_test_codec", None) is not None:
        sys.exit(_run_codec_selftest(ARGS.self_test_codec))
    if _maybe_run_cli_early():
        sys.exit(0)
    try:
        if ARGS.tunnel_server or ARGS.run or ARGS.probe or ARGS.no_guardian:
            if ARGS.probe:
                asyncio.run(main())
            else:
                asyncio.run(main())
        else:
            run_guardian(sys.argv[1:])
    except KeyboardInterrupt:
        log.info("已退出")
