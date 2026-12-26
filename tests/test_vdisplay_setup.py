"""驱动自动安装测试：winget/ZIP 两条路径、降级逻辑、Zip-Slip 防护、INF 解析、权限分支、消息路由。

所有下载和命令执行都通过 hooks 打桩，绝不触网、不在 CI 上执行任何真实安装命令。
"""
import io
import json
import os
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
         "pnputil": lambda: r"C:\Windows\System32\pnputil.exe"}
    h.update(hooks or {})
    inst = vd.DriverInstaller(be or FakeBackend(), hooks=h, work_dir="/tmp/vd_test_work")
    # 测试里不真 sleep，避免 _poll_virtual_ready 空等 20 秒
    inst._poll_virtual_ready = lambda timeout=20: inst.has_virtual_output()
    return inst


# ---------------- 命令与参数构造 ----------------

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
    for _ in range(40):
        if not inst.snapshot()["running"]:
            break
        time.sleep(0.05)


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
