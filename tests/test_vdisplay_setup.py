"""驱动自动安装测试：winget/ZIP 两条路径、降级逻辑、Zip-Slip 防护、INF 解析、权限分支、消息路由。

所有下载和命令执行都通过 hooks 打桩，绝不触网、不在 CI 上执行任何真实安装命令。
"""
import io
import json
import os
import shutil
import zipfile

import pytest


SAMPLE_INF = r"""
; Installation inf for Virtual Display Driver
[Version]
Signature="$Windows NT$"
Class=Display
ClassGUID={4D36E968-E325-11CE-BFC1-08002BE10318}

; ; Root\FakeCommentedHwid —— 这行是注释，绝不能被解析成硬件 ID
[Manufacturer]
%MfgName%=Standard,NTamd64

[Standard.NTamd64]
%DeviceDesc%=MyInstall, Root\TestVDD123 ; 真正硬件 ID 在逗号后面

[Strings]
MfgName="Test Virtual Drivers"
DeviceDesc="Test Virtual Display"
"""


def make_driver_zip_bytes(inf_name="driver/MttVDD.inf", inf_text=SAMPLE_INF, extra=None):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(inf_name, inf_text)
        zf.writestr("driver/MttVDD.dll", b"fake-binary-content")
        if extra:
            for k, v in extra.items():
                zf.writestr(k, v)
    return buf.getvalue()


class FakeBackend:
    def __init__(self, virtual_present=False):
        self.virtual_present = virtual_present

    def list_outputs(self):
        return [{"name": r"\\.\DISPLAY2", "is_virtual": True, "active": False}] if self.virtual_present else []


def make_installer(vd, be=None, admin=True, winget="/fake/winget.exe", hooks=None):
    h = {"is_admin": lambda: admin, "find_winget": lambda: winget,
         "platform_check": lambda: "win32", "machine": lambda: "AMD64",
         "os_build": lambda: 19045,
         "bundled_zip": lambda: None,  # 默认隔离内置包；测离线兜底时单独覆盖
         "create_devnode": lambda hwid: True,
         "find_devnode": lambda hwid: False,
         "bind_driver": lambda hwid, inf: (True, "ok"),
         "driver_status": lambda hwid: {"found": False, "started": False, "problem": 0},
         "pnputil": lambda: r"C:\Windows\System32\pnputil.exe"}
    h.update(hooks or {})
    inst = vd.DriverInstaller(be or FakeBackend(), hooks=h, work_dir="/tmp/vd_test_work")
    # 测试里不真 sleep，避免 _poll_virtual_ready 空等 20 秒
    inst._poll_virtual_ready = lambda timeout=20: inst.has_virtual_output()
    return inst


# ---------------- 命令与参数构造 ----------------

def _wait_install_done(inst, timeout=15.0):
    """按截止时间轮询安装线程结束（完成即提前退出，避免 CI 慢机固定短轮询竞态）。"""
    import time as _t
    deadline = _t.monotonic() + timeout
    while _t.monotonic() < deadline:
        if not inst.snapshot()["running"]:
            return True
        _t.sleep(0.05)
    return not inst.snapshot()["running"]


def test_winget_args_are_silent_and_exact(mon):
    vds = mon._vds
    args = vds.winget_install_args("winget.exe")
    assert "--id" in args and vds.WINGET_ID in args
    assert "-e" in args and "--silent" in args
    assert "--accept-package-agreements" in args and "--accept-source-agreements" in args
    assert "--disable-interactivity" in args


def test_pnputil_args(mon):
    vds = mon._vds
    args = vds.pnputil_install_args(r"C:\pnputil.exe", r"C:\pkg\a.inf")
    assert args == [r"C:\pnputil.exe", "/add-driver", r"C:\pkg\a.inf", "/install"]


def test_winget_return_codes(mon):
    vds = mon._vds
    assert vds.is_winget_ok_returncode(0)
    assert vds.is_winget_ok_returncode(vds.WINGET_ALREADY_INSTALLED)
    assert not vds.is_winget_ok_returncode(1)


# ---------------- INF 解析 ----------------

