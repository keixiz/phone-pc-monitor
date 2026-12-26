"""端到端冒烟测试：用合成画面模式真起一个进程，验证服务能起来、画面能真的推出来。

不做界面断言（浏览器那层人工验），只保证"改完还能启动 + 关键接口有响应 + 画面帧能到"，
CI 上跑一次几秒，能挡住 90% 的低级回归（导入错误、语法错误、路由写错、帧头缺字段）。
"""
import asyncio
import contextlib
import gzip
import json
import os
import re
import socket
import subprocess
import sys
import time
import urllib.request

STARTUP_TIMEOUT = 30


def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _read_app_version(lan_copy):
    src = open(os.path.join(lan_copy, "monitor-lan.py"), encoding="utf-8").read()
    m = re.search(r'APP_VERSION\s*=\s*"([^"]+)"', src)
    assert m, "monitor-lan.py 里找不到 APP_VERSION"
    return m.group(1)


def _http_json(url, timeout=3):
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


@contextlib.contextmanager
def demo_server(lan_copy):
    """起一个 --demo 服务，yield (port, token)，退出时收干净"""
    port = _free_port()
    cfg_path = os.path.join(lan_copy, "config.json")
    if os.path.isfile(cfg_path):
        os.remove(cfg_path)

    proc = subprocess.Popen(
        [sys.executable, "monitor-lan.py", "--demo", "--no-guardian",
         "--host", "127.0.0.1", "--port", str(port)],
        cwd=lan_copy, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, errors="replace",
    )
    try:
        token = None
        deadline = time.time() + STARTUP_TIMEOUT
        while time.time() < deadline:
            if proc.poll() is not None:
                raise AssertionError("进程提前退出：\n" + (proc.stdout.read() or ""))
            if os.path.isfile(cfg_path):
                try:
                    with open(cfg_path, encoding="utf-8-sig") as f:
                        token = json.load(f).get("token")
                except Exception:
                    token = None
            if token:
                try:
                    _http_json("http://127.0.0.1:%s/health?token=%s" % (port, token))
                    break
                except Exception:
                    token = None
            time.sleep(0.3)
        assert token, "服务在 %s 秒内没有起来" % STARTUP_TIMEOUT
        yield port, token
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
        out = proc.stdout.read() if proc.stdout else ""
        if proc.returncode not in (0, -15, 143):
            raise AssertionError("进程退出码 %s：\n%s" % (proc.returncode, out))


def test_demo_mode_serves_health_and_page(lan_copy):
    with demo_server(lan_copy) as (port, token):
        health = _http_json("http://127.0.0.1:%s/health?token=%s" % (port, token))
        assert health.get("ok") is True
        assert health.get("port") == port

        # 首页：gzip 压缩、内容是新版页面
        req = urllib.request.Request("http://127.0.0.1:%s/" % port,
                                     headers={"Accept-Encoding": "gzip"})
        with urllib.request.urlopen(req, timeout=5) as r:
            assert r.status == 200
            assert r.headers.get("Content-Encoding") == "gzip"
            html = gzip.decompress(r.read()).decode("utf-8", "replace")
        assert "paintFrame" in html, "页面里没有画面合并绘制函数，静态文件可能没更新"
        assert "<canvas" in html or "id=\"screen\"" in html

        # 版本接口
        ver = _http_json("http://127.0.0.1:%s/version?token=%s" % (port, token))
        assert ver.get("version") == _read_app_version(lan_copy)

        # 同步清单接口（走 sha256 缓存的那条路径）
        sync = _http_json("http://127.0.0.1:%s/sync_list?token=%s" % (port, token))
        assert isinstance(sync.get("files"), list)


async def _collect_frames(port, token, want=2, timeout=15):
    """连上看端，收帧头 + 二进制画面；返回 (帧头列表, 二进制帧数, 总字节)"""
    import aiohttp

    headers, bins, total = [], 0, 0
    deadline = time.time() + timeout
    async with aiohttp.ClientSession() as s:
        async with s.ws_connect(
                "ws://127.0.0.1:%s/ws?role=viewer&token=%s" % (port, token)) as ws:
            while bins < want and time.time() < deadline:
                left = max(0.5, deadline - time.time())
                try:
                    msg = await asyncio.wait_for(ws.receive(), timeout=left)
                except asyncio.TimeoutError:
                    break
                if msg.type == aiohttp.WSMsgType.TEXT:
                    try:
                        d = json.loads(msg.data)
                    except Exception:
                        continue
                    if d.get("type") == "frame":
                        headers.append(d)
                elif msg.type == aiohttp.WSMsgType.BINARY:
                    bins += 1
                    total += len(msg.data)
    return headers, bins, total


def test_viewer_receives_frames(lan_copy):
    """画面链路必须真的通：帧头带 agent、后面跟着 JPEG 字节。

    帧头缺 agent 时，手机端会把它当成「别的设备的画面」整帧丢掉，屏幕一片黑；
    这个用例就是钉住这个契约。
    """
    with demo_server(lan_copy) as (port, token):
        headers, bins, total = asyncio.run(_collect_frames(port, token))
        assert bins >= 2, "15 秒内只收到 %d 帧画面（推流链路可能断了）" % bins
        assert headers, "收到画面字节但没有帧头，手机端会丢掉这些帧"
        hdr = headers[-1]
        assert hdr.get("agent"), "帧头里没有 agent，手机端会丢弃画面：%r" % hdr
        assert hdr.get("source") == "screen"
        assert total > 0
