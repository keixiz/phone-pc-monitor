"""service_install 独立单元测试（全程 dry_run 或 mock run_cmd，绝不真改系统服务）。"""
from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest


def _load_mod():
    path = Path(__file__).resolve().parent.parent / "lan" / "service_install.py"
    spec = importlib.util.spec_from_file_location("service_install_standalone_test", path)
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


si = _load_mod()


def _fake_runner(records: list, returncode: int = 0, stdout: str = "ok", stderr: str = ""):
    def run(cmd):
        records.append(list(cmd))
        return subprocess.CompletedProcess(cmd, returncode=returncode, stdout=stdout, stderr=stderr)
    return run


# ---------------------------------------------------------------------------
# 纯函数：Windows 计划任务命令与 Linux unit 文本
# ---------------------------------------------------------------------------

def test_windows_task_commands_actions():
    exe = r"C:\Tools\monitor.exe"
    tr = f'"{exe}" --no-guardian'
    assert si.windows_task_commands(exe) == [[
        "schtasks", "/Create", "/TN", "PhonePCMonitor", "/TR", tr,
        "/SC", "ONLOGON", "/RL", "HIGHEST", "/F",
    ]]
    assert si.windows_task_commands(exe, "status") == [[
        "schtasks", "/Query", "/TN", "PhonePCMonitor", "/V", "/FO", "LIST",
    ]]
    assert si.windows_task_commands(exe, "uninstall") == [[
        "schtasks", "/Delete", "/TN", "PhonePCMonitor", "/F",
    ]]

    sys_cmds = si.windows_task_commands(exe, "install", run_as_system=True)
    assert any(cmd[i:i + 2] == ["/RU", "SYSTEM"] for cmd in sys_cmds for i in range(len(cmd) - 1))

    custom = si.windows_task_commands(exe, "install", task_name="MyTask")
    assert custom[0][custom[0].index("/TN") + 1] == "MyTask"

    for bad in ("start", "restart", "", "foo"):
        with pytest.raises(ValueError):
            si.windows_task_commands(exe, bad)


def test_windows_task_commands_quote_and_space_handling():
    raw = '  "C:\\Program Files\\Phone Monitor\\app.exe"  '
    clean_tr = '"C:\\Program Files\\Phone Monitor\\app.exe" --no-guardian'
    cmds = si.windows_task_commands(raw, "install")
    assert cmds[0][cmds[0].index("/TR") + 1] == clean_tr


def test_windows_commands_docstring_explains_session0():
    doc = si.windows_task_commands.__doc__ or ""
    assert "Session 0" in doc or "交互" in doc


def test_linux_systemd_unit_text():
    text = si.linux_systemd_unit("/opt/my app/monitor", working_dir="/opt/run", user="alice", display=":1")
    assert "[Unit]" in text and "After=graphical.target" in text
    assert "Type=simple" in text
    assert 'ExecStart="/opt/my app/monitor" --no-guardian' in text
    assert "User=alice" in text and "WorkingDirectory=/opt/run" in text
    assert "Environment=DISPLAY=:1" in text
    assert "Environment=PYTHONUNBUFFERED=1" in text
    assert "Restart=on-failure" in text and "RestartSec=3" in text
    assert "WantedBy=multi-user.target" in text

    minimal = si.linux_systemd_unit("/opt/monitor")
    assert "User=" not in minimal and "WorkingDirectory=" not in minimal
    assert "Environment=DISPLAY=:0" in minimal and 'ExecStart="/opt/monitor" --no-guardian' in minimal


# ---------------------------------------------------------------------------
# install：dry_run 与平台守卫
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("plat", ["win32", "linux"])
@pytest.mark.parametrize("act", ["install", "uninstall", "status"])
def test_dry_run_executes_nothing_and_writes_no_files(monkeypatch, tmp_path, plat, act):
    monkeypatch.setattr(sys, "platform", plat)
    monkeypatch.setenv("HOME", str(tmp_path))
    calls = []

    def forbidden(cmd):
        calls.append(cmd)
        raise AssertionError("dry-run 不应执行任何命令")

    ok, msg = si.install(act, exe_path="/tmp/app", dry_run=True, run_cmd=forbidden)
    assert ok is True and isinstance(msg, str) and msg.startswith("dry-run:")
    assert calls == []
    assert list(tmp_path.iterdir()) == []  # 没有写 unit 文件或目录