def test_parse_inf_ignores_comments_and_finds_root_id(mon):
    hwid = mon._vds.parse_inf_hardware_id(SAMPLE_INF)
    assert hwid == r"Root\TestVDD123", hwid


def test_parse_inf_returns_none_when_missing(mon):
    assert mon._vds.parse_inf_hardware_id("[Version]\nClass=Display") is None
    assert mon._vds.parse_inf_hardware_id("") is None


# ---------------- Zip Slip 防护 ----------------

@pytest.mark.parametrize("evil_name", [
    "../outside.dll",
    "driver/../../outside.dll",
    "/abs/evil.dll",
    "C:/windows/system32/evil.dll",
    r"C:\evil.dll",
])
def test_zip_slip_blocked(tmp_path, evil_name):
    # 直接导入模块（无需 monitor-lan 大依赖）
    import importlib.util
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    spec = importlib.util.spec_from_file_location(
        "vds_test_mod", os.path.join(here, "lan", "vdisplay_setup.py"))
    vds = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(vds)

    zp = tmp_path / "evil.zip"
    zp.write_bytes(make_driver_zip_bytes(extra={evil_name: b"pwned"}))
    with pytest.raises(vds.InstallError):
        vds.safe_extract_zip(str(zp), str(tmp_path / "out"))
    assert not (tmp_path / "outside.dll").exists()


def test_normal_zip_extracts(tmp_path):
    import importlib.util
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    spec = importlib.util.spec_from_file_location(
        "vds_test_mod2", os.path.join(here, "lan", "vdisplay_setup.py"))
    vds = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(vds)
    zp = tmp_path / "ok.zip"
    zp.write_bytes(make_driver_zip_bytes())
    files = vds.safe_extract_zip(str(zp), str(tmp_path / "out"))
    assert len(files) == 2 and any(f.endswith(".inf") for f in files)


# ---------------- 资产挑选与 INF 优先级 ----------------

def test_choose_driver_asset_prefers_driver_zip_over_control_app(mon):
    rel = [{
        "tag_name": "v26.1", "draft": False, "prerelease": False,
        "assets": [
            {"name": "VirtualDriverControl-26.1.zip", "browser_download_url": "https://x/control.zip", "size": 100},
            {"name": "VirtualDisplayDriver-arm64.zip", "browser_download_url": "https://x/arm.zip", "size": 100},
            {"name": "VDD-Driver-x64.zip", "browser_download_url": "https://x/drv.zip", "size": 200},
        ],
    }]
    a = mon._vds.choose_driver_asset(rel)
    assert a is not None and a["url"] == "https://x/drv.zip"


def test_choose_driver_asset_skips_prerelease(mon):
    assert mon._vds.choose_driver_asset([{
        "tag_name": "rc", "prerelease": True,
        "assets": [{"name": "driver.zip", "browser_download_url": "https://x/a.zip"}],
    }]) is None


def test_find_inf_file_prefers_vdd_over_usb(mon):
    files = ["/p/usbdisplay/usb.inf", "/p/vdd/MttVDD.inf"]
    assert mon._vds.find_inf_file(files).endswith("MttVDD.inf")


# ---------------- 安装器流程状态机 ----------------

def test_already_installed_is_idempotent(mon, tmp_path):
    vds = mon._vds
    called = []
    be = FakeBackend(virtual_present=True)
    inst = make_installer(vds, be=be, hooks={"run": lambda c, t: called.append(c)})
    inst.work_dir = str(tmp_path)
    accepted, msg, need = inst.start()
    assert not accepted and not need and "已经装好" in msg
    assert called == []


def test_non_admin_requires_elevation_choice(mon, tmp_path):
    vds = mon._vds
    ran = []
    be = FakeBackend()
    inst = make_installer(vds, be=be, admin=False, hooks={"run": lambda c, t: ran.append(c)})
    inst.work_dir = str(tmp_path)
    accepted, msg, need = inst.start(allow_uac=False)
    assert accepted and need
    assert inst.state == "need_elevation" and "管理员身份运行" in msg
    assert ran == []  # 非管理员不能直接静默跑 winget/pnputil


