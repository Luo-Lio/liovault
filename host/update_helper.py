"""供独立进程执行程序安装与回滚的标准库助手。"""

from __future__ import annotations

import argparse
import contextlib
import ctypes
import errno
import json
import math
import os
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_POLL_INTERVAL = 0.25
_RENAME_ATTEMPTS = 120
_RETRY_DELAY_SECONDS = 0.25
_WINDOWS_SYNCHRONIZE = 0x00100000
_WAIT_OBJECT_0 = 0x00000000
_WAIT_TIMEOUT = 0x00000102
_PORTABLE_MARKER = "portable.txt"
#: 便携目录整目录替换时保留的顶层条目，对应 exe 同目录的便携数据布局。
_PORTABLE_ENTRIES = (
    "portable.txt",
    "user-data",
    "library-root",
    "data",
    "plugins",
    "updates",
)


def wait_for_process(pid: int, timeout: float) -> bool:
    """等待指定进程退出。

    参数：`pid` 是系统进程号，`timeout` 是最长等待秒数。
    返回：进程已退出或 PID 无效时返回 True，超时或无法确认时返回 False。
    异常：不向调用方抛出异常。
    复杂度：最多轮询 `timeout / 0.25` 次，额外空间为 O(1)。
    """
    if pid <= 0:
        return True
    try:
        wait_seconds = float(timeout)
        if math.isnan(wait_seconds):
            return False
        wait_seconds = max(0.0, wait_seconds)
        deadline = time.monotonic() + wait_seconds
    except (TypeError, ValueError, OverflowError):
        return False

    if os.name == "nt":
        try:
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
            kernel32.OpenProcess.restype = ctypes.c_void_p
            kernel32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
            kernel32.WaitForSingleObject.restype = ctypes.c_uint32
            kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
            kernel32.CloseHandle.restype = ctypes.c_int
            handle = kernel32.OpenProcess(_WINDOWS_SYNCHRONIZE, False, pid)
        except Exception:
            return False
        if not handle:
            return ctypes.get_last_error() == 87
        try:
            while True:
                remaining = deadline - time.monotonic()
                milliseconds = max(0, int(min(remaining, _POLL_INTERVAL) * 1000))
                try:
                    status = kernel32.WaitForSingleObject(handle, milliseconds)
                except Exception:
                    return False
                if status == _WAIT_OBJECT_0:
                    return True
                if status != _WAIT_TIMEOUT:
                    return False
                if remaining <= 0:
                    return False
        finally:
            with contextlib.suppress(Exception):
                kernel32.CloseHandle(handle)

    while True:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        except PermissionError:
            pass
        except OSError as exc:
            return exc.errno == errno.ESRCH
        except (OverflowError, ValueError):
            return False

        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        try:
            time.sleep(min(remaining, _POLL_INTERVAL))
        except Exception:
            return False


def _absolute_path(value: str | os.PathLike[str]) -> Path:
    """把路径转为绝对路径。

    参数：`value` 是路径字符串或路径对象。
    返回：不依赖后续工作目录变化的绝对路径。
    异常：路径类型非法时由 `os.fspath` 或 `Path` 抛出异常。
    复杂度：O(路径长度) 时间与空间。
    """
    return Path(os.path.abspath(os.fspath(value)))


def _path_key(path: Path) -> str:
    """生成用于路径相等比较的规范键。

    参数：`path` 是已确定的路径。
    返回：按当前平台大小写规则规范化的绝对路径字符串。
    异常：不主动抛出异常。
    复杂度：O(路径长度) 时间与空间。
    """
    return os.path.normcase(os.path.abspath(os.fspath(path)))


