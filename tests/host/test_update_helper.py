"""独立更新助手的安装、回滚与进程等待用例。"""

import json
import subprocess
import sys
from pathlib import Path

from host import update_helper as update_helper_module
from host.update_helper import apply_update, main, wait_for_process


def _read_result(path: Path) -> dict:
    """读取更新结果文件。参数为文件路径，返回 JSON 对象，不处理解析异常，复杂度与文件大小成正比。"""
    return json.loads(path.read_text(encoding="utf-8"))


def test_install_source_replaces_directory_and_keeps_previous_version(tmp_path):
    """源码安装切换到暂存目录并保留旧目录。"""
    target = tmp_path / "app"
    staged = tmp_path / "staged"
    backup = tmp_path / "backup"
    result_path = tmp_path / "result.json"
    target.mkdir()
    staged.mkdir()
    (target / "version.txt").write_text("old", encoding="utf-8")
    (staged / "version.txt").write_text("new", encoding="utf-8")

    result = apply_update(
        mode="install",
        kind="source",
        target=str(target),
        staged=str(staged),
        backup=str(backup),
        version="2.0",
        result_path=str(result_path),
    )

    assert result["ok"] is True
    assert (target / "version.txt").read_text(encoding="utf-8") == "new"
    assert (backup / "version.txt").read_text(encoding="utf-8") == "old"
    assert _read_result(result_path)["ok"] is True


def test_install_frozen_replaces_executable_and_keeps_previous_bytes(tmp_path):
    """单文件安装替换可执行文件并保留旧字节。"""
    target = tmp_path / "dsv.exe"
    staged = tmp_path / "dsv.new.exe"
    backup = tmp_path / "dsv.exe.backup"
    target.write_bytes(b"old executable")
    staged.write_bytes(b"new executable")

    result = apply_update(
        mode="install",
        kind="frozen",
        target=str(target),
        staged=str(staged),
        backup=str(backup),
        version="2.0",
        result_path=str(tmp_path / "result.json"),
    )

    assert result["ok"] is True
    assert target.read_bytes() == b"new executable"
    assert backup.read_bytes() == b"old executable"


def test_install_frozen_onedir_replaces_directory(tmp_path):
    """文件夹形态安装整目录替换并保留旧目录。"""
    target = tmp_path / "app"
    staged = tmp_path / "staged"
    backup = tmp_path / "backup"
    target.mkdir()
    staged.mkdir()
    (target / "dsv.exe").write_bytes(b"old executable")
    (staged / "dsv.exe").write_bytes(b"new executable")
    (staged / "_internal").mkdir()
    (staged / "_internal" / "base_library.zip").write_bytes(b"new runtime")

    result = apply_update(
        mode="install",
        kind="frozen",
        target=str(target),
        staged=str(staged),
        backup=str(backup),
        version="2.0",
        result_path=str(tmp_path / "result.json"),
    )

    assert result["ok"] is True
    assert (target / "dsv.exe").read_bytes() == b"new executable"
    assert (backup / "dsv.exe").read_bytes() == b"old executable"


def test_install_frozen_rejects_mixed_file_and_directory(tmp_path):
    """单文件目标配目录暂存一律拒绝,不动原文件。"""
    target = tmp_path / "dsv.exe"
    staged = tmp_path / "staged"
    backup = tmp_path / "backup"
    target.write_bytes(b"old executable")
    staged.mkdir()

    result = apply_update(
        mode="install",
        kind="frozen",
        target=str(target),
        staged=str(staged),
        backup=str(backup),
        version="2.0",
        result_path=str(tmp_path / "result.json"),
    )

    assert result["ok"] is False
    assert "同为文件或同为目录" in result["message"]
    assert target.read_bytes() == b"old executable"


