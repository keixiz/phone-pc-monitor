"""第二批差距功能主程序集成测试：起真实 --demo 子进程，走真 HTTP 与 WebSocket 验证。

覆盖：
- 文-3 整文件夹 zip 下载（保留空目录、跳过符号链接、token 鉴权）
- 文-19 上传取消删除 .part（含路径越界防护与幂等）
- 文-5 下载 HTTP Range 206 续传验证（FileResponse 原生能力实证）
- 工-9 / 网-10 /diag_report 诊断报告与 token 脱敏
- 工-4 CLI（monitor-lan.py 入口 --doctor / --devices / --shot / --vdisplay 经 cli_remote）
- WS 双向白名单：device_ledger / stream_feedback→stream_stats / privacy_config /
  clipboard 校验去重 / window_list（全走 hub→agent→hub→viewer 真实链路）
"""
import asyncio
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
import urllib.parse
import zipfile

import pytest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


@pytest.fixture(scope="module")
def live_env(tmp_path_factory):
    root = str(tmp_path_factory.mktemp("batch2_env"))
    lan_dir = os.path.join(root, "lan")
    os.makedirs(lan_dir)
    src_lan = os.path.join(REPO_ROOT, "lan")
    for fn in os.listdir(src_lan):
        if fn.endswith(".py") or fn in ("config.example.json", "requirements.txt"):
            shutil.copy2(os.path.join(src_lan, fn), os.path.join(lan_dir, fn))
    shutil.copytree(os.path.join(src_lan, "static"), os.path.join(lan_dir, "static"))
    # 预置全新配置文件，避免读到仓库 lan/config.json 里的用户配置
    shutil.copy2(os.path.join(src_lan, "config.example.json"), os.path.join(lan_dir, "config.json"))
    with open(os.path.join(lan_dir, "config.json"), encoding="utf-8") as _f:
        _c = json.load(_f)
    _c["allow_commands"] = True  # 本测试环境专属，验证 CLI --exec 真实往返
    with open(os.path.join(lan_dir, "config.json"), "w", encoding="utf-8") as _f:
        json.dump(_c, _f)

    port = _free_port()
    proc = subprocess.Popen(
        [sys.executable, "monitor-lan.py", "--demo", "--no-guardian",
         "--host", "127.0.0.1", "--port", str(port)],
        cwd=lan_dir, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace")
    token = None
    try:
        deadline = time.time() + 30
        while time.time() < deadline:
            if proc.poll() is not None:
                out = proc.stdout.read() if proc.stdout else ""
                raise AssertionError("demo 服务启动即退出：\n" + out)
            try:
                with open(os.path.join(lan_dir, "config.json"), encoding="utf-8-sig") as f:
                    t = json.load(f).get("token")
                if t:
                    with urllib.request.urlopen(
                            "http://127.0.0.1:%d/health?token=%s" % (port, t), timeout=2) as r:
                        if r.status == 200:
                            token = t
                            break
            except Exception:
                pass
            time.sleep(0.3)
        assert token, "demo 服务 30 秒内未就绪"
        work_dir = os.path.join(root, "user_files")
        os.makedirs(work_dir)
        yield {
            "port": port, "token": token, "base": "http://127.0.0.1:%d" % port,
            "lan_dir": lan_dir, "work_dir": work_dir,
        }
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()


def _get(url, headers=None, timeout=30):
    req = url if isinstance(url, urllib.request.Request) else urllib.request.Request(url, headers=headers or {})
    return urllib.request.urlopen(req, timeout=timeout)


def test_folder_download_zip_preserves_empty_and_skips_symlinks(live_env, tmp_path):
    base, token = live_env["base"], live_env["token"]
    d = tmp_path / "打包目录"
    (d / "空子目录").mkdir(parents=True)
    (d / "内层").mkdir()
    (d / "内层" / "a.txt").write_text("你好，文件", encoding="utf-8")
    (d / "readme.txt").write_text("root file", encoding="utf-8")
    outside = tmp_path / "outside_secret"
    outside.mkdir()
    (outside / "secret.txt").write_text("should not leak", encoding="utf-8")
    os.symlink(str(outside), str(d / "外链目录"))          # 符号链接目录：跳过
    os.symlink(str(outside / "secret.txt"), str(d / "外链文件.txt"))  # 符号链接文件：跳过
    (d / ".残留-1.txt.part").write_text("partial", encoding="utf-8")  # .part 跳过

    url = "%s/folder_download?token=%s&path=%s" % (base, token, urllib.parse.quote(str(d)))
    with _get(url) as r:
        assert r.status == 200
        data = r.read()
        cd = r.headers.get("Content-Disposition", "")
        assert "attachment" in cd
    zf = zipfile.ZipFile(io.BytesIO(data))
    names = zf.namelist()
    assert "readme.txt" in names
    assert "内层/a.txt" in names or "内层\\a.txt" in names
    assert "空子目录/" in names, "空目录必须保留为 zip 目录条目: %r" % names
    assert "secret.txt" not in names and not any("外链" in n for n in names), "符号链接不得打包"
    assert not any(n.endswith(".part") for n in names)
    assert zf.read("readme.txt") == b"root file"

    # 鉴权与错误目录
    with pytest.raises(urllib.error.HTTPError) as ei:
        _get("%s/folder_download?token=wrong&path=%s" % (base, urllib.parse.quote(str(d))))
    assert ei.value.code == 401
    with pytest.raises(urllib.error.HTTPError) as ei:
        _get("%s/folder_download?token=%s&path=%s" % (
            base, token, urllib.parse.quote(str(tmp_path / "不存在目录"))))
    assert ei.value.code == 404


def test_upload_cancel_removes_part_and_blocks_traversal(live_env):
    base, token = live_env["base"], live_env["token"]
    wdir = live_env["work_dir"]
    fname = "cancel_me.bin"
    chunk = b"x" * 4096
    req = urllib.request.Request(
        "%s/upload_chunk?token=%s&dir=%s&name=%s&offset=0&total=65536" % (
            base, token, urllib.parse.quote(wdir), fname),
        data=chunk, method="POST", headers={"Content-Length": str(len(chunk))})
    with _get(req) as r:
        body = json.loads(r.read().decode())
    assert body["ok"] is True and body["offset"] == 4096 and body["done"] is False

    part_files = [f for f in os.listdir(wdir) if f.endswith(".part")]
    assert len(part_files) == 1
    part_basename = os.path.basename(part_files[0])  # 例如 .cancel_me.bin.part

    # 契约：POST form 传参，cancel 按上传时相同的 name 调用（name=cancel_me.bin）
    form_data = urllib.parse.urlencode({"dir": wdir, "name": fname}).encode()
    req_c = urllib.request.Request(
        "%s/upload_cancel?token=%s" % (base, token),
        data=form_data, method="POST",
        headers={"Content-Type": "application/x-www-form-urlencoded"})
    with urllib.request.urlopen(req_c, timeout=10) as r:
        res = json.loads(r.read().decode())
    assert res["ok"] is True and res["removed"] is True
    assert not [f for f in os.listdir(wdir) if f.endswith(".part")]

    # 幂等：再取消一次 removed=False
    with _get("%s/upload_cancel?token=%s&dir=%s&name=%s" % (
            base, token, urllib.parse.quote(wdir), fname)) as r:
        res = json.loads(r.read().decode())
    assert res["ok"] is True and res["removed"] is False

    # 路径穿越防护
    evil_out = os.path.join(wdir, "..", ".evil.part")
    with open(evil_out, "wb") as f:
        f.write(b"do not touch")
    try:
        with _get("%s/upload_cancel?token=%s&dir=%s&name=%s&sub=%s" % (
                base, token, urllib.parse.quote(wdir), "..%2F..%2Fevil",
                urllib.parse.quote("../.."))) as r:
            # 即便业务返回 ok，外部目录的 .part 绝不能被删
            pass
    except urllib.error.HTTPError:
        pass
    assert os.path.isfile(evil_out)


def test_file_download_supports_http_range_resume(live_env):
    base, token = live_env["base"], live_env["token"]
    p = os.path.join(live_env["work_dir"], "range_test.bin")
    raw = bytes(range(256)) * 8  # 2048 字节可识别内容
    with open(p, "wb") as f:
        f.write(raw)
    with _get("%s/file_download?token=%s&path=%s" % (base, token, urllib.parse.quote(p)),
              headers={"Range": "bytes=100-199"}) as r:
        assert r.status == 206, "FileResponse 应支持 HTTP Range 断点续传"
        assert r.read() == raw[100:200]
        cr = r.headers.get("Content-Range", "")
        assert cr.startswith("bytes 100-199/2048")


def test_diag_report_and_no_token_leak(live_env):
    base, token = live_env["base"], live_env["token"]
    with _get("%s/diag_report?token=%s" % (base, token)) as r:
        assert r.status == 200
        text = r.read().decode("utf-8")
    assert "诊断" in text and len(text) > 200
    assert token not in text, "诊断报告绝不能明文包含访问 token"


def test_cli_entry_devices_shot_vdisplay(live_env, tmp_path):
    lan_dir = live_env["lan_dir"]
    script = os.path.join(lan_dir, "monitor-lan.py")
    base, token = live_env["base"], live_env["token"]

    # --devices：验证在单实例锁之前执行且不挤掉现有服务
    r = subprocess.run(
        [sys.executable, script, "--devices", "--url=" + base, "--token=" + token, "--timeout=10"],
        cwd=str(tmp_path), capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, "stdout=%s stderr=%s" % (r.stdout, r.stderr)

    # --shot：真实从 WS 收一帧 JPEG 落地
    out_png = str(tmp_path / "cli_shot.jpg")
    r = subprocess.run(
        [sys.executable, script, "--shot", out_png, "--url=" + base, "--token=" + token],
        cwd=str(tmp_path), capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, "stdout=%s stderr=%s" % (r.stdout, r.stderr)
    assert os.path.isfile(out_png) and os.path.getsize(out_png) > 100
    with open(out_png, "rb") as f:
        magic = f.read(2)
    assert magic == b"\xff\xd8", "保存的画面应为 JPEG"

    # --exec：开启 allow_commands 后真实执行并回传输出（带 --timeout 参数验证透传）
    r = subprocess.run(
        [sys.executable, script, "--exec", "echo WIRING_EXEC_OK_7788",
         "--url=" + base, "--token=" + token, "--timeout=15"],
        cwd=str(tmp_path), capture_output=True, text=True, timeout=30)
    assert r.returncode == 0 and "WIRING_EXEC_OK_7788" in r.stdout, (
        "rc=%s stdout=%s stderr=%s" % (r.returncode, r.stdout, r.stderr))

    # 裸 --shot 配合 --out 指定输出路径也应生效
    out2 = str(tmp_path / "shot_by_out.jpg")
    r = subprocess.run(
        [sys.executable, script, "--shot", "--out=" + out2, "--url=" + base, "--token=" + token],
        cwd=str(tmp_path), capture_output=True, text=True, timeout=30)
    assert r.returncode == 0 and os.path.isfile(out2), "rc=%s stdout=%s stderr=%s" % (r.returncode, r.stdout, r.stderr)

    # --doctor 本地检查（无需联网也能在超时保护内完成）
    r = subprocess.run(
        [sys.executable, script, "--doctor", "--out", str(tmp_path / "doc.txt")],
        cwd=str(tmp_path), capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, "stdout=%s stderr=%s" % (r.stdout, r.stderr)
    assert os.path.isfile(str(tmp_path / "doc.txt"))


async def _ws_exchange_test(live_env):
    import aiohttp

    url = "ws://127.0.0.1:%d/ws?role=viewer&token=%s" % (live_env["port"], live_env["token"])
    got = {}

    async with aiohttp.ClientSession() as sess:
        async with sess.ws_connect(url, heartbeat=15) as ws:
            # 先收建连初始消息，验证自动下发 device_ledger
            initial_types = set()
            deadline = time.time() + 5
            while time.time() < deadline and "device_ledger" not in initial_types:
                try:
                    msg = await asyncio.wait_for(ws.receive(), timeout=0.5)
                except asyncio.TimeoutError:
                    continue
                if msg.type == aiohttp.WSMsgType.TEXT:
                    d = json.loads(msg.data)
                    if d.get("type"):
                        initial_types.add(d["type"])
                        got.setdefault(d["type"], []).append(d)
            assert "device_ledger" in initial_types, "连接建立应自动收到设备台账"

            async def send_and_collect(payload, want_types, timeout_s=6):
                await ws.send_json(payload)
                found = []
                dl = time.time() + timeout_s
                while time.time() < dl and not all(t in [x.get("type") for x in found] for t in want_types):
                    try:
                        msg = await asyncio.wait_for(ws.receive(), timeout=0.5)
                    except asyncio.TimeoutError:
                        continue
                    if msg.type == aiohttp.WSMsgType.TEXT:
                        d = json.loads(msg.data)
                        if d.get("type") in want_types or d.get("type") == "toast":
                            found.append(d)
                return found

            # 1) 台账备注更新（hub 直处理分支）
            res = await send_and_collect(
                {"type": "ledger_update", "name": "测试电脑A", "note": "书房备注"},
                ["device_ledger"])
            ledgers = [x for x in res if x.get("type") == "device_ledger"]
            assert ledgers, "ledger_update 后应收到 device_ledger"
            items = ledgers[-1]["items"]
            assert any(i["name"] == "测试电脑A" and i["note"] == "书房备注" for i in items)

            # 2) 画质自适应闭环反馈 → stream_stats 下发（hub→agent→hub→viewer）
            # 可能先撞上后台周期广播的旧快照（RTT 尚未写入），循环反馈直到拿到包含本次 RTT 的快照
            ss = []
            dl_fb = time.time() + 6.0
            while time.time() < dl_fb:
                res = await send_and_collect(
                    {"type": "stream_feedback", "rtt": 96.5, "recv_fps": 3.0, "kbps": 800.0},
                    ["stream_stats"], timeout_s=1.5)
                cand = [x for x in res if x.get("type") == "stream_stats" and float(x.get("rtt_p50") or 0) > 0]
                if cand:
                    ss = cand
                    break
            assert ss, "发送 stream_feedback 后应收到带有效 RTT 统计的 stream_stats"
            last_ss = ss[-1]
            assert "hint" in last_ss and "quality" in last_ss and "rtt_p95" in last_ss
            assert last_ss["rtt_p50"] > 0

            # 3) 隐私配置查询与设置
            res = await send_and_collect(
                {"type": "privacy_config", "auto_blackout": False, "lock_disconnect": True},
                ["privacy_state"])
            ps = [x for x in res if x.get("type") == "privacy_state"]
            assert ps and ps[-1]["lock_disconnect"] is True and ps[-1]["auto_blackout"] is False
            await send_and_collect({"type": "privacy_config", "lock_disconnect": False}, ["privacy_state"])

            # 4) 剪贴板文本校验（空文本拒绝并回提示）
            res = await send_and_collect({"type": "clipboard", "text": ""}, ["toast"], timeout_s=4)
            toasts = [x.get("text", "") for x in res if x.get("type") == "toast"]
            assert any("剪贴板" in t for t in toasts), "空剪贴板文本应被拒绝并提示: %r" % toasts

            # 5) 窗口枚举跨 hub 白名单往返
            res = await send_and_collect({"type": "window_list"}, ["window_list"], timeout_s=6)
            wl = [x for x in res if x.get("type") == "window_list"]
            assert wl and isinstance(wl[-1].get("windows"), list)


def test_ws_batch2_routes_end_to_end(live_env):
    asyncio.run(_ws_exchange_test(live_env))


def test_cli_download_vdisplay_and_diag(live_env, tmp_path):
    script = os.path.join(live_env["lan_dir"], "monitor-lan.py")
    base, token = live_env["base"], live_env["token"]

    remote_f = str(tmp_path / "远端文件中文.txt")
    with open(remote_f, "w", encoding="utf-8") as f:
        f.write("下载内容校验ABC\n" * 20)
    local_out = str(tmp_path / "本地保存中文.txt")
    r = subprocess.run(
        [sys.executable, script, "--download=" + remote_f, "--out=" + local_out,
         "--url=" + base, "--token=" + token, "--timeout=12"],
        cwd=str(tmp_path), capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, "stdout=%s stderr=%s" % (r.stdout, r.stderr)
    assert open(local_out, encoding="utf-8").read() == open(remote_f, encoding="utf-8").read()

    r = subprocess.run(
        [sys.executable, script, "--vdisplay=status", "--url=" + base, "--token=" + token],
        cwd=str(tmp_path), capture_output=True, text=True, timeout=30)
    assert r.returncode == 0 and "vdisplay_state" in r.stdout

    diag_out = str(tmp_path / "diag_out.txt")
    r = subprocess.run(
        [sys.executable, script, "--diag", "--out=" + diag_out, "--url=" + base, "--token=" + token],
        cwd=str(tmp_path), capture_output=True, text=True, timeout=30)
    assert r.returncode == 0 and os.path.isfile(diag_out)
    assert token not in open(diag_out, encoding="utf-8").read()