def _is_within(path: Path, root: Path) -> bool:
    """判断路径是否位于给定目录内，包含目录本身。

    参数：`path` 是待检查路径，`root` 是目录边界。
    返回：路径相同或为其后代时返回 True。
    异常：路径不可规范化时返回 False。
    复杂度：O(路径长度) 时间与空间。
    """
    try:
        candidate = Path(os.path.normcase(os.path.abspath(os.fspath(path))))
        boundary = Path(os.path.normcase(os.path.abspath(os.fspath(root))))
        candidate.relative_to(boundary)
        return True
    except (OSError, ValueError):
        return False


def _safe_directory(install_root: Path) -> Path:
    """选择不位于安装目录中的现存工作目录。

    参数：`install_root` 是将被替换的源码目录或冻结程序目录。
    返回：优先返回系统临时目录，否则返回安装目录的父目录。
    异常：父目录无法确定时由 `Path` 操作抛出异常。
    复杂度：O(路径长度) 时间与空间。
    """
    temporary = _absolute_path(tempfile.gettempdir())
    if not _is_within(temporary, install_root):
        return temporary
    parent = install_root.parent
    if not _is_within(parent, install_root):
        return parent
    return Path.home()


def _retry_replace(source: Path, destination: Path) -> None:
    """重试文件系统替换操作。

    参数：`source` 是现有路径，`destination` 是目标路径。
    返回：替换成功时不返回值。
    异常：达到重试上限后重新抛出最后一次 `OSError`。
    复杂度：最多执行 `_RENAME_ATTEMPTS` 次替换，额外空间为 O(1)。
    """
    last_error: OSError | None = None
    for attempt in range(_RENAME_ATTEMPTS):
        try:
            os.replace(source, destination)
            return
        except OSError as exc:
            last_error = exc
            if attempt + 1 < _RENAME_ATTEMPTS:
                time.sleep(_RETRY_DELAY_SECONDS)
    if last_error is not None:
        raise last_error
    raise OSError("替换操作未执行")


def _preserved_entries(target: Path, kind: str) -> tuple[str, ...]:
    """列出冻结态文件夹便携安装跨整目录替换时需保留的顶层条目。

    参数：`target` 是当前安装路径，`kind` 是 frozen 或 source。
    返回：`target` 目录存在 `portable.txt` 时，其中实际存在的便携条目名；其余情况返回空元组。
    异常：不向调用方抛出异常，路径异常按非便携处理。
    复杂度：固定条目数，O(1) 时间与空间。
    """
    if kind != "frozen" or not target.is_dir():
        return ()
    try:
        if not (target / _PORTABLE_MARKER).is_file():
            return ()
    except OSError:
        return ()
    return tuple(name for name in _PORTABLE_ENTRIES if os.path.lexists(target / name))


def _move_back_entries(source: Path, destination: Path, names: list[str]) -> list[str]:
    """把已移出的便携条目移回备份目录，返回仍留在 `source` 的条目名。

    参数：`source` 是当前存放条目的目录，`destination` 是恢复目录，`names` 是条目名。
    返回：移回失败的条目名列表；全部成功时为空列表。
    异常：不向调用方抛出异常，失败条目由调用方写入错误说明。
    复杂度：每个条目最多执行 `_RENAME_ATTEMPTS` 次替换，额外空间为 O(条目数)。
    """
    leftovers: list[str] = []
    for name in names:
        try:
            _retry_replace(source / name, destination / name)
        except OSError:
            leftovers.append(name)
    return leftovers


def _restore_previous_target(backup: Path, target: Path) -> OSError | None:
    """替换失败时把备份目录移回目标路径；成功返回 None。"""
    try:
        _retry_replace(backup, target)
    except OSError as exc:
        return exc
    return None


def _leftover_note(leftovers: list[str], staged: Path) -> str:
    """生成未能移回备份的便携条目的错误说明补充。"""
    if not leftovers:
        return ""
    return f"；以下便携条目未能移回，仍保留在 {staged}：{'、'.join(leftovers)}"