def test_invalid_action_and_unsupported_platform_non_dry_run(monkeypatch):
    ok, msg = si.install("bogus", dry_run=True)
    assert ok is False and isinstance(msg, str) and msg

    monkeypatch.setattr(sys, "platform", "darwin")
    calls = []
    ok, msg = si.install("install", exe_path="/tmp/app", dry_run=False, run_cmd=_fake_runner(calls))
    assert ok is False and "仅支持 Windows" in msg and calls == []


# ---------------------------------------------------------------------------
# install：mock run_cmd 下 Windows 与 Linux 执行路径
# ---------------------------------------------------------------------------

def test_windows_mock_run_cmd_success_and_failure(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    calls = []
    ok, msg = si.install("install", exe_path=r"C:\App\m.exe", run_cmd=_fake_runner(calls))
    assert ok is True and len(calls) == 1 and calls[0][0] == "schtasks"

    calls_fail = []
    ok2, msg2 = si.install(
        "status", exe_path=r"C:\App\m.exe",
        run_cmd=_fake_runner(calls_fail, returncode=1, stdout="", stderr="boom"),
    )
    assert ok2 is False and "boom" in msg2


def test_linux_user_systemd_mock_success_paths(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setenv("HOME", str(tmp_path))
    unit_path = tmp_path / ".config" / "systemd" / "user" / "phone-pc-monitor.service"

    calls = []
    ok, msg = si.install("install", exe_path="/tmp/my app/monitor", run_cmd=_fake_runner(calls))
    assert ok is True
    assert unit_path.is_file()  # 默认写用户级 ~/.config/systemd/user/...
    text = unit_path.read_text(encoding="utf-8")
    assert 'ExecStart="/tmp/my app/monitor" --no-guardian' in text
    assert "User=" not in text  # 用户级 systemd 单元不写 User=
    assert ["systemctl", "--user", "daemon-reload"] in calls
    assert ["systemctl", "--user", "enable", "phone-pc-monitor.service"] in calls

    # status 查询
    calls.clear()
    ok_s, msg_s = si.install("status", run_cmd=_fake_runner(calls, returncode=0, stdout="enabled\n"))
    assert ok_s is True and "enabled" in msg_s
    assert calls == [["systemctl", "--user", "is-enabled", "phone-pc-monitor.service"]]

    # uninstall：disable + 删除单元 + daemon-reload
    calls.clear()
    ok_u, msg_u = si.install("uninstall", run_cmd=_fake_runner(calls))
    assert ok_u is True and not unit_path.exists()
    assert ["systemctl", "--user", "disable", "phone-pc-monitor.service"] in calls
    assert ["systemctl", "--user", "daemon-reload"] in calls
    assert calls.index(["systemctl", "--user", "disable", "phone-pc-monitor.service"]) < calls.index(
        ["systemctl", "--user", "daemon-reload"]
    )


def test_linux_mock_failure_and_exception_paths(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setenv("HOME", str(tmp_path))

    # enable 失败 -> 立即返回 False 与 stderr 摘要，不继续跑后续命令
    calls = []

    def fail_on_enable(cmd):
        calls.append(cmd)
        if "enable" in cmd:
            return subprocess.CompletedProcess(cmd, returncode=1, stdout="", stderr="boom")
        return subprocess.CompletedProcess(cmd, returncode=0, stdout="ok", stderr="")

    ok, msg = si.install("install", exe_path="/tmp/m", run_cmd=fail_on_enable)
    assert ok is False and "boom" in msg
    assert len(calls) == 2  # daemon-reload + enable，失败后停止

    # 查询非零返回（如 disabled 状态 exit code 1）
    ok2, msg2 = si.install(
        "status",
        run_cmd=_fake_runner([], returncode=1, stdout="disabled\n", stderr=""),
    )
    assert ok2 is False and "disabled" in msg2

    # run_cmd 抛异常也不向上抛
    def raising(cmd):
        raise OSError("systemctl missing")

    ok3, msg3 = si.install("status", run_cmd=raising)
    assert ok3 is False and "systemctl missing" in msg3


def test_service_cli(monkeypatch, capsys):
    monkeypatch.setattr(si, "install", lambda action="status": (True, f"ran {action}"))
    assert si.service_cli("install") == 0
    assert "ran install" in capsys.readouterr().out

    monkeypatch.setattr(si, "install", lambda action="status": (False, "bad state"))
    assert si.service_cli("--service-status") == 1
    assert "bad state" in capsys.readouterr().out