def test_non_windows_fails_cleanly(mon, tmp_path):
    vds = mon._vds
    inst = make_installer(vds, hooks={"platform_check": lambda: "linux"})
    inst.work_dir = str(tmp_path)
    ok, msg = inst._install_sync()
    assert not ok and "仅支持 Windows" in msg


def test_arm64_arch_rejected_with_clear_message(mon, tmp_path):
    vds = mon._vds
    inst = make_installer(vds, hooks={"machine": lambda: "ARM64"})
    inst.work_dir = str(tmp_path)
    ok, msg = inst._install_sync()
    assert not ok and "ARM64" in msg


def test_winget_success_path(mon, tmp_path):
    vds = mon._vds
    be = FakeBackend()
    cmds = []

    def fake_run(cmd, timeout):
        cmds.append(cmd)
        be.virtual_present = True  # winget 装完后设备出现
        return 0, "Successfully installed"

    inst = make_installer(vds, be=be, winget="/usr/bin/winget", hooks={"run": fake_run})
    inst.work_dir = str(tmp_path)
    ok, msg = inst._install_sync()
    assert ok and "winget" in msg
    assert len(cmds) == 1 and vds.WINGET_ID in cmds[0]


def test_winget_failure_falls_back_to_zip_and_installs_via_setupapi_and_pnputil(mon, tmp_path):
    vds = mon._vds
    be = FakeBackend()
    run_calls = []
    devnodes = []
    downloads = []

    def fake_run(cmd, timeout):
        run_calls.append(cmd)
        if vds.WINGET_ID in cmd:
            return -1, "winget source failed"  # winget 失败
        # pnputil 调用
        be.virtual_present = True
        return 0, "Driver package installed"

    def fake_download(url, dest, timeout):
        downloads.append(url)
        with open(dest, "wb") as f:
            f.write(make_driver_zip_bytes())
        return os.path.getsize(dest)

    def fake_devnode(hwid):
        devnodes.append(hwid)
        return True

    hooks = {
        "run": fake_run, "download": fake_download, "create_devnode": fake_devnode,
        "fetch_json": lambda url, t: [{
            "tag_name": "v1", "assets": [{"name": "driver-x64.zip",
                                          "browser_download_url": "https://example.test/drv.zip"}],
        }],
    }
    inst = make_installer(vds, be=be, winget="/fake/winget", hooks=hooks)
    inst.work_dir = str(tmp_path)
    progresses = []
    inst.add_listener(lambda s: progresses.append((s["percent"], s["state"])))

    ok, msg = inst._install_sync(force_zip=False)
    assert ok, msg
    assert len(downloads) == 1  # 确实降级去下载了 ZIP
    assert devnodes == [r"Root\TestVDD123"]  # 用 INF 里的硬件 ID 建了设备节点
    assert any("pnputil" in c[0] for c in run_calls if c)  # 调了系统 pnputil
    assert any(st == "running" for _, st in progresses)  # 有进度回调
    pcts = [p[0] for p in progresses]
    assert pcts == sorted(pcts), "进度百分比必须单调不减"


def test_zip_install_fails_cleanly_on_download_error(mon, tmp_path):
    vds = mon._vds

    def bad_dl(url, dest, timeout):
        raise RuntimeError("网络连接超时")

    hooks = {
        "download": bad_dl,
        "fetch_json": lambda u, t: [{"tag_name": "v1", "assets": [
            {"name": "driver.zip", "browser_download_url": "https://example.test/d.zip"}]}],
    }
    inst = make_installer(vds, winget=None, hooks=hooks)
    inst.work_dir = str(tmp_path)
    ok, msg = inst._install_sync(force_zip=True)
    assert not ok and "下载失败" in msg and "网络连接超时" in msg