def _timestamp() -> str:
    """生成秒精度的 UTC 时间戳。

    参数：无。
    返回：以 `Z` 结尾的 ISO 8601 时间字符串。
    异常：系统时钟不可用时由标准库抛出异常。
    复杂度：O(1) 时间与空间。
    """
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _make_result(
    *,
    ok: bool,
    mode: str,
    kind: str,
    version: str,
    target: str,
    backup: str,
    message: str,
) -> dict:
    """组装统一的更新结果记录。

    参数：状态、模式、安装类型、版本、目标、备份与中文说明。
    返回：包含必需字段的结果字典。
    异常：系统时钟错误可能由 `_timestamp` 抛出。
    复杂度：O(1) 时间与空间。
    """
    return {
        "schema": 1,
        "ok": ok,
        "mode": mode,
        "kind": kind,
        "version": version,
        "target": target,
        "backup": backup,
        "message": message,
        "at": _timestamp(),
    }


def _write_result(result_path: Path, result: dict) -> None:
    """以同目录临时文件原子写入结果 JSON。

    参数：`result_path` 是最终结果文件路径，`result` 是结果字典。
    返回：写入成功时不返回值。
    异常：目录创建、编码或替换失败时抛出 `OSError` 或 `ValueError`。
    复杂度：O(结果 JSON 大小) 时间与空间。
    """
    result_path.parent.mkdir(parents=True, exist_ok=True)
    temporary = result_path.with_name(result_path.name + ".tmp")
    try:
        with temporary.open("w", encoding="utf-8", newline="\n") as stream:
            json.dump(result, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
        _retry_replace(temporary, result_path)
    finally:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass
        except OSError:
            pass


def _validate_update_paths(
    mode: str,
    kind: str,
    target: Path,
    staged: Path,
    backup: Path,
) -> None:
    """验证模式、路径存在性和文件类型。

    参数：`mode` 与 `kind` 指定操作，后三项分别是目标、暂存和备份路径。
    返回：验证通过时不返回值。
    异常：输入不合法或路径状态不符合要求时抛出带中文原因的 `ValueError`。
    复杂度：O(路径长度) 时间与空间。
    """
    if mode not in {"install", "rollback"}:
        raise ValueError("更新模式只能是 install 或 rollback")
    if kind not in {"source", "frozen"}:
        raise ValueError("程序类型只能是 source 或 frozen")
    keys = {_path_key(target), _path_key(staged), _path_key(backup)}
    if len(keys) != 3:
        raise ValueError("目标、暂存与备份路径必须互不相同")
    if not os.path.lexists(target):
        raise FileNotFoundError(f"当前安装路径不存在：{target}")
    if not os.path.lexists(staged):
        raise FileNotFoundError(f"暂存路径不存在：{staged}")
    if os.path.lexists(backup):
        raise FileExistsError(f"备份路径已存在，拒绝覆盖：{backup}")
    if kind == "source":
        if not target.is_dir() or not staged.is_dir():
            raise ValueError("源码更新的目标与暂存路径都必须是目录")
        if _is_within(staged, target) or _is_within(backup, target):
            raise ValueError("源码暂存与备份路径不能位于当前安装目录内")
    elif target.is_dir() or staged.is_dir():
        # onedir 冻结安装:目标与暂存都是程序文件夹,整目录替换;
        # 单文件安装仍是文件对文件,混搭一律拒绝。
        if not (target.is_dir() and staged.is_dir()):
            raise ValueError("冻结程序更新的目标与暂存路径必须同为文件或同为目录")
        if _is_within(staged, target) or _is_within(backup, target):
            raise ValueError("暂存与备份路径不能位于当前安装目录内")


def _replace_transaction(
    target: Path,
    staged: Path,
    backup: Path,
    *,
    preserve_entries: tuple[str, ...] = (),
) -> str | None:
    """执行备份、便携数据迁移、切换和失败恢复。

    参数：`target` 是当前安装路径，`staged` 是要切换的版本，`backup` 是旧版本副本路径；
    `preserve_entries` 是便携文件夹安装需要在替换后保留的用户条目名。
    返回：全部成功时返回 None，失败时返回中文错误说明。
    异常：不向调用方抛出异常；恢复也失败时同时说明两类错误。
    复杂度：每步最多执行 `_RENAME_ATTEMPTS` 次替换，额外空间为 O(条目数)。
    """
    if preserve_entries:
        conflicts = [name for name in preserve_entries if os.path.lexists(staged / name)]
        if conflicts:
            return f"新版本目录包含便携数据条目，拒绝覆盖：{'、'.join(conflicts)}"
    try:
        _retry_replace(target, backup)
    except OSError as exc:
        return f"备份当前版本失败：{exc}"

    moved: list[str] = []
    for name in preserve_entries:
        try:
            _retry_replace(backup / name, staged / name)
        except OSError as move_error:
            leftovers = _move_back_entries(staged, backup, moved)
            restore_error = _restore_previous_target(backup, target)
            if restore_error is not None:
                return (
                    f"切换新版本失败：{move_error}；恢复当前版本也失败：{restore_error}；"
                    f"旧版本仍保留在 {backup}" + _leftover_note(leftovers, staged)
                )
            return (
                f"切换新版本失败：{move_error}；已恢复当前版本"
                + _leftover_note(leftovers, staged)
            )
        moved.append(name)

    try:
        _retry_replace(staged, target)
    except OSError as replace_error:
        leftovers = _move_back_entries(staged, backup, moved)
        restore_error = _restore_previous_target(backup, target)
        if restore_error is not None:
            return (
                f"切换新版本失败：{replace_error}；恢复当前版本也失败：{restore_error}；"
                f"旧版本仍保留在 {backup}" + _leftover_note(leftovers, staged)
            )
        return (
            f"切换新版本失败：{replace_error}；已恢复当前版本"
            + _leftover_note(leftovers, staged)
        )
    return None


def _launch_restart(restart: list[str], cwd: Path) -> None:
    """以脱离当前会话的方式启动更新后的程序。

    参数：`restart` 是参数列表，`cwd` 是替换完成后要使用的重启工作目录。
    返回：启动请求提交成功时不返回值。
    异常：进程启动失败时由 `subprocess.Popen` 抛出异常；调用方负责换目录重试。
    复杂度：除操作系统创建进程外为 O(命令参数总长度) 时间与空间。
    """
    options: dict[str, Any] = {
        "close_fds": True,
        "cwd": os.fspath(cwd),
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
    }
    if os.name == "nt":
        options["creationflags"] = (
            getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
        )
    else:
        options["start_new_session"] = True
    subprocess.Popen(list(restart), **options)


def _restart_after_failure(
    restart: list[str] | None,
    *,
    kind: str,
    target: Path,
    requested_cwd: Path | None,
) -> None:
    """安装或回滚失败后把仍可用的旧版本重新拉起来。

    助手只有在旧进程确认退出后才会走到这里,重启不会与旧进程争抢端口。
    目标路径已被恢复时用它启动;目标不存在(替换与恢复都失败)时不启动,
    避免在便携模式下用错误的数据根打开程序。启动失败不向调用方抛出异常,
    失败原因仍以结果文件为准。

    参数：`restart` 是重启命令,`kind` 是 source 或 frozen,`target` 是安装
    路径,`requested_cwd` 是调用方原来的工作目录。
    返回:无。
    异常:不向调用方抛出异常。
    复杂度:O(命令参数总长度)。
    """
    if not restart or not os.path.lexists(target):
        return
    command = list(restart)
    if kind == "frozen":
        command[0] = (
            str(target / Path(restart[0]).name) if target.is_dir() else str(target)
        )
    install_root = target if kind == "source" or target.is_dir() else target.parent
    candidates: list[Path] = []
    for candidate in (requested_cwd, install_root, _safe_directory(install_root)):
        if candidate is None or not candidate.is_dir():
            continue
        if any(_path_key(item) == _path_key(candidate) for item in candidates):
            continue
        candidates.append(candidate)
    for restart_cwd in candidates:
        try:
            _launch_restart(command, restart_cwd)
            return
        except Exception:
            continue


def apply_update(
    *,
    mode: str,
    kind: str,
    target: str,
    staged: str,
    backup: str,
    version: str,
    result_path: str,
    restart: list[str] | None = None,
    cwd: str | None = None,
) -> dict:
    """执行一次程序安装或回滚，写入结果并按需重启。

    参数：`mode` 是 install 或 rollback；`kind` 是 source 或 frozen；`target` 是当前安装路径；`staged` 是新版本或备份路径；`backup` 是旧版本或失败副本路径；`version` 是版本标识；`result_path` 是结果 JSON 路径；`restart` 是可选启动参数列表；`cwd` 是可选的新进程工作目录。
    返回：包含 `ok`、`message` 等字段的结果字典；操作或结果写入失败时 `ok` 为 False。
    异常：常见文件系统错误会写入结果并返回；无法写结果文件时返回带中文写入错误的失败记录。
    复杂度：替换最多重试 120 次；结果文件处理时间与 JSON 大小成正比。
    """
    mode_text = str(mode)
    kind_text = str(kind)
    version_text = str(version)
    target_path = Path(".")
    staged_path = Path(".")
    backup_path = Path(".")
    result_file: Path | None = None
    requested_cwd: Path | None = None
    paths_ready = False
    try:
        target_path = _absolute_path(target)
        staged_path = _absolute_path(staged)
        backup_path = _absolute_path(backup)
        result_file = _absolute_path(result_path)
        paths_ready = True
        if restart is not None and (
            not isinstance(restart, list) or any(not isinstance(part, str) for part in restart)
        ):
            raise ValueError("重启命令必须是字符串组成的参数列表")
        if restart and cwd:
            requested_cwd = _absolute_path(cwd)
        _validate_update_paths(mode_text, kind_text, target_path, staged_path, backup_path)

        install_root = (
            target_path
            if kind_text == "source" or target_path.is_dir()
            else target_path.parent
        )
        safe_cwd = _safe_directory(install_root)
        try:
            if _is_within(_absolute_path(Path.cwd()), install_root):
                os.chdir(safe_cwd)
        except OSError as exc:
            raise OSError(f"无法切换到安装目录之外的工作目录：{exc}") from exc

        preserve_entries = _preserved_entries(target_path, kind_text)
        failure_message = _replace_transaction(
            target_path, staged_path, backup_path, preserve_entries=preserve_entries
        )
        if failure_message is not None:
            result = _make_result(
                ok=False,
                mode=mode_text,
                kind=kind_text,
                version=version_text,
                target=str(target_path),
                backup=str(backup_path),
                message=failure_message,
            )
        else:
            result = _make_result(
                ok=True,
                mode=mode_text,
                kind=kind_text,
                version=version_text,
                target=str(target_path),
                backup=str(backup_path),
                message="安装完成" if mode_text == "install" else "回滚完成",
            )
            if restart:
                # 优先回到调用方原来的工作目录:源码安装常用相对 --library 路径,
                # 换到安装目录外会让参数指向别处。替换完成后安装目录已经存在,
                # 原目录位于安装目录内也可以安全使用。只有启动失败时才退回安全目录。
                candidates: list[Path] = []
                if requested_cwd is not None:
                    candidates.append(requested_cwd)
                if not any(_path_key(item) == _path_key(safe_cwd) for item in candidates):
                    candidates.append(safe_cwd)
                last_error: Exception | None = None
                for restart_cwd in candidates:
                    try:
                        _launch_restart(restart, restart_cwd)
                        last_error = None
                        break
                    except Exception as exc:
                        last_error = exc
                if last_error is not None:
                    result["restartError"] = f"更新后的程序启动失败：{last_error}"
    except (OSError, TypeError, ValueError) as exc:
        try:
            result = _make_result(
                ok=False,
                mode=mode_text,
                kind=kind_text,
                version=version_text,
                target=str(target_path),
                backup=str(backup_path),
                message=f"更新失败：{exc}",
            )
        except Exception:
            result = {
                "schema": 1,
                "ok": False,
                "mode": mode_text,
                "kind": kind_text,
                "version": version_text,
                "target": str(target),
                "backup": str(backup),
                "message": f"更新失败：{exc}",
                "at": "",
            }

    if result_file is None:
        try:
            result_file = _absolute_path(result_path)
        except (OSError, TypeError, ValueError) as exc:
            result["ok"] = False
            result["message"] = f"{result['message']}；结果文件路径无效：{exc}"
            return result
    try:
        _write_result(result_file, result)
    except (OSError, TypeError, ValueError) as exc:
        result["ok"] = False
        result["message"] = f"{result['message']}；写入结果文件失败：{exc}"
    if not result.get("ok") and paths_ready:
        # 失败后把旧版本拉起来,否则服务一直不在,界面只能等到超时,
        # 用户也看不到结果文件里的真实原因。
        _restart_after_failure(
            restart,
            kind=kind_text,
            target=target_path,
            requested_cwd=requested_cwd,
        )
    return result


def _parser() -> argparse.ArgumentParser:
    """创建命令行参数解析器。

    参数：无。
    返回：配置完成的 argparse 解析器。
    异常：标准库构造解析器时可能抛出异常。
    复杂度：O(1) 时间与空间。
    """
    parser = argparse.ArgumentParser(description="LioVault 程序更新助手")
    parser.add_argument("--mode", choices=("install", "rollback"), required=True)
    parser.add_argument("--kind", choices=("source", "frozen"), required=True)
    parser.add_argument("--target", required=True)
    parser.add_argument("--staged", required=True)
    parser.add_argument("--backup", required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--result", required=True)
    parser.add_argument("--restart", help="JSON 格式的命令参数数组")
    parser.add_argument("--cwd")
    parser.add_argument("--pid", type=int, default=0)
    parser.add_argument("--wait", type=float, default=120.0)
    return parser


def main(argv: list[str]) -> int:
    """解析更新助手参数，等待旧进程并执行更新。

    参数：`argv` 是命令行参数列表，不含程序名。
    返回：成功返回 0，更新失败或等待超时返回 1。
    异常：参数错误由 argparse 以 `SystemExit` 报告；其余预期操作错误写入结果文件。
    复杂度：解析参数为 O(参数总长度)，更新成本由替换重试次数决定。
    """
    parser = _parser()
    args = parser.parse_args(argv)
    restart: list[str] | None = None
    if args.restart is not None:
        try:
            decoded = json.loads(args.restart)
        except json.JSONDecodeError as exc:
            parser.error(f"--restart 必须是有效的 JSON 数组：{exc}")
        if not isinstance(decoded, list) or any(not isinstance(part, str) for part in decoded):
            parser.error("--restart 必须是字符串组成的 JSON 数组")
        restart = decoded or None

    cwd = args.cwd if args.cwd else str(Path(tempfile.gettempdir()))
    if args.pid > 0 and not wait_for_process(args.pid, args.wait):
        result = _make_result(
            ok=False,
            mode=args.mode,
            kind=args.kind,
            version=args.version,
            target=args.target,
            backup=args.backup,
            message=f"等待进程 {args.pid} 退出超时，等待时长为 {args.wait:g} 秒",
        )
        try:
            _write_result(_absolute_path(args.result), result)
        except (OSError, TypeError, ValueError) as exc:
            result["message"] = f"{result['message']}；写入结果文件失败：{exc}"
        return 1

    result = apply_update(
        mode=args.mode,
        kind=args.kind,
        target=args.target,
        staged=args.staged,
        backup=args.backup,
        version=args.version,
        result_path=args.result,
        restart=restart,
        cwd=cwd,
    )
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
