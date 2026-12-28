# -*- coding: utf-8 -*-
"""Phone-PC-Monitor 远程 CLI 客户端（契约 §4.2）。

既可直接运行：
    python3 cli_remote.py --devices --json
也可被 ``monitor-lan.py`` 通过 importlib / spec 从任意 cwd 动态加载并调用：
    from xxx import main
    code = main(["--devices"])

约定：
- ``main(argv=None) -> int`` 返回退出码，函数内部绝不调用 ``sys.exit``；
  argparse 自身解析错误抛出的 ``SystemExit`` 会被捕获并转成 int 返回。
- 唯一的 ``sys.exit`` 出现在文件末尾 ``if __name__ == "__main__"`` 分支。
- 退出码：0 成功；1 连接失败 / 鉴权失败 / 对端无在线设备 / 服务端业务错误；
  2 等待对端回包超时。
- ``--json`` 模式下所有结果（含错误、超时、连接失败）都输出 JSON 结构；
  非 ``--json`` 时 ``--exec`` 的 stdout 只打印纯净命令输出，方便 shell 管道。
"""

import argparse
import asyncio
import base64
import importlib.util
import json
import os
import uuid
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

try:  # WS 依赖；仅在真正发起 WS 动作时才需要，导入失败不影响模块加载
    import aiohttp
except Exception:  # pragma: no cover - 环境未装 aiohttp 时兜底
    aiohttp = None


# ---------------------------------------------------------------------------
# sys_tools 兼容加载（双保险：同目录文件路径优先 + sys.path 注入后普通 import + 包相对导入）
# ---------------------------------------------------------------------------

_sys_tools = None


def _here_dir() -> str:
    return os.path.dirname(os.path.abspath(__file__))


def _load_sys_tools():
    """加载同目录的 ``sys_tools.py``，缓存到全局 ``_sys_tools``。

    动态加载场景下 ``lan/`` 目录未必在 ``sys.path``，因此先按文件路径直接
    spec 加载同目录那份（避免串到别的同名模块），再退回到普通 import / 相对导入。
    """
    global _sys_tools
    if _sys_tools is not None:
        return _sys_tools

    here = _here_dir()
    st_path = os.path.join(here, "sys_tools.py")

    # 1. importlib 文件路径兜底：优先加载同目录那份
    if os.path.isfile(st_path):
        try:
            spec = importlib.util.spec_from_file_location("pcm_sys_tools", st_path)
            mod = importlib.util.module_from_spec(spec)
            sys.modules["pcm_sys_tools"] = mod
            spec.loader.exec_module(mod)
            _sys_tools = mod
            return _sys_tools
        except Exception:
            pass

    # 2. 把同目录注入 sys.path 后普通 import；若已有缓存指向别处则剔除重导
    try:
        if here not in sys.path:
            sys.path.insert(0, here)
        cached = sys.modules.get("sys_tools")
        if cached is not None:
            cf = getattr(cached, "__file__", "") or ""
            if cf and os.path.dirname(os.path.abspath(cf)) != here:
                sys.modules.pop("sys_tools", None)
        import sys_tools as mod  # type: ignore
        _sys_tools = mod
        return _sys_tools
    except Exception:
        pass

    # 3. 包相对导入兜底
    try:
        from . import sys_tools as rel  # type: ignore
        _sys_tools = rel
        return _sys_tools
    except Exception:
        return None


# ---------------------------------------------------------------------------
# 通用工具
# ---------------------------------------------------------------------------