def test_zip_install_blocks_malicious_zip_before_creating_devnode(mon, tmp_path):
    vds = mon._vds
    devnodes = []

    def fake_dl(url, dest, timeout):
        with open(dest, "wb") as f:
            f.write(make_driver_zip_bytes(extra={"../evil.sys": b"x"}))
        return 100

    hooks = {
        "download": fake_dl, "create_devnode": lambda h: devnodes.append(h),
        "fetch_json": lambda u, t: [{"tag_name": "v1", "assets": [
            {"name": "driver.zip", "browser_download_url": "https://example.test/d.zip"}]}],
    }
    inst = make_installer(vds, winget=None, hooks=hooks)
    inst.work_dir = str(tmp_path)
    ok, msg = inst._install_sync(force_zip=True)
    assert not ok and "安全检查" in msg
    assert devnodes == []  # 恶意包绝不能进入建节点步骤


def test_concurrent_start_is_rejected(mon, tmp_path):
    vds = mon._vds
    import threading
    gate = threading.Event()

    def slow_fetch(url, t):
        gate.wait(timeout=2)
        return []

    inst = make_installer(vds, winget=None, hooks={"fetch_json": slow_fetch})
    inst.work_dir = str(tmp_path)
    accepted, _, _ = inst.start(force_zip=True)
    assert accepted
    accepted2, msg2, _ = inst.start(force_zip=True)
    assert not accepted2 and "正在安装中" in msg2
    gate.set()
    import time
    _wait_install_done(inst, timeout=15.0)


# ---------------- 端到端：协议经 hub 转发 ----------------

def test_install_status_roundtrip_over_websocket(lan_copy):
    import asyncio
    import aiohttp
    from test_smoke_demo import demo_server

    async def go(port, token):
        url = "ws://127.0.0.1:%s/ws?role=viewer&token=%s" % (port, token)
        async with aiohttp.ClientSession() as sess:
            async with sess.ws_connect(url, timeout=aiohttp.ClientWSTimeout(ws_close=10)) as ws:
                await ws.send_json({"type": "vdisplay_install_status"})
                deadline = asyncio.get_running_loop().time() + 8
                seen = []
                while asyncio.get_running_loop().time() < deadline:
                    msg = await asyncio.wait_for(ws.receive(), timeout=5)
                    if msg.type == aiohttp.WSMsgType.TEXT:
                        d = json.loads(msg.data)
                        seen.append(d.get("type"))
                        if d.get("type") == "vdisplay_install_progress":
                            assert "state" in d and "percent" in d and "running" in d
                            return
                raise AssertionError("未收到安装进度回包，收到消息类型: %s" % seen)

    with demo_server(lan_copy) as (port, token):
        asyncio.run(go(port, token))


# ---------------- v4.16 新增：UTF-16 INF、内置离线包、非 API 下载、UAC 提权链路 ----------------

REAL_INF_SAMPLE = (
    "; MttVDD.inf\r\n[Version]\r\nSignature=\"$Windows NT$\"\r\nClass = Display\r\n"
    "[Manufacturer]\r\n%ManufacturerName%=Standard,NTamd64\r\n"
    "[Standard.NTamd64]\r\n"
    "%DeviceName%=MyDevice_Install, Root\\MttVDD ; TODO: edit hw-id\r\n"
    "%DeviceName%=MyDevice_Install, MttVDD\r\n"
    "[Strings]\r\nManufacturerName=\"MikeTheTech\"\r\n"
)


@pytest.mark.parametrize("enc,bom", [
    ("utf-16-le", b"\xff\xfe"),
    ("utf-16-le", b""),  # 无 BOM 的 UTF-16LE（靠 NUL 占比识别）
    ("utf-16-be", b"\xfe\xff"),
    ("utf-8-sig", b""),
    ("gbk", b""),
])
def test_read_inf_text_handles_multiple_encodings(tmp_path, enc, bom):
    import importlib.util
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    spec = importlib.util.spec_from_file_location(
        "vds_enc", os.path.join(here, "lan", "vdisplay_setup.py"))
    vds = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(vds)
    p = tmp_path / "MttVDD.inf"
    p.write_bytes(bom + REAL_INF_SAMPLE.encode(enc))
    txt = vds.read_inf_text(str(p))
    assert vds.parse_inf_hardware_id(txt) == r"Root\MttVDD"