def test_install_second_move_failure_restores_old_target(tmp_path, monkeypatch):
    """新目录无法切换时恢复旧源码目录。"""
    target = tmp_path / "app"
    staged = tmp_path / "staged"
    backup = tmp_path / "backup"
    result_path = tmp_path / "result.json"
    target.mkdir()
    staged.mkdir()
    (target / "version.txt").write_text("old", encoding="utf-8")
    (staged / "version.txt").write_text("new", encoding="utf-8")
    original_replace = update_helper_module.os.replace
    monkeypatch.setattr(update_helper_module, "_RENAME_ATTEMPTS", 1)

    def fail_staged_move(source, destination):
        """只阻止暂存目录进入目标目录，其余替换调用沿用标准库。"""
        if Path(source) == staged and Path(destination) == target:
            raise OSError("模拟暂存目录替换失败")
        return original_replace(source, destination)

    monkeypatch.setattr(update_helper_module.os, "replace", fail_staged_move)
    result = apply_update(
        mode="install",
        kind="source",
        target=str(target),
        staged=str(staged),
        backup=str(backup),
        version="2.0",
        result_path=str(result_path),
    )

    assert result["ok"] is False
    assert "模拟暂存目录替换失败" in result["message"]
    assert (target / "version.txt").read_text(encoding="utf-8") == "old"
    assert backup.exists() is False
    assert (staged / "version.txt").read_text(encoding="utf-8") == "new"
    assert _read_result(result_path)["ok"] is False


def test_rollback_source_restores_backup_and_keeps_failed_copy(tmp_path):
    """源码回滚恢复备份目录并另存失败版本。"""
    target = tmp_path / "app"
    staged = tmp_path / "previous"
    failed_copy = tmp_path / "failed-copy"
    target.mkdir()
    staged.mkdir()
    (target / "version.txt").write_text("failed", encoding="utf-8")
    (staged / "version.txt").write_text("previous", encoding="utf-8")

    result = apply_update(
        mode="rollback",
        kind="source",
        target=str(target),
        staged=str(staged),
        backup=str(failed_copy),
        version="1.0",
        result_path=str(tmp_path / "result.json"),
    )

    assert result["ok"] is True
    assert (target / "version.txt").read_text(encoding="utf-8") == "previous"
    assert (failed_copy / "version.txt").read_text(encoding="utf-8") == "failed"


def test_rollback_frozen_restores_previous_executable(tmp_path):
    """单文件回滚恢复备份并另存失败版本。"""
    target = tmp_path / "dsv.exe"
    staged = tmp_path / "previous.exe"
    failed_copy = tmp_path / "failed.exe"
    target.write_bytes(b"failed executable")
    staged.write_bytes(b"previous executable")

    result = apply_update(
        mode="rollback",
        kind="frozen",
        target=str(target),
        staged=str(staged),
        backup=str(failed_copy),
        version="1.0",
        result_path=str(tmp_path / "result.json"),
    )

    assert result["ok"] is True
    assert target.read_bytes() == b"previous executable"
    assert failed_copy.read_bytes() == b"failed executable"


def test_result_parent_is_created_and_json_is_parseable(tmp_path):
    """结果文件的父目录不存在时自动创建并写出 JSON。"""
    target = tmp_path / "dsv.exe"
    staged = tmp_path / "staged.exe"
    backup = tmp_path / "backup.exe"
    result_path = tmp_path / "missing" / "nested" / "result.json"
    target.write_bytes(b"old")
    staged.write_bytes(b"new")

    result = apply_update(
        mode="install",
        kind="frozen",
        target=str(target),
        staged=str(staged),
        backup=str(backup),
        version="2.0",
        result_path=str(result_path),
    )

    saved = _read_result(result_path)
    assert result["ok"] is True
    assert saved["schema"]
    assert saved["mode"] == "install"
    assert saved["kind"] == "frozen"
    assert saved["at"].endswith("Z")


