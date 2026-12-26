"""开机自启安装模块：Windows ONLOGON 计划任务与 Linux systemd 单元。"""
from __future__ import annotations

import os
import subprocess
import sys

_UNIT_NAME = "phone-pc-monitor.service"
_VALID_ACTIONS = ("install", "uninstall", "status")


def _strip_exe_quotes(exe_path: str) -> str:
    s = str(exe_path or "").strip()
    while len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        s = s[1:-1].strip()
    return s


def windows_task_commands(
    exe_path: str,
    action: str = "install",
    task_name: str = "PhonePCMonitor",
    run_as_system: bool = False,
) -> list[list[str]]:
    """纯函数生成 schtasks 命令参数列表的列表。

    设计理由：远控屏幕采集与键鼠注入必须运行在交互用户会话（Session 1+）中，
    Windows SCM Session 0 隔离服务无法直接显示桌面/采集屏幕并注入键鼠（黑屏/操作无效），
    因此 Windows 使用 ONLOGON 交互登录触发计划任务而非 SCM 服务。
    """
    act = str(action).strip().lower()
    exe_clean = _strip_exe_quotes(exe_path)
    tr_str = f'"{exe_clean}" --no-guardian'

    if act == "install":
        cmd = [
            "schtasks", "/Create",
            "/TN", task_name,
            "/TR", tr_str,
            "/SC", "ONLOGON",
            "/RL", "HIGHEST",
            "/F",
        ]
        if run_as_system:
            cmd.extend(["/RU", "SYSTEM"])
        return [cmd]
    if act == "uninstall":
        return [["schtasks", "/Delete", "/TN", task_name, "/F"]]
    if act == "status":
        return [["schtasks", "/Query", "/TN", task_name, "/V", "/FO", "LIST"]]
    raise ValueError(f"不支持的开机自启动作: {action}")


def linux_systemd_unit(
    exe_path: str,
    working_dir: str = "",
    user: str = "",
    display: str = ":0",
) -> str:
    """纯函数生成 Linux systemd service 单元文本。"""
    exe_clean = _strip_exe_quotes(exe_path)
    lines = [
        "[Unit]",
        "Description=Phone PC Monitor Remote Control Agent",
        "After=graphical.target",
        "",
        "[Service]",
        "Type=simple",
        f'ExecStart="{exe_clean}" --no-guardian',
    ]
    if user:
        lines.append(f"User={user}")
    if working_dir:
        lines.append(f"WorkingDirectory={working_dir}")
    lines.extend([
        f"Environment=DISPLAY={display}",
        "Environment=PYTHONUNBUFFERED=1",
        "Restart=on-failure",
        "RestartSec=3",
        "",
        "[Install]",
        "WantedBy=multi-user.target",
        "",
    ])
    return "\n".join(lines)


def _default_run_cmd(cmd: list[str]):
    return subprocess.run(cmd, capture_output=True, text=True, timeout=20)


def _invoke(run_cmd, cmd: list[str]) -> tuple[bool, str]:
    runner = run_cmd if run_cmd is not None else _default_run_cmd
    try:
        cp = runner(cmd)
    except Exception as exc:
        return (False, f"执行命令异常: {exc}")
    rc = getattr(cp, "returncode", 1)
    stdout = (getattr(cp, "stdout", "") or "")
    stderr = (getattr(cp, "stderr", "") or "")
    if rc != 0:
        summary = (stderr or stdout).strip()[:500] or f"exit code {rc}"
        return (False, summary)
    return (True, (stdout or stderr).strip()[:500])


def _linux_unit_path(system: bool = False) -> str:
    if system:
        return os.path.join("/etc/systemd/system", _UNIT_NAME)
    return os.path.join(os.path.expanduser("~"), ".config", "systemd", "user", _UNIT_NAME)


def _linux_plan_commands(action: str, system: bool = False) -> list[list[str]]:
    base = ["systemctl"] if system else ["systemctl", "--user"]
    if action == "install":
        return [base + ["daemon-reload"], base + ["enable", _UNIT_NAME]]
    if action == "uninstall":
        return [base + ["disable", _UNIT_NAME], base + ["daemon-reload"]]
    if action == "status":
        return [base + ["is-enabled", _UNIT_NAME]]
    return []