def test_parse_inf_handles_embedded_nul_bytes(mon):
    # 即使外部传入了带 NUL 的字符串也做兜底清理
    dirty = REAL_INF_SAMPLE.replace("Root\\MttVDD", "R\x00o\x00o\x00t\x00\\\x00MttVDD")
    # 模拟完整 UTF-16 被 utf-8 误读的形态（每个字符间插 NUL）
    misread = "\x00".join(list(REAL_INF_SAMPLE))
    assert mon._vds.parse_inf_hardware_id(misread) == r"Root\MttVDD"


def test_bundled_official_zip_is_valid_signed_driver_and_parses_hwid(tmp_path):
    import importlib.util
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    spec = importlib.util.spec_from_file_location(
        "vds_bundled", os.path.join(here, "lan", "vdisplay_setup.py"))
    vds = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(vds)
    bz = vds.default_bundled_driver_zip()
    assert bz and os.path.isfile(bz), "内置离线驱动包 lan/drivers_vdd/vdd-x64.zip 必须存在"
    files = vds.safe_extract_zip(bz, str(tmp_path / "out"))
    names = [os.path.basename(f) for f in files]
    assert "MttVDD.inf" in names and "MttVDD.cat" in names and "MttVDD.dll" in names
    inf = vds.find_inf_file(files)
    assert inf and inf.endswith("MttVDD.inf")
    txt = vds.read_inf_text(inf)
    assert vds.parse_inf_hardware_id(txt) == r"Root\MttVDD"


def test_bundled_zip_found_inside_meipass(tmp_path, monkeypatch):
    import importlib.util
    import sys as _sys
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    spec = importlib.util.spec_from_file_location(
        "vds_mei", os.path.join(here, "lan", "vdisplay_setup.py"))
    vds = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(vds)
    real_bz = vds.default_bundled_driver_zip()
    fake_mei = tmp_path / "_MEI12345"
    sub = fake_mei / "drivers_vdd"
    sub.mkdir(parents=True)
    shutil.copy2(real_bz, str(sub / "vdd-x64.zip"))
    monkeypatch.setattr(_sys, "_MEIPASS", str(fake_mei), raising=False)
    assert vds.default_bundled_driver_zip() == str(sub / "vdd-x64.zip")


def test_choose_driver_asset_rejects_audio_and_x86(mon):
    # 复刻官方 25.7.23 资产（只有 audio x86、display x86、display arm64）→ 不选任何错误包
    r_257 = [{
        "tag_name": "25.7.23", "prerelease": False,
        "assets": [
            {"name": "VDD.Control.25.7.23.zip", "browser_download_url": "https://x/c.zip", "size": 1},
            {"name": "VirtualAudioDriver-x86.Driver.Only.zip", "browser_download_url": "https://x/a.zip", "size": 1},
            {"name": "VirtualDisplayDriver-ARM64.Driver.Only.zip", "browser_download_url": "https://x/ar.zip", "size": 1},
            {"name": "VirtualDisplayDriver-x86.Driver.Only.zip", "browser_download_url": "https://x/x86.zip", "size": 1},
        ],
    }]
    assert mon._vds.choose_driver_asset(r_257) is None
    # 当列表里随后还有 25.5.2（含 Signed-Driver-v24.12.24-x64.zip）时自动选中它
    r_255 = [{
        "tag_name": "25.5.2", "prerelease": False,
        "assets": [
            {"name": "Signed-Driver-v24.12.24-ARM64.zip", "browser_download_url": "https://x/ar64.zip", "size": 1},
            {"name": "Signed-Driver-v24.12.24-x64.zip", "browser_download_url": "https://x/ok64.zip", "size": 1},
        ],
    }]
    a = mon._vds.choose_driver_asset(r_257 + r_255)
    assert a and a["name"] == "Signed-Driver-v24.12.24-x64.zip"