def test_apply_update_moves_helper_working_directory_outside_target(tmp_path, monkeypatch):
    """当前工作目录位于源码目录时，先移出该目录再执行替换。"""
    target = tmp_path / "app"
    staged = tmp_path / "staged"
    backup = tmp_path / "backup"
    target.mkdir()
    staged.mkdir()
    (target / "version.txt").write_text("old", encoding="utf-8")
    (staged / "version.txt").write_text("new", encoding="utf-8")
    monkeypatch.chdir(target)

    result = apply_update(
        mode="install",
        kind="source",
        target=str(target),
        staged=str(staged),
        backup=str(backup),
        version="2.0",
        result_path=str(tmp_path / "result.json"),
    )

    assert result["ok"] is True
    assert (target / "version.txt").read_text(encoding="utf-8") == "new"
    assert (backup / "version.txt").read_text(encoding="utf-8") == "old"


def test_restart_prefers_original_working_directory_inside_install(tmp_path, monkeypatch):
    """替换完成后重启优先回到原工作目录，保证相对参数仍然成立。"""
    install = tmp_path / "app"
    staging = tmp_path / "staged"
    backups = tmp_path / "backups"
    work = install / "work"
    for directory in (install, staging, backups, work):
        directory.mkdir(parents=True, exist_ok=True)
    (staging / "work").mkdir()
    (install / "version.txt").write_text("old", encoding="utf-8")
    (staging / "version.txt").write_text("new", encoding="utf-8")
    calls = []

    def record_start(command, **options):
        """记录重启参数；不真正创建进程。"""
        calls.append((command, options))

    monkeypatch.setattr(update_helper_module.subprocess, "Popen", record_start)
    result = apply_update(
        mode="install",
        kind="source",
        target=str(install),
        staged=str(staging),
        backup=str(backups / "backup"),
        version="2.0",
        result_path=str(tmp_path / "result.json"),
        restart=["python", "-m", "collector.cli", "serve", "--library", "../library"],
        cwd=str(work),
    )

    assert result["ok"] is True
    assert len(calls) == 1
    assert calls[0][1]["cwd"] == str(work)


def test_restart_falls_back_when_original_working_directory_disappears(tmp_path, monkeypatch):
    """原工作目录随旧版本被替换掉时，退回安装目录外的安全目录。"""
    install = tmp_path / "app"
    staging = tmp_path / "staged"
    backups = tmp_path / "backups"
    work = install / "work"
    for directory in (install, staging, backups, work):
        directory.mkdir(parents=True, exist_ok=True)
    (install / "version.txt").write_text("old", encoding="utf-8")
    (staging / "version.txt").write_text("new", encoding="utf-8")
    calls = []

    def record_start(command, **options):
        """模拟原工作目录已不存在时的启动失败。"""
        if options.get("cwd") == str(work):
            raise FileNotFoundError("原工作目录已不存在")
        calls.append((command, options))

    monkeypatch.setattr(update_helper_module.subprocess, "Popen", record_start)
    result = apply_update(
        mode="install",
        kind="source",
        target=str(install),
        staged=str(staging),
        backup=str(backups / "backup"),
        version="2.0",
        result_path=str(tmp_path / "result.json"),
        restart=["python", "-m", "collector.cli", "serve"],
        cwd=str(work),
    )

    assert result["ok"] is True
    assert "restartError" not in result
    assert len(calls) == 1
    assert calls[0][1]["cwd"] != str(work)


def test_wait_for_process_returns_true_for_nonpositive_pid():
    """非正 PID 无需等待并立即返回 True。"""
    assert wait_for_process(0, 120.0) is True
    assert wait_for_process(-1, 120.0) is True


def test_wait_for_process_recognizes_finished_child_process():
    """已结束的短命子进程被识别为退出。"""
    process = subprocess.Popen([sys.executable, "-c", "pass"], close_fds=True)
    process.wait(timeout=5)

    assert wait_for_process(process.pid, 1.0) is True