def _read_config(here: str) -> dict:
    try:
        with open(os.path.join(here, "config.json"), "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _resolve_url(cfg: dict, url_arg) -> str:
    if url_arg:
        return str(url_arg).rstrip("/")
    https = bool(cfg.get("https"))
    port = cfg.get("port", 8000)
    scheme = "https" if https else "http"
    return "%s://127.0.0.1:%s" % (scheme, port)


def _port_from_url(url: str):
    m = re.search(r":(\d+)(/|$)", url)
    return int(m.group(1)) if m else None


def _ws_url(url: str, token: str) -> str:
    if url.startswith("https://"):
        base = "wss://" + url[len("https://"):]
    elif url.startswith("http://"):
        base = "ws://" + url[len("http://"):]
    else:
        base = url
    return base.rstrip("/") + "/ws?role=viewer&token=" + urllib.parse.quote(token, safe="")


def _offline(data) -> bool:
    """识别服务端「没有在线电脑 / 设备 X 不在线」类失败 toast。"""
    if not isinstance(data, dict):
        return False
    if data.get("type") != "toast":
        return False
    text = str(data.get("text", ""))
    return ("没有在线电脑" in text) or ("不在线" in text)


def _fail(code: int, msg: str, json_mode: bool) -> int:
    if json_mode:
        print(json.dumps({"ok": False, "error": msg, "exit_code": code},
                          ensure_ascii=False))
    else:
        print(msg, file=sys.stderr)
    return code


async def _open_ws(url: str, token: str, timeout: float):
    if aiohttp is None:
        raise RuntimeError("缺少依赖 aiohttp，无法建立 WebSocket 连接")
    session = aiohttp.ClientSession(trust_env=False)
    try:
        _cwt = getattr(aiohttp, "ClientWSTimeout", None)
        if _cwt is not None:
            ws = await session.ws_connect(
                _ws_url(url, token), timeout=_cwt(ws_close=float(timeout), ws_receive=float(timeout)))
        else:
            ws = await session.ws_connect(_ws_url(url, token), timeout=timeout)
    except Exception:
        await session.close()
        raise
    return session, ws


async def _close_ws(session, ws):
    try:
        await ws.close()
    except Exception:
        pass
    try:
        await session.close()
    except Exception:
        pass


async def _recv(ws, timeout: float):
    """收到一条 WS 消息。

    返回 ``("json", dict)`` / ``("binary", bytes)`` / ``("other", None)``。
    超时抛 ``asyncio.TimeoutError``。
    """
    msg = await asyncio.wait_for(ws.receive(), timeout=timeout)
    if msg.type == aiohttp.WSMsgType.TEXT:
        try:
            return ("json", json.loads(msg.data))
        except Exception:
            return ("json", {})
    if msg.type == aiohttp.WSMsgType.BINARY:
        return ("binary", msg.data)
    if msg.type in (aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.CLOSING,
                    aiohttp.WSMsgType.ERROR):
        raise RuntimeError("WebSocket 连接已关闭")
    return ("other", None)


# ---------------------------------------------------------------------------
# 各动作实现
# ---------------------------------------------------------------------------

def _cmd_doctor(args, cfg: dict, here: str) -> int:
    st = _load_sys_tools()
    if st is None:
        return _fail(1, "本地诊断模块 sys_tools 未找到（与 cli_remote.py 同目录缺失）",
                     args.json)

    logs_tail = None
    log_path = os.path.join(here, "monitor-lan.log")
    try:
        with open(log_path, "r", encoding="utf-8", errors="replace") as f:
            logs_tail = f.readlines()[-120:]
    except Exception:
        logs_tail = None

    diag = st.collect_diagnostics(cfg, here, check_server_health=True)
    text = st.format_diag_text(diag, logs_tail) or ""

    if args.out:
        out_dir = os.path.dirname(os.path.abspath(args.out))
        if out_dir:
            os.makedirs(out_dir, exist_ok=True)
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(text)
        abspath = os.path.abspath(args.out)
        if args.json:
            print(json.dumps({"ok": True, "path": abspath, "report": text},
                             ensure_ascii=False))
        else:
            print("已保存到 %s" % abspath)
    else:
        if args.json:
            print(json.dumps({"ok": True, "report": text}, ensure_ascii=False))
        else:
            sys.stdout.write(text if text.endswith("\n") else text + "\n")
    return 0


def _fmt_resolution(d: dict) -> str:
    w = d.get("screen_w", d.get("width"))
    h = d.get("screen_h", d.get("height"))
    if w and h:
        return "%s×%s" % (w, h)
    return "-"


async def _cmd_devices(args, cfg: dict, here: str) -> int:
    token = args.token or ""
    url = _resolve_url(cfg, args.url)
    try:
        session, ws = await _open_ws(url, token, args.timeout)
    except Exception as e:
        return _fail(1, "无法连接服务端: %s" % e, args.json)

    try:
        timeout = min(3.0, args.timeout)
        while True:
            _, data = await _recv(ws, timeout)
            if not isinstance(data, dict):
                continue
            if data.get("type") == "devices":
                lst = data.get("list", []) or []
                if args.json:
                    print(json.dumps(lst, ensure_ascii=False))
                else:
                    print("\t".join(["名称", "系统", "分辨率", "备注"]))
                    for d in lst:
                        if not isinstance(d, dict):
                            continue
                        print("\t".join([
                            str(d.get("name", "")),
                            str(d.get("os", "unknown")),
                            _fmt_resolution(d),
                            str(d.get("note", "") or ""),
                        ]))
                return 0
            if _offline(data):
                return _fail(1, str(data.get("text", "没有在线电脑")), args.json)
    except asyncio.TimeoutError:
        return _fail(2, "超时：%s 内未收到设备列表" %
                     ("3s" if args.timeout > 3.0 else "设定时间"), args.json)
    except Exception as e:
        return _fail(1, "通信异常: %s" % e, args.json)
    finally:
        await _close_ws(session, ws)


async def _cmd_exec(args, cfg: dict, here: str) -> int:
    token = args.token or ""
    url = _resolve_url(cfg, args.url)
    try:
        session, ws = await _open_ws(url, token, args.timeout)
    except Exception as e:
        return _fail(1, "无法连接服务端: %s" % e, args.json)

    try:
        await ws.send_json({"type": "run_command", "command": args.cli_exec})
        while True:
            _, data = await _recv(ws, args.timeout)
            if not isinstance(data, dict):
                continue
            if data.get("type") == "command_result":
                ok = bool(data.get("ok"))
                out = str(data.get("output") or "")
                if args.json:
                    print(json.dumps({"ok": ok, "output": out, "command": args.cli_exec},
                                     ensure_ascii=False))
                else:
                    sys.stdout.write(out if out.endswith("\n") else out + "\n")
                return 0 if ok else 1
            if _offline(data):
                return _fail(1, str(data.get("text", "没有在线电脑")), args.json)
    except asyncio.TimeoutError:
        return _fail(2, "超时：未收到命令执行结果", args.json)
    except Exception as e:
        return _fail(1, "通信异常: %s" % e, args.json)
    finally:
        await _close_ws(session, ws)


async def _cmd_shot(args, cfg: dict, here: str) -> int:
    path = (args.shot if args.shot != "screenshot.jpg" else (args.out or args.shot)) or "screenshot.jpg"
    token = args.token or ""
    url = _resolve_url(cfg, args.url)
    try:
        session, ws = await _open_ws(url, token, args.timeout)
    except Exception as e:
        return _fail(1, "无法连接服务端: %s" % e, args.json)

    loop = asyncio.get_event_loop()
    started = loop.time()
    deadline = started + args.timeout
    pending_header = False
    last_resync = 0.0
    req_id = uuid.uuid4().hex
    try:
        await ws.send_json({"type": "snapshot_jpeg", "req_id": req_id})
    except Exception:
        pass

    try:
        while True:
            now = loop.time()
            if not pending_header and now - last_resync > 0.8:
                await ws.send_json({"type": "resync"})
                await ws.send_json({"type": "snapshot_jpeg", "req_id": req_id})
                last_resync = now
            remaining = max(0.1, deadline - now)
            kind, payload = await _recv(ws, min(remaining, args.timeout))

            if kind == "binary":
                if pending_header:
                    out_dir = os.path.dirname(os.path.abspath(path))
                    if out_dir:
                        os.makedirs(out_dir, exist_ok=True)
                    with open(path, "wb") as f:
                        f.write(payload)
                    n = len(payload)
                    abspath = os.path.abspath(path)
                    if args.json:
                        print(json.dumps({"ok": True, "path": abspath, "bytes": n},
                                         ensure_ascii=False))
                    else:
                        print("已保存截图: %s (%d 字节)" % (abspath, n))
                    return 0
                continue

            if kind != "json" or not isinstance(payload, dict):
                continue
            if payload.get("type") == "snapshot_jpeg_result" and str(payload.get("req_id") or "") == req_id:
                pending_header = True
                continue
            if payload.get("type") == "frame":
                # H.264 流的分片不是 JPEG 文件，跳过对应二进制体；仅保存独立 JPEG 帧
                pending_header = (payload.get("codec") != "h264")
                continue
            if _offline(payload):
                return _fail(1, str(payload.get("text", "没有在线电脑")), args.json)

            if loop.time() >= deadline:
                raise asyncio.TimeoutError
    except asyncio.TimeoutError:
        return _fail(2, "超时：未收到画面帧", args.json)
    except Exception as e:
        return _fail(1, "通信异常: %s" % e, args.json)
    finally:
        await _close_ws(session, ws)


async def _cmd_download(args, cfg: dict, here: str) -> int:
    remote = args.download
    token = args.token or ""
    url = _resolve_url(cfg, args.url)
    try:
        session, ws = await _open_ws(url, token, args.timeout)
    except Exception as e:
        return _fail(1, "无法连接服务端: %s" % e, args.json)

    try:
        await ws.send_json({"type": "download", "path": remote})
        while True:
            _, data = await _recv(ws, args.timeout)
            if not isinstance(data, dict):
                continue
            if data.get("type") == "file_data":
                err = data.get("error")
                if err or "data" not in data:
                    return _fail(1, str(err or "下载失败：服务端未返回文件数据"), args.json)
                local = args.out or os.path.basename(
                    data.get("name") or remote.rstrip("/\\")) or "download.bin"
                try:
                    raw = base64.b64decode(data["data"])
                except Exception as e:
                    return _fail(1, "文件数据解码失败: %s" % e, args.json)
                out_dir = os.path.dirname(os.path.abspath(local))
                if out_dir:
                    os.makedirs(out_dir, exist_ok=True)
                with open(local, "wb") as f:
                    f.write(raw)
                n = len(raw)
                abspath = os.path.abspath(local)
                if args.json:
                    print(json.dumps({
                        "ok": True, "path": abspath, "bytes": n,
                        "name": data.get("name", ""), "size": data.get("size", n),
                    }, ensure_ascii=False))
                else:
                    print("已保存文件: %s (%d 字节)" % (abspath, n))
                return 0
            if _offline(data):
                return _fail(1, str(data.get("text", "没有在线电脑")), args.json)
    except asyncio.TimeoutError:
        return _fail(2, "超时：未收到文件数据", args.json)
    except Exception as e:
        return _fail(1, "通信异常: %s" % e, args.json)
    finally:
        await _close_ws(session, ws)


def _vdisplay_payload(action: str, args) -> dict:
    if action == "status":
        return {"type": "vdisplay_status"}
    if action == "enable":
        return {"type": "vdisplay_enable", "id": args.id, "width": args.width,
                "height": args.height, "refresh": args.refresh}
    if action == "disable":
        return {"type": "vdisplay_disable", "id": args.id}
    return {"type": "vdisplay_release_now"}


async def _cmd_vdisplay(args, cfg: dict, here: str) -> int:
    token = args.token or ""
    url = _resolve_url(cfg, args.url)
    try:
        session, ws = await _open_ws(url, token, args.timeout)
    except Exception as e:
        return _fail(1, "无法连接服务端: %s" % e, args.json)

    try:
        payload = _vdisplay_payload(args.vdisplay, args)
        await ws.send_json(payload)
        timeout = min(8.0, args.timeout)
        while True:
            _, data = await _recv(ws, timeout)
            if not isinstance(data, dict):
                continue
            if data.get("type") == "vdisplay_state":
                print(json.dumps(data, ensure_ascii=False, indent=2))
                return 0
            if _offline(data):
                return _fail(1, str(data.get("text", "没有在线电脑")), args.json)
    except asyncio.TimeoutError:
        return _fail(2, "超时：未收到虚拟屏状态回包", args.json)
    except Exception as e:
        return _fail(1, "通信异常: %s" % e, args.json)
    finally:
        await _close_ws(session, ws)


def _cmd_diag(args, cfg: dict, here: str) -> int:
    token = args.token or ""
    url = _resolve_url(cfg, args.url).rstrip("/") + "/diag_report?token=" + \
        urllib.parse.quote(token, safe="")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        req = urllib.request.Request(url, headers={"Accept": "text/plain"})
        with opener.open(req, timeout=min(15.0, args.timeout)) as resp:
            status = resp.status
            text = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as e:
        return _fail(1, "HTTP %s: 诊断报告获取失败" % e.code, args.json)
    except Exception as e:
        return _fail(1, "诊断报告获取失败: %s" % e, args.json)

    if status != 200:
        return _fail(1, "HTTP %s: 诊断报告获取失败" % status, args.json)

    if args.out:
        out_dir = os.path.dirname(os.path.abspath(args.out))
        if out_dir:
            os.makedirs(out_dir, exist_ok=True)
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(text)
        abspath = os.path.abspath(args.out)
        if args.json:
            print(json.dumps({"ok": True, "path": abspath, "report": text},
                             ensure_ascii=False))
        else:
            print("已保存到 %s" % abspath)
    else:
        if args.json:
            print(json.dumps({"ok": True, "report": text}, ensure_ascii=False))
        else:
            sys.stdout.write(text if text.endswith("\n") else text + "\n")
    return 0


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------

def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="cli_remote", description="Phone-PC-Monitor 远程 CLI 客户端")
    p.add_argument("--url", default=None, help="服务端地址（默认读同目录 config.json 的 port）")
    p.add_argument("--token", default=None, help="鉴权 token（默认读同目录 config.json 的 token）")
    p.add_argument("--json", action="store_true", help="以 JSON 结构输出结果与错误")
    p.add_argument("--timeout", type=float, default=20.0, help="等待回包超时秒数（默认 20）")
    p.add_argument("--out", default=None, help="--doctor/--diag 报告保存路径，或 --download 本地路径")

    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--doctor", action="store_true", help="本地依赖/网络诊断")
    g.add_argument("--devices", action="store_true", help="列出在线设备")
    g.add_argument("--exec", dest="cli_exec", metavar="CMD", default=None,
                   help="在远端执行命令")
    g.add_argument("--shot", nargs="?", const="screenshot.jpg", metavar="PATH",
                    default=None, help="保存远端画面截图")
    g.add_argument("--download", metavar="REMOTE", default=None, help="下载远端文件")
    g.add_argument("--vdisplay", choices=["status", "enable", "disable", "release"],
                   default=None, help="虚拟屏动作")
    g.add_argument("--diag", action="store_true", help="拉取远端诊断报告")

    p.add_argument("--id", default="vd1", help="虚拟屏插槽 id（默认 vd1）")
    p.add_argument("--width", type=int, default=1920, help="虚拟屏宽度（默认 1920）")
    p.add_argument("--height", type=int, default=1080, help="虚拟屏高度（默认 1080）")
    p.add_argument("--refresh", type=int, default=60, help="虚拟屏刷新率（默认 60）")
    return p