def test_parse_assets_from_expanded_html_and_web_channel_avoids_api(mon, tmp_path):
    vds = mon._vds
    html = """
    <div><a href="/VirtualDrivers/Virtual-Display-Driver/releases/download/26.12.3/VirtualDisplayDriver-ARM64.Driver.Only.zip">arm</a></div>
    <div><a href="/VirtualDrivers/Virtual-Display-Driver/releases/download/26.12.3/VirtualDisplayDriver-x64.Driver.Only.zip">x64</a></div>
    <div><a href="/VirtualDrivers/Virtual-Display-Driver/releases/download/26.12.3/VirtualDisplayDriver-x64.Driver.Only.zip">dup</a></div>
    <div><a href="/VirtualDrivers/Virtual-Display-Driver/releases/download/26.12.3/VirtualDriverControl-2.0.1-x64.exe">ctrl</a></div>
    """
    assets = vds.parse_assets_from_expanded_html(html, "26.12.3")
    assert len(assets) == 3  # 去重后剩 3 个链接
    a = vds.choose_driver_asset([{"tag_name": "26.12.3", "assets": assets}])
    assert a and a["name"] == "VirtualDisplayDriver-x64.Driver.Only.zip"
    assert a["url"].startswith("https://github.com/VirtualDrivers/Virtual-Display-Driver/releases/download/26.12.3/")

    # 完整安装流程：web 通道能拿到资产时绝不调用 fetch_json API
    be = FakeBackend()
    calls = {"page": [], "api": 0, "dl": []}

    def fake_page(url, timeout):
        calls["page"].append(url)
        if url.endswith("releases/latest"):
            return "https://github.com/VirtualDrivers/Virtual-Display-Driver/releases/tag/26.12.3", ""
        assert "expanded_assets/26.12.3" in url
        return url, html

    def fake_api(url, timeout):
        calls["api"] += 1
        raise AssertionError("web 通道成功时不应请求 api.github.com")

    def fake_dl(url, dest, timeout):
        calls["dl"].append(url)
        assert url.endswith("VirtualDisplayDriver-x64.Driver.Only.zip")
        with open(dest, "wb") as f:
            f.write(make_driver_zip_bytes())
        return os.path.getsize(dest)

    def fake_run(cmd, timeout):
        be.virtual_present = True
        return 0, "ok"

    inst = make_installer(vds, be=be, winget=None, hooks={
        "fetch_page": fake_page, "fetch_json": fake_api, "download": fake_dl, "run": fake_run,
    })
    inst.work_dir = str(tmp_path)
    inst._poll_virtual_ready = lambda timeout=20: inst.has_virtual_output()
    ok, msg = inst._install_sync(force_zip=True)
    assert ok, msg
    assert calls["api"] == 0 and len(calls["dl"]) == 1


def test_web_channel_failure_falls_back_to_api(mon, tmp_path):
    vds = mon._vds
    be = FakeBackend()

    def bad_page(url, timeout):
        raise RuntimeError("github.com 连接超时")

    def good_api(url, timeout):
        return [{"tag_name": "v1", "assets": [
            {"name": "VirtualDisplayDriver-x64.Driver.Only.zip",
             "browser_download_url": "https://github.com/VirtualDrivers/Virtual-Display-Driver/releases/download/v1/VirtualDisplayDriver-x64.Driver.Only.zip",
             "size": 100}]}]

    def fake_dl(url, dest, timeout):
        with open(dest, "wb") as f:
            f.write(make_driver_zip_bytes())
        return 100

    def fake_run(cmd, timeout):
        be.virtual_present = True
        return 0, "ok"

    inst = make_installer(vds, be=be, winget=None, hooks={
        "fetch_page": bad_page, "fetch_json": good_api, "download": fake_dl, "run": fake_run,
    })
    inst.work_dir = str(tmp_path)
    inst._poll_virtual_ready = lambda timeout=20: inst.has_virtual_output()
    ok, msg = inst._install_sync(force_zip=True)
    assert ok, msg