def test_main_installs_when_pid_is_zero_without_restarting(tmp_path):
    """PID 为零时 CLI 直接安装且不启动新进程。"""
    target = tmp_path / "dsv.exe"
    staged = tmp_path / "staged.exe"
    backup = tmp_path / "backup.exe"
    result_path = tmp_path / "result.json"
    target.write_bytes(b"old")
    staged.write_bytes(b"new")

    exit_code = main(
        [
            "--mode",
            "install",
            "--kind",
            "frozen",
            "--target",
            str(target),
            "--staged",
            str(staged),
            "--backup",
            str(backup),
            "--version",
            "2.0",
            "--result",
            str(result_path),
            "--pid",
            "0",
        ]
    )

    assert exit_code == 0
    assert target.read_bytes() == b"new"
    assert _read_result(result_path)["ok"] is True


def test_cli_entry_routes_update_helper(tmp_path):
    """主编排器把 update-helper 子命令交给助手，不进入 watch 参数解析。"""
    from collector import cli

    target = tmp_path / "app"
    staged = tmp_path / "staged"
    backup = tmp_path / "backup"
    result_path = tmp_path / "result.json"
    target.mkdir()
    staged.mkdir()
    (target / "version.txt").write_text("old", encoding="utf-8")
    (staged / "version.txt").write_text("new", encoding="utf-8")

    exit_code = cli.main([
        "update-helper",
        "--mode", "install",
        "--kind", "source",
        "--target", str(target),
        "--staged", str(staged),
        "--backup", str(backup),
        "--version", "2.0",
        "--result", str(result_path),
        "--pid", "0",
    ])

    assert exit_code == 0
    assert (target / "version.txt").read_text(encoding="utf-8") == "new"
    assert _read_result(result_path)["ok"] is True


def test_failed_install_restarts_previous_version(tmp_path, monkeypatch):
    """替换失败并恢复旧目录后重新拉起旧版本,让界面能看到失败原因。"""
    install = tmp_path / "app"
    staged = tmp_path / "staged"
    backup = tmp_path / "backup"
    install.mkdir()
    staged.mkdir()
    (install / "dsv.exe").write_bytes(b"old")
    (staged / "dsv.exe").write_bytes(b"new")
    calls = []
    original_replace = update_helper_module.os.replace
    monkeypatch.setattr(update_helper_module, "_RENAME_ATTEMPTS", 1)

    def fail_staged_move(source, destination):
        """只阻止暂存目录进入安装目录,其余替换调用沿用标准库。"""
        if Path(source) == staged and Path(destination) == install:
            raise OSError("模拟暂存目录替换失败")
        return original_replace(source, destination)

    def record_start(command, **options):
        """记录重启参数,不真正创建进程。"""
        calls.append((command, options))

    monkeypatch.setattr(update_helper_module.os, "replace", fail_staged_move)
    monkeypatch.setattr(update_helper_module.subprocess, "Popen", record_start)
    result = apply_update(
        mode="install",
        kind="frozen",
        target=str(install),
        staged=str(staged),
        backup=str(backup),
        version="2.0",
        result_path=str(tmp_path / "result.json"),
        restart=[str(install / "dsv.exe"), "serve"],
        cwd=str(tmp_path),
    )

    assert result["ok"] is False
    assert (install / "dsv.exe").read_bytes() == b"old"
    assert len(calls) == 1
    assert calls[0][0] == [str(install / "dsv.exe"), "serve"]


def test_failed_install_without_target_does_not_restart(tmp_path, monkeypatch):
    """目标路径不存在时不启动,避免用错误的数据根打开程序。"""
    calls = []

    def record_start(*args, **kwargs):
        """记录意外发生的启动。"""
        calls.append((args, kwargs))

    monkeypatch.setattr(update_helper_module.subprocess, "Popen", record_start)
    result = apply_update(
        mode="install",
        kind="frozen",
        target=str(tmp_path / "missing.exe"),
        staged=str(tmp_path / "staged.exe"),
        backup=str(tmp_path / "backup.exe"),
        version="2.0",
        result_path=str(tmp_path / "result.json"),
        restart=["dsv.exe"],
        cwd=str(tmp_path),
    )

    assert result["ok"] is False
    assert calls == []


