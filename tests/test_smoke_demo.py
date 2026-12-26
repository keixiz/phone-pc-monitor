"""端到端冒烟测试：用合成画面模式真起一个进程，验证服务能起来、页面能拿到。

不做界面断言（浏览器那层人工验），只保证"改完还能启动 + 关键接口有响应"，
CI 上跑一次大约 3 秒，能挡住 90% 的低级回归（导入错误、语法错误、路由写错）。
"""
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


def test_demo_mode_serves_health_and_page(lan_copy):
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
        health = None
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
                    health = _http_json("http://127.0.0.1:%s/health?token=%s" % (port, token))
                    break
                except Exception:
                    pass
            time.sleep(0.3)

        assert health is not None, "服务在 %s 秒内没有起来" % STARTUP_TIMEOUT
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
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
        out = proc.stdout.read() if proc.stdout else ""
        if proc.returncode not in (0, -15, 143):
            raise AssertionError("进程退出码 %s：\n%s" % (proc.returncode, out))