def test_online_download_all_fail_falls_back_to_bundled_offline_zip(mon, tmp_path):
    import importlib.util
    vds = mon._vds
    # 用仓库真实内置 zip 作为 bundled_zip
    real_vds_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                "lan", "vdisplay_setup.py")
    spec = importlib.util.spec_from_file_location("vds_real_b", real_vds_path)
    vds_real = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(vds_real)
    bundled_path = vds_real.default_bundled_driver_zip()

    be = FakeBackend()
    devnodes = []

    def always_timeout(url, dest, timeout):
        raise RuntimeError("网络连接超时")

    def fake_run(cmd, timeout):
        be.virtual_present = True
        return 0, "ok"

    inst = make_installer(vds, be=be, winget=None, hooks={
        "download": always_timeout,
        "fetch_page": lambda u, t: (_ for _ in ()).throw(RuntimeError("网页打不开")),
        "fetch_json": lambda u, t: (_ for _ in ()).throw(RuntimeError("API 403 Forbidden")),
        "bundled_zip": lambda: bundled_path,
        "create_devnode": lambda h: devnodes.append(h) or True,
        "run": fake_run,
    })
    inst.work_dir = str(tmp_path)
    inst._poll_virtual_ready = lambda timeout=20: inst.has_virtual_output()
    ok, msg = inst._install_sync(force_zip=True)
    assert ok, msg
    assert devnodes == [r"Root\MttVDD"]  # 内置包解析出了正确的官方硬件 ID
    assert "内置" in msg


def test_existing_devnode_reused_without_duplicate(mon, tmp_path):
    vds = mon._vds
    be = FakeBackend()

    def fake_dl(url, dest, timeout):
        with open(dest, "wb") as f:
            f.write(make_driver_zip_bytes())
        return 100

    def bad_create(hwid):
        raise AssertionError("已有设备节点时不应重复创建")

    def fake_run(cmd, timeout):
        be.virtual_present = True
        return 0, "ok"

    inst = make_installer(vds, be=be, winget=None, hooks={
        "download": fake_dl, "create_devnode": bad_create,
        "find_devnode": lambda hwid: True,
        "fetch_json": lambda u, t: [{"tag_name": "v1", "assets": [
            {"name": "driver-x64.zip", "browser_download_url": "https://example.test/d.zip"}]}],
        "run": fake_run,
    })
    inst.work_dir = str(tmp_path)
    inst._poll_virtual_ready = lambda timeout=20: inst.has_virtual_output()
    ok, msg = inst._install_sync(force_zip=True)
    assert ok, msg


def test_pnp_problem_code_52_explained(mon, tmp_path):
    vds = mon._vds

    def fake_dl(url, dest, timeout):
        with open(dest, "wb") as f:
            f.write(make_driver_zip_bytes())
        return 100

    inst = make_installer(vds, be=FakeBackend(), winget=None, hooks={
        "download": fake_dl,
        "driver_status": lambda h: {"found": True, "started": False, "problem": 52},
        "run": lambda c, t: (0, "ok"),
        "fetch_json": lambda u, t: [{"tag_name": "v1", "assets": [
            {"name": "driver-x64.zip", "browser_download_url": "https://example.test/d.zip"}]}],
    })
    inst.work_dir = str(tmp_path)
    inst._poll_virtual_ready = lambda timeout=20: False
    ok, msg = inst._install_sync(force_zip=True)
    assert not ok and "52" in msg and "签名" in msg


def test_build_elevated_command_frozen_exe_and_source():
    import importlib.util
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    spec = importlib.util.spec_from_file_location(
        "vds_cmd", os.path.join(here, "lan", "vdisplay_setup.py"))
    vds = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(vds)

    exe_f, params_f, full_f = vds.build_elevated_command(
        "/tmp/job a.json", frozen=True, executable=r"D:\My Apps\phone-pc-monitor.exe")
    assert exe_f == r"D:\My Apps\phone-pc-monitor.exe"
    assert full_f == [exe_f, "--vdisplay-install-worker", os.path.abspath("/tmp/job a.json")]
    assert ".py" not in params_f and "--vdisplay-install-worker" in params_f
    assert '"D:' not in params_f  # exe 自身路径在 lpFile 不在 params

    exe_s, params_s, full_s = vds.build_elevated_command(
        "/tmp/job.json", frozen=False, executable="/usr/bin/python3", main_script="/src/lan/monitor-lan.py")
    assert exe_s == "/usr/bin/python3"
    assert full_s == ["/usr/bin/python3", "/src/lan/monitor-lan.py", "--vdisplay-install-worker", "/tmp/job.json"]
    assert "monitor-lan.py" in params_s and "--vdisplay-install-worker" in params_s