def test_failed_install_ignores_restart_failure(tmp_path, monkeypatch):
    """失败后重启再失败也不改变结果,原因仍以结果文件为准。"""
    target = tmp_path / "dsv.exe"
    staged = tmp_path / "staged.exe"
    backup = tmp_path / "backup.exe"
    target.write_bytes(b"old")
    staged.write_bytes(b"new")

    def fail_start(*args, **kwargs):
        """模拟系统拒绝启动进程。"""
        raise OSError("模拟启动失败")

    monkeypatch.setattr(
        update_helper_module, "_replace_transaction", lambda *args, **kwargs: "模拟替换失败"
    )
    monkeypatch.setattr(update_helper_module.subprocess, "Popen", fail_start)
    result = apply_update(
        mode="install",
        kind="frozen",
        target=str(target),
        staged=str(staged),
        backup=str(backup),
        version="2.0",
        result_path=str(tmp_path / "result.json"),
        restart=["dsv.exe"],
        cwd=str(tmp_path),
    )

    assert result["ok"] is False
    assert "模拟替换失败" in result["message"]


def test_restart_failure_does_not_change_success_result(tmp_path, monkeypatch):
    """重启进程启动失败时保留成功结果并记录原因。"""
    target = tmp_path / "dsv.exe"
    staged = tmp_path / "staged.exe"
    backup = tmp_path / "backup.exe"
    target.write_bytes(b"old")
    staged.write_bytes(b"new")

    def fail_start(*args, **kwargs):
        """模拟系统拒绝启动新进程。"""
        raise OSError("模拟启动失败")

    monkeypatch.setattr(update_helper_module.subprocess, "Popen", fail_start)
    result = apply_update(
        mode="install",
        kind="frozen",
        target=str(target),
        staged=str(staged),
        backup=str(backup),
        version="2.0",
        result_path=str(tmp_path / "result.json"),
        restart=["dsv.exe"],
        cwd=str(tmp_path),
    )

    assert result["ok"] is True
    assert "restartError" in result
    assert target.read_bytes() == b"new"


def test_restart_uses_argument_vector_and_detached_options(tmp_path, monkeypatch):
    """重启使用原参数列表、安装目录外工作目录与脱离进程选项。"""
    install = tmp_path / "install"
    staging = tmp_path / "staging"
    backups = tmp_path / "backups"
    work = tmp_path / "work"
    for directory in (install, staging, backups, work):
        directory.mkdir()
    target = install / "dsv.exe"
    staged = staging / "dsv.exe"
    backup = backups / "dsv.exe"
    target.write_bytes(b"old")
    staged.write_bytes(b"new")
    calls = []

    def record_start(command, **options):
        """记录脱离进程启动参数，不创建真实进程。"""
        calls.append((command, options))

    monkeypatch.setattr(update_helper_module.subprocess, "Popen", record_start)
    command = [str(target), "--option", "value with spaces"]

    result = apply_update(
        mode="install",
        kind="frozen",
        target=str(target),
        staged=str(staged),
        backup=str(backup),
        version="2.0",
        result_path=str(tmp_path / "result.json"),
        restart=command,
        cwd=str(work),
    )

    assert result["ok"] is True
    assert len(calls) == 1
    actual_command, options = calls[0]
    assert actual_command == command
    assert options["cwd"] == str(work)
    assert options["close_fds"] is True
    if update_helper_module.os.name == "nt":
        expected_flags = getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
        expected_flags |= getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
        assert options["creationflags"] == expected_flags
    else:
        assert options["start_new_session"] is True


_PORTABLE_RELATIVE_FILES = (
    "user-data/dmm-story-vault/settings.json",
    "library-root/index/marker.txt",
    "data/cache/marker.txt",
    "plugins/marker.txt",
    "updates/state.json",
)