def install(
    action: str = "install",
    exe_path: str = "",
    task_name: str = "PhonePCMonitor",
    system: bool = False,
    dry_run: bool = False,
    run_cmd=None,
) -> tuple[bool, str]:
    """执行或预演开机自启 install/uninstall/status，返回 (是否成功, 信息)。

    - dry_run=True 时不执行任何命令、不写任何文件，仅返回将执行步骤说明。
    - Windows 使用 ONLOGON 计划任务；Linux 默认写用户级 systemd 单元（无需 root）。
    - 其它系统（非 Windows 且非 Linux）非 dry_run 返回不支持提示。
    """
    act = str(action).strip().lower()
    if act not in _VALID_ACTIONS:
        return (False, f"不支持的开机自启动作: {action}")

    exe = exe_path or sys.executable
    is_win = sys.platform == "win32"
    is_linux = sys.platform.startswith("linux")

    if dry_run:
        if is_win:
            cmds = windows_task_commands(exe, act, task_name, run_as_system=system)
            desc = "; ".join(subprocess.list2cmdline(c) for c in cmds)
            return (True, f"dry-run: {desc}")
        if is_linux:
            unit_path = _linux_unit_path(system)
            steps = [f"写入单元 {unit_path}" if act == "install" else (f"删除单元 {unit_path}" if act == "uninstall" else f"检查单元 {unit_path}")]
            steps.extend(" ".join(c) for c in _linux_plan_commands(act, system))
            return (True, "dry-run: " + " -> ".join(steps))
        return (True, f"dry-run: 平台 {sys.platform} 不支持安装计划任务（仅支持 Windows / Linux）")

    if is_win:
        cmds = windows_task_commands(exe, act, task_name, run_as_system=system)
        for cmd in cmds:
            ok, msg = _invoke(run_cmd, cmd)
            if not ok:
                return (False, msg)
        labels = {"install": "已创建登录开机计划任务", "uninstall": "已删除开机计划任务", "status": "已查询开机计划任务状态"}
        tail = msg or "OK"
        return (True, f"{labels[act]}: {tail}")

    if not is_linux:
        return (False, "仅支持 Windows 计划任务或 Linux systemd 开机自启（当前平台非 Windows）")

    # Linux：默认用户级 systemd 单元（system=False 无需 root）
    unit_path = _linux_unit_path(system)
    cmds = _linux_plan_commands(act, system)

    if act == "install":
        unit_text = linux_systemd_unit(exe, working_dir="", user="", display=":0")
        try:
            parent = os.path.dirname(unit_path)
            os.makedirs(parent, exist_ok=True)
            with open(unit_path, "w", encoding="utf-8", newline="\n") as f:
                f.write(unit_text)
        except Exception as exc:
            return (False, f"写入 systemd 单元失败: {exc}")
        for cmd in cmds:
            ok, msg = _invoke(run_cmd, cmd)
            if not ok:
                return (False, msg)
        return (True, f"已安装并启用 systemd 开机自启: {unit_path}")

    if act == "uninstall":
        # 先 disable 停掉自启，再删除单元文件，最后 daemon-reload 刷新 systemd 缓存
        base = ["systemctl"] if system else ["systemctl", "--user"]
        disable_cmd = base + ["disable", _UNIT_NAME]
        reload_cmd = base + ["daemon-reload"]
        ok, msg = _invoke(run_cmd, disable_cmd)
        if not ok:
            return (False, msg)
        try:
            if os.path.exists(unit_path):
                os.remove(unit_path)
        except Exception as exc:
            return (False, f"删除 systemd 单元失败: {exc}")
        ok, msg = _invoke(run_cmd, reload_cmd)
        if not ok:
            return (False, msg)
        return (True, f"已卸载 systemd 开机自启: {unit_path}")

    # status
    ok, msg = _invoke(run_cmd, cmds[0])
    if not ok:
        return (False, msg)
    return (True, f"systemd 自启状态: {msg or 'enabled'}")


def service_cli(action: str) -> int:
    """供 CLI --install-service / --uninstall-service / --service-status 调用的便利入口。"""
    mapping = {
        "install": "install",
        "install-service": "install",
        "uninstall": "uninstall",
        "uninstall-service": "uninstall",
        "status": "status",
        "service-status": "status",
    }
    key = str(action).strip().lstrip("-").lower()
    act = mapping.get(key, key)
    ok, msg = install(action=act)
    print(msg)
    return 0 if ok else 1