def test_uac_cancelled_1223_returns_need_elevation(mon, tmp_path):
    import time as _t
    vds = mon._vds
    inst = make_installer(vds, admin=False, hooks={
        "launch_runas": lambda exe, params, wd=None: (False, None, 1223),
    })
    inst.work_dir = str(tmp_path)
    inst.start(allow_uac=True)
    _wait_install_done(inst, timeout=15.0)
    snap = inst.snapshot()
    assert snap["state"] == "need_elevation"
    assert "「否」或关闭" in snap["message"]
    assert "1223" in snap["last_error"]


def test_uac_success_wrapper_consumes_atomic_status_file(mon, tmp_path):
    import time as _t
    vds = mon._vds
    seen = []

    def fake_launch(exe, params, wd=None):
        # 模拟已启动的子进程：找到 work_dir 里的 job 文件，读 status_file 并原子写入终态
        jobs = [os.path.join(wd, f) for f in os.listdir(wd) if f.startswith("install_job_")]
        assert jobs, "必须已生成 install_job_*.json"
        job = json.load(open(jobs[0], encoding="utf-8"))
        vds.write_json_atomic(job["status_file"], {
            "state": "success", "stage": "done", "message": "虚拟显示驱动安装成功（已识别到虚拟显示器）",
            "percent": 100, "running": False, "last_error": ""})
        return True, 99999, 0

    inst = make_installer(vds, admin=False, hooks={
        "launch_runas": fake_launch,
        "wait_process": lambda h, ms: True,  # 子进程立即结束
        "close_process": lambda h: None,
    })
    inst.work_dir = str(tmp_path)
    inst.add_listener(lambda s: seen.append(s["state"]))
    accepted, msg, _ = inst.start(allow_uac=True, force_zip=True)
    assert accepted
    _wait_install_done(inst, timeout=15.0)
    snap = inst.snapshot()
    assert snap["state"] == "success" and "安装成功" in snap["message"], snap
    assert "uac_wait" not in seen[-1:]


def test_uac_worker_exit_without_status_gives_actionable_error(mon, tmp_path):
    import time as _t
    vds = mon._vds
    inst = make_installer(vds, admin=False, hooks={
        "launch_runas": lambda exe, params, wd=None: (True, 12345, 0),
        "wait_process": lambda h, ms: True,
        "close_process": lambda h: None,
    })
    inst.work_dir = str(tmp_path)
    inst.start(allow_uac=True)
    _wait_install_done(inst, timeout=15.0)
    snap = inst.snapshot()
    assert snap["state"] == "failed" and "以管理员身份运行" in snap["message"]


def test_real_cli_worker_subprocess_accepted_and_writes_status(lan_copy, tmp_path):
    """真子进程验证：monitor-lan.py --vdisplay-install-worker 参数被正常识别执行，

    不再像旧版把 .py 当非法位置参数直接退出码 2 且不写任何状态文件。
    """
    import subprocess
    job_path = tmp_path / "job.json"
    status_path = tmp_path / "st" / "status.json"
    log_path = tmp_path / "st" / "install.log"
    job_path.write_text(json.dumps({
        "status_file": str(status_path), "log_file": str(log_path),
        "force_zip": True, "allow_winget": False,
    }), encoding="utf-8")
    proc = subprocess.run(
        [__import__("sys").executable, "monitor-lan.py", "--vdisplay-install-worker", str(job_path)],
        cwd=lan_copy, capture_output=True, text=True, errors="replace", timeout=60)
    assert proc.returncode != 2, f"argparse 拒绝了 worker 参数！stderr={proc.stderr[-500:]}"
    assert status_path.is_file(), f"worker 未生成状态文件。rc={proc.returncode} stderr={proc.stderr[-800:]}"
    d = json.loads(status_path.read_text(encoding="utf-8"))
    assert d["type"] == "vdisplay_install_progress"
    assert d["running"] is False
    # Linux 测试环境下预检返回「仅支持 Windows」失败，且状态被如实写入
    assert d["state"] == "failed" and "Windows" in d["message"]
    assert log_path.is_file() and "worker" in log_path.read_text(encoding="utf-8")