def _make_portable_target(root: Path, marker: str = "old") -> Path:
    """构造带 portable.txt 与全部便携数据条目的文件夹版安装目录。"""
    for directory in (
        root / "user-data" / "dmm-story-vault",
        root / "library-root" / "index",
        root / "data" / "cache",
        root / "plugins",
        root / "updates",
        root / "_internal",
    ):
        directory.mkdir(parents=True, exist_ok=True)
    (root / "dsv.exe").write_bytes(f"MZ {marker}".encode())
    (root / "_internal" / "base_library.zip").write_bytes(f"runtime {marker}".encode())
    (root / "portable.txt").write_text("", encoding="utf-8")
    for relative in _PORTABLE_RELATIVE_FILES:
        root.joinpath(relative).write_text(marker, encoding="utf-8")
    return root


def _make_staged_program(root: Path, marker: str = "new") -> Path:
    """构造不含便携数据的文件夹版新程序目录。"""
    (root / "_internal").mkdir(parents=True, exist_ok=True)
    (root / "dsv.exe").write_bytes(f"MZ {marker}".encode())
    (root / "_internal" / "base_library.zip").write_bytes(f"runtime {marker}".encode())
    return root


def _assert_portable_data(root: Path, marker: str) -> None:
    """确认便携数据条目都在且内容为给定标记。"""
    assert (root / "portable.txt").is_file()
    for relative in _PORTABLE_RELATIVE_FILES:
        assert root.joinpath(relative).read_text(encoding="utf-8") == marker, relative


def test_install_frozen_portable_directory_preserves_user_data(tmp_path):
    """文件夹版便携安装整目录替换后保留便携数据，备份只留旧程序。"""
    target = _make_portable_target(tmp_path / "liovault", "old")
    staged = _make_staged_program(tmp_path / "staged")
    backup = tmp_path / "liovault.backup-old"
    result_path = tmp_path / "result.json"

    result = apply_update(
        mode="install",
        kind="frozen",
        target=str(target),
        staged=str(staged),
        backup=str(backup),
        version="2.0",
        result_path=str(result_path),
    )

    assert result["ok"] is True
    assert (target / "dsv.exe").read_bytes() == b"MZ new"
    assert (target / "_internal" / "base_library.zip").read_bytes() == b"runtime new"
    _assert_portable_data(target, "old")
    assert (backup / "dsv.exe").read_bytes() == b"MZ old"
    for name in ("portable.txt", "user-data", "library-root", "data", "plugins", "updates"):
        assert not (backup / name).exists(), name
    assert not staged.exists()
    assert _read_result(result_path)["ok"] is True


def test_rollback_frozen_portable_directory_preserves_user_data(tmp_path):
    """文件夹版便携回滚切回旧程序时同样保留当前目录里的便携数据。"""
    previous = _make_staged_program(tmp_path / "previous", "old")
    target = _make_portable_target(tmp_path / "liovault", "new")
    failed = tmp_path / "liovault.failed-new"

    result = apply_update(
        mode="rollback",
        kind="frozen",
        target=str(target),
        staged=str(previous),
        backup=str(failed),
        version="1.0",
        result_path=str(tmp_path / "result.json"),
    )

    assert result["ok"] is True
    assert (target / "dsv.exe").read_bytes() == b"MZ old"
    assert (target / "_internal" / "base_library.zip").read_bytes() == b"runtime old"
    _assert_portable_data(target, "new")
    assert (failed / "dsv.exe").read_bytes() == b"MZ new"
    for name in ("portable.txt", "user-data", "library-root", "data", "plugins", "updates"):
        assert not (failed / name).exists(), name


def test_install_portable_directory_rejects_staged_conflict(tmp_path):
    """新版本目录已含同名便携条目时在动手前拒绝替换，不改动当前安装。"""
    target = _make_portable_target(tmp_path / "liovault", "old")
    staged = _make_staged_program(tmp_path / "staged")
    (staged / "portable.txt").write_text("", encoding="utf-8")
    backup = tmp_path / "liovault.backup-old"

    result = apply_update(
        mode="install",
        kind="frozen",
        target=str(target),
        staged=str(staged),
        backup=str(backup),
        version="2.0",
        result_path=str(tmp_path / "result.json"),
    )

    assert result["ok"] is False
    assert "便携数据条目" in result["message"]
    assert (target / "dsv.exe").read_bytes() == b"MZ old"
    _assert_portable_data(target, "old")
    assert not backup.exists()
    assert staged.exists()


