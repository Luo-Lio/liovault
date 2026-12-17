"""Windows 防火墙入站放行(局域网访问)。

Windows 默认拦截未放行的入站连接。手机打不开本机端口时,最常见的原因是
没有允许规则,或已有规则只覆盖「专用」配置文件而当前 Wi-Fi 被判为「公用」。
本模块只读查询规则是否存在,并在用户明确点击时通过一次 UAC 提权添加一条
覆盖全部配置文件的 TCP 入站规则。非 Windows 平台全部降级为空操作。
"""

from __future__ import annotations

import ctypes
import subprocess
import sys

__all__ = ["ensure_rule", "rule_name", "status"]

#: 规则名前缀;同一端口对应同一条规则,重复点击不会无限堆规则。
_RULE_PREFIX = "LioVault LAN"

#: Windows 下不给子进程弹控制台窗口。
_NO_WINDOW = 0x08000000


def rule_name(port: int) -> str:
    """返回某端口对应的防火墙规则名。

    Args:
        port: 监听端口。

    Returns:
        str: 形如 ``LioVault LAN 10721``。

    复杂度:
        时间/空间 O(1)。
    """
    return f"{_RULE_PREFIX} {int(port)}"


def _is_windows() -> bool:
    """当前平台是否需要处理防火墙。"""
    return sys.platform == "win32"


def _is_admin() -> bool:
    """当前进程是否已提权(Windows)。

    Returns:
        bool: 是管理员为 ``True``;非 Windows 或查询失败为 ``False``。

    复杂度:
        时间/空间 O(1)。
    """
    if not _is_windows():
        return False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())  # type: ignore[attr-defined]
    except Exception:
        return False


def _run(args: list[str], timeout: float = 30.0) -> subprocess.CompletedProcess[str]:
    """运行一个不弹窗的外部命令。

    Args:
        args: 命令与参数。
        timeout: 超时秒数。

    Returns:
        subprocess.CompletedProcess[str]: 退出码与输出。

    复杂度:
        时间由命令决定,空间 O(输出大小)。
    """
    return subprocess.run(
        args,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
        creationflags=_NO_WINDOW if _is_windows() else 0,
    )


def _rule_exists(port: int) -> bool:
    """查询同名入站规则是否存在。

    ``netsh`` 在规则不存在时返回 1,存在时返回 0,与系统语言无关。

    Args:
        port: 监听端口。

    Returns:
        bool: 存在为 ``True``;非 Windows 或查询失败为 ``False``。

    复杂度:
        时间 O(netsh 启动),空间 O(1)。
    """
    if not _is_windows():
        return False
    try:
        result = _run(
            ["netsh", "advfirewall", "firewall", "show", "rule",
             f"name={rule_name(port)}", "dir=in"],
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0


def status(port: int) -> dict:
    """返回防火墙放行状态(可安全地反复调用)。

    Args:
        port: 当前监听端口。

    Returns:
        dict: ``supported``、``port``、``ruleName``、``ruleExists`` 与 ``admin``。

    复杂度:
        时间 O(netsh 启动),空间 O(1)。
    """
    return {
        "supported": _is_windows(),
        "port": int(port),
        "ruleName": rule_name(port),
        "ruleExists": _rule_exists(port),
        "admin": _is_admin(),
    }


def _add_rule_args(port: int) -> list[str]:
    """构造 ``netsh advfirewall`` 的添加参数(不含 ``netsh`` 本身)。"""
    return [
        "advfirewall", "firewall", "add", "rule",
        f"name={rule_name(port)}",
        "dir=in", "action=allow", "protocol=TCP",
        f"localport={int(port)}", "profile=any", "enable=yes",
    ]


def _ps_quote(value: str) -> str:
    """把参数包成 PowerShell 单引号字面量。"""
    return "'" + value.replace("'", "''") + "'"


def _elevated_args(args: list[str]) -> list[str]:
    """给带空格的 ``key=value`` 参数补引号,避免被拆成多个命令行参数。"""
    prepared: list[str] = []
    for arg in args:
        if " " in arg and "=" in arg:
            key, value = arg.split("=", 1)
            prepared.append(f'{key}="{value}"')
        else:
            prepared.append(arg)
    return prepared


def _elevated_netsh(args: list[str]) -> None:
    """通过 UAC 提权运行 netsh(等待用户确认与命令结束)。

    Args:
        args: 传给 ``netsh`` 的参数。

    Returns:
        None

    复杂度:
        时间由用户确认与 netsh 决定。
    """
    listed = ", ".join(_ps_quote(arg) for arg in _elevated_args(args))
    script = (
        "Start-Process -FilePath 'netsh.exe' -ArgumentList @(" + listed + ")"
        " -Verb RunAs -Wait -WindowStyle Hidden"
    )
    _run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script], timeout=180.0)


def ensure_rule(port: int) -> dict:
    """确保端口有覆盖全部配置文件的入站放行规则。

    已有规则直接返回;否则在管理员进程内直接添加,普通进程则弹一次 UAC。
    用户取消授权或添加失败时 ``ok`` 为 ``False``,其余字段同 :func:`status`。

    Args:
        port: 当前监听端口。

    Returns:
        dict: :func:`status` 的字段加 ``ok`` 与 ``message``。

    复杂度:
        时间 O(netsh 启动 + 用户确认),空间 O(1)。
    """
    result = status(port)
    if not result["supported"]:
        result.update(ok=False, message="只有 Windows 需要放行防火墙")
        return result
    if result["ruleExists"]:
        result.update(ok=True, message=f"端口 {port} 已放行")
        return result
    args = _add_rule_args(port)
    try:
        if _is_admin():
            _run(["netsh", *args])
        else:
            _elevated_netsh(args)
    except (OSError, subprocess.SubprocessError) as exc:
        result.update(ok=False, message=f"放行失败:{exc}")
        return result
    result = status(port)
    result.update(
        ok=result["ruleExists"],
        message=(
            f"端口 {port} 已放行"
            if result["ruleExists"]
            else "放行未生效:可能取消了管理员授权"
        ),
    )
    return result