def _run(args) -> int:
    here = _here_dir()
    cfg = _read_config(here)
    url = _resolve_url(cfg, args.url)
    port = _port_from_url(url)
    if port is not None:
        cfg["port"] = port

    token = args.token if args.token is not None else str(cfg.get("token") or "")
    if not token and not args.doctor:
        return _fail(1, "缺少 token：请在 config.json 配置 token 或通过 --token 传入",
                     args.json)

    if args.doctor:
        return _cmd_doctor(args, cfg, here)
    if args.devices:
        return asyncio.run(_cmd_devices(args, cfg, here))
    if args.cli_exec is not None:
        return asyncio.run(_cmd_exec(args, cfg, here))
    if args.shot is not None:
        return asyncio.run(_cmd_shot(args, cfg, here))
    if args.download is not None:
        return asyncio.run(_cmd_download(args, cfg, here))
    if args.vdisplay is not None:
        return asyncio.run(_cmd_vdisplay(args, cfg, here))
    if args.diag:
        return _cmd_diag(args, cfg, here)
    return 1


def main(argv=None) -> int:
    """主入口：返回 int 退出码，内部绝不调用 ``sys.exit``。"""
    parser = _build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as e:
        return int(e.code or 0)
    try:
        return _run(args)
    except SystemExit as e:
        return int(e.code or 0)
    except Exception as e:  # 兜底：未预期异常也返回退出码，不向上抛 SystemExit
        try:
            jm = bool(getattr(args, "json", False))
        except Exception:
            jm = False
        return _fail(1, "内部错误: %s" % e, jm)


if __name__ == "__main__":
    sys.exit(main())