def test_install_portable_directory_restores_data_when_switch_fails(tmp_path, monkeypatch):
    """便携目录切换新版本失败时把已迁出的数据移回并恢复完整旧目录。"""
    target = _make_portable_target(tmp_path / "liovault", "old")
    staged = _make_staged_program(tmp_path / "staged")
    backup = tmp_path / "liovault.backup-old"
    original_replace = update_helper_module.os.replace
    monkeypatch.setattr(update_helper_module, "_RENAME_ATTEMPTS", 1)

    def fail_switch(source, destination):
        """只阻止暂存目录进入目标目录，其余替换沿用标准库。"""
        if Path(source) == staged and Path(destination) == target:
            raise OSError("模拟切换失败")
        return original_replace(source, destination)

    monkeypatch.setattr(update_helper_module.os, "replace", fail_switch)
    result = apply_update(
        mode="install",
        kind="frozen",
        target=str(target),
        staged=str(staged),
        backup=str(backup),
        version="2.0",
        result_path=str(tmp_path / "result.json"),
    )

    assert result["ok"] is False
    assert "模拟切换失败" in result["message"]
    assert "已恢复当前版本" in result["message"]
    assert (target / "dsv.exe").read_bytes() == b"MZ old"
    assert (target / "_internal" / "base_library.zip").read_bytes() == b"runtime old"
    _assert_portable_data(target, "old")
    assert not backup.exists()
    assert (staged / "dsv.exe").read_bytes() == b"MZ new"
    assert not (staged / "portable.txt").exists()
    assert not (staged / "user-data").exists()


def test_install_portable_directory_restores_target_when_moving_data_fails(tmp_path, monkeypatch):
    """迁移便携数据条目失败时撤回已移出的条目并恢复旧目录。"""
    target = _make_portable_target(tmp_path / "liovault", "old")
    staged = _make_staged_program(tmp_path / "staged")
    backup = tmp_path / "liovault.backup-old"
    original_replace = update_helper_module.os.replace
    monkeypatch.setattr(update_helper_module, "_RENAME_ATTEMPTS", 1)

    def fail_move(source, destination):
        """阻止 user-data 移入暂存目录；portable.txt 已先移出，用来验证撤回。"""
        if Path(source) == backup / "user-data" and Path(destination) == staged / "user-data":
            raise OSError("模拟迁移失败")
        return original_replace(source, destination)

    monkeypatch.setattr(update_helper_module.os, "replace", fail_move)
    result = apply_update(
        mode="install",
        kind="frozen",
        target=str(target),
        staged=str(staged),
        backup=str(backup),
        version="2.0",
        result_path=str(tmp_path / "result.json"),
    )

    assert result["ok"] is False
    assert "模拟迁移失败" in result["message"]
    assert "已恢复当前版本" in result["message"]
    assert (target / "dsv.exe").read_bytes() == b"MZ old"
    _assert_portable_data(target, "old")
    assert not backup.exists()
    assert (staged / "dsv.exe").read_bytes() == b"MZ new"
    assert not (staged / "portable.txt").exists()
    assert not (staged / "user-data").exists()


def test_source_install_ignores_portable_marker(tmp_path):
    """源码安装即使目录里有 portable.txt 也按原有整目录替换语义，不保留条目。"""
    target = _make_portable_target(tmp_path / "source-tree", "old")
    staged = _make_staged_program(tmp_path / "staged")
    backup = tmp_path / "source-tree.backup-old"

    result = apply_update(
        mode="install",
        kind="source",
        target=str(target),
        staged=str(staged),
        backup=str(backup),
        version="2.0",
        result_path=str(tmp_path / "result.json"),
    )

    assert result["ok"] is True
    assert (target / "dsv.exe").read_bytes() == b"MZ new"
    assert not (target / "portable.txt").exists()
    assert (backup / "portable.txt").is_file()
    _assert_portable_data(backup, "old")
