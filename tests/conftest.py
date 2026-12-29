"""测试夹具：把 lan/ 复制到临时目录再导入，避免在仓库里生成 config.json / 日志。

模块在 import 阶段会执行 load_config()（可能写 config.json）、parse_args()（读 sys.argv），
所以在导入前必须把 argv 清干净、并把工作目录换成临时目录。
"""
import importlib.util
import os
import shutil
import sys

import pytest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LAN_DIR = os.path.join(REPO_ROOT, "lan")


def _copy_lan(dst):
    os.makedirs(dst, exist_ok=True)
    for name in ("monitor-lan.py", "vdisplay.py", "vdisplay_setup.py",
                 "adaptive.py", "ledger.py", "sys_tools.py", "cli_remote.py",
                 "quality_presets.py", "audio_codec.py", "lan_discovery.py",
                 "ime_probe.py", "service_install.py",
                 "config.example.json", "requirements.txt",
                 "h264_stream.py", "ink_trace.py", "screen_notice.py"):
        src = os.path.join(LAN_DIR, name)
        if os.path.isfile(src):
            shutil.copy2(src, os.path.join(dst, name))
    static_src = os.path.join(LAN_DIR, "static")
    if os.path.isdir(static_src):
        shutil.copytree(static_src, os.path.join(dst, "static"), dirs_exist_ok=True)
    vd_pkg_src = os.path.join(LAN_DIR, "drivers_vdd")
    if os.path.isdir(vd_pkg_src):
        shutil.copytree(vd_pkg_src, os.path.join(dst, "drivers_vdd"), dirs_exist_ok=True)
    return dst


@pytest.fixture(scope="session")
def lan_copy(tmp_path_factory):
    """一份可写的 lan/ 副本（整个测试会话共用，模块只会导入一次）"""
    return _copy_lan(str(tmp_path_factory.mktemp("lan")))


@pytest.fixture(scope="session")
def mon(lan_copy):
    """导入 monitor-lan.py 作为模块（文件名带横线，只能用 spec 导入）"""
    path = os.path.join(lan_copy, "monitor-lan.py")
    old_argv = sys.argv[:]
    old_cwd = os.getcwd()
    sys.argv = ["monitor-lan.py"]
    os.chdir(lan_copy)
    try:
        spec = importlib.util.spec_from_file_location("monitor_lan", path)
        module = importlib.util.module_from_spec(spec)
        sys.modules["monitor_lan"] = module
        spec.loader.exec_module(module)
    finally:
        sys.argv = old_argv
        os.chdir(old_cwd)
    return module
