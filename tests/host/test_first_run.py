"""首次启动存储位置、旧数据发现与复制迁移用例。"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from core import paths
from host import first_run
from host.first_run import (
    HEADROOM_BYTES,
    STORAGE_DIRS,
    FirstRunError,
    LegacyData,
    default_storage_root,
    discover_legacy,
    ensure_layout,
    migrate_legacy,
    prepare_storage,
)
from host.settings import Settings


class _FakeUI:
    """可记录选择、迁移进度和错误的向导替身。"""

    def __init__(self, choice: tuple[str, Path | None] | None) -> None:
        self.choice = choice
        self.errors: list[str] = []
        self.progress: list[tuple[int, int, int, int]] = []
        self.finished = False

    def choose(self, legacy: LegacyData) -> tuple[str, Path | None] | None:
        assert isinstance(legacy, LegacyData)
        return self.choice

    def migration_progress(
        self, copied_bytes: int, total_bytes: int, copied_files: int, total_files: int
    ) -> None:
        self.progress.append((copied_bytes, total_bytes, copied_files, total_files))

    def finish_migration(self) -> None:
        self.finished = True

    def error(self, message: str) -> None:
        self.errors.append(message)


@pytest.fixture
def settings_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """把首次启动设置写入临时目录。"""
    path = tmp_path / "settings.json"
    monkeypatch.setattr("host.settings.settings_path", lambda: path)
    return path


def _set_disk_space(monkeypatch: pytest.MonkeyPatch, free: int = 8 * 1024**3) -> None:
    """为迁移用例提供足够空间，不依赖测试磁盘容量。"""
    monkeypatch.setattr(
        "host.first_run.shutil.disk_usage",
        lambda _path: SimpleNamespace(total=free, used=0, free=free),
    )


def test_ensure_layout_creates_all_directories_and_is_idempotent(tmp_path: Path) -> None:
    """布局包含四个固定目录，重复调用不影响已有内容。"""
    root = tmp_path / "storage"
    (root / "data" / "keep").mkdir(parents=True)
    marker = root / "data" / "keep" / "value.txt"
    marker.write_text("keep", encoding="utf-8")

    assert ensure_layout(root) == root
    assert ensure_layout(root) == root
    assert all((root / name).is_dir() for name in STORAGE_DIRS)
    assert marker.read_text(encoding="utf-8") == "keep"


def test_ensure_layout_rejects_relative_and_file_root(tmp_path: Path) -> None:
    """相对路径与被文件占用的存储根均给出明确错误。"""
    with pytest.raises(FirstRunError, match="绝对路径"):
        ensure_layout(Path("relative-storage"))
    file_root = tmp_path / "storage-file"
    file_root.write_text("x", encoding="utf-8")
    with pytest.raises(FirstRunError, match="不是目录"):
        ensure_layout(file_root)


def test_discover_legacy_finds_configured_library_and_nonempty_data(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """识别 settings.libraryRoot 与旧 data 目录，忽略空目录。"""
    old_library = tmp_path / "old-library"
    old_library.mkdir()
    (old_library / "library.json").write_text("{}", encoding="utf-8")
    old_root = tmp_path / "old-root"
    (old_root / "data").mkdir(parents=True)
    (old_root / "data" / "cache.bin").write_bytes(b"cache")
    (old_root / "plugins").mkdir()
    monkeypatch.setattr(first_run, "writable_root", lambda: old_root)
    monkeypatch.setattr(first_run, "default_library_hint", lambda: tmp_path / "default-lib")

    found = discover_legacy(Settings(library_root=str(old_library)))

    assert found.library == old_library
    assert found.data_root == old_root
    assert found.sources == (("data", old_root / "data"),)
    assert found.has_data is True


def test_discover_legacy_empty_directories_are_not_data(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """空库与空可写子目录不触发旧数据迁移提示。"""
    old_root = tmp_path / "old-root"
    for name in ("data", "plugins", "updates"):
        (old_root / name).mkdir(parents=True)
    empty_library = tmp_path / "empty-library"
    empty_library.mkdir()
    monkeypatch.setattr(first_run, "writable_root", lambda: old_root)
    monkeypatch.setattr(first_run, "default_library_hint", lambda: empty_library)

    found = discover_legacy(Settings())

    assert found.library is None
    assert found.sources == ()
    assert found.has_data is False


def test_migrate_legacy_copies_files_keeps_sources_and_cleans_staging(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """库与 data 文件复制后内容一致，旧源保持不变且无残留暂存目录。"""
    old_library = tmp_path / "old-library"
    (old_library / "nested").mkdir(parents=True)
    (old_library / "nested" / "story.json").write_text("故事", encoding="utf-8")
    old_data = tmp_path / "old-root" / "data"
    old_data.mkdir(parents=True)
    (old_data / "cache.bin").write_bytes(b"cache-bytes")
    destination = tmp_path / "new-storage"
    legacy = LegacyData(
        library=old_library,
        data_root=old_data.parent,
        sources=(("data", old_data),),
    )
    _set_disk_space(monkeypatch)
    updates: list[tuple[int, int, int, int]] = []

    migrate_legacy(legacy, destination, progress=lambda *values: updates.append(values))

    assert (destination / "library-root" / "nested" / "story.json").read_text(
        encoding="utf-8"
    ) == "故事"
    assert (destination / "data" / "cache.bin").read_bytes() == b"cache-bytes"
    assert (old_library / "nested" / "story.json").is_file()
    assert (old_data / "cache.bin").is_file()
    assert not (destination / ".liovault-migrating").exists()
    total_bytes = len("故事".encode()) + len(b"cache-bytes")
    assert updates[-1] == (total_bytes, total_bytes, 2, 2)


def test_migrate_legacy_rejects_nonempty_target_and_nested_destination(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """拒绝占用目标目录，也不能在源目录内创建目标。"""
    source = tmp_path / "source"
    source.mkdir()
    (source / "old.txt").write_text("old", encoding="utf-8")
    legacy = LegacyData(library=source, data_root=tmp_path, sources=())
    destination = tmp_path / "destination"
    (destination / "library-root").mkdir(parents=True)
    (destination / "library-root" / "conflict.txt").write_text("x", encoding="utf-8")
    with pytest.raises(FirstRunError, match="必须为空"):
        migrate_legacy(legacy, destination)

    nested_destination = source / "new-storage"
    with pytest.raises(FirstRunError, match="互相包含"):
        migrate_legacy(legacy, nested_destination)
    assert not nested_destination.exists()
    assert (source / "old.txt").read_text(encoding="utf-8") == "old"


def test_migrate_legacy_skips_source_already_at_final_path(tmp_path: Path) -> None:
    """旧库已经位于目标 library-root 时跳过复制且保留原内容。"""
    destination = tmp_path / "storage"
    source = destination / "library-root"
    source.mkdir(parents=True)
    (source / "library.json").write_text("{}", encoding="utf-8")
    legacy = LegacyData(library=source, data_root=tmp_path, sources=())

    migrate_legacy(legacy, destination)

    assert (source / "library.json").read_text(encoding="utf-8") == "{}"
    assert not (destination / ".liovault-migrating").exists()


def test_migrate_legacy_reports_insufficient_space(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """目标磁盘未达到文件总量加预留空间时拒绝迁移。"""
    source = tmp_path / "source"
    source.mkdir()
    (source / "old.txt").write_bytes(b"x")
    legacy = LegacyData(library=source, data_root=tmp_path, sources=())
    _set_disk_space(monkeypatch, free=HEADROOM_BYTES)

    with pytest.raises(FirstRunError, match="需要至少"):
        migrate_legacy(legacy, tmp_path / "destination")


def test_prepare_storage_explicit_root_saves_and_activates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, settings_file: Path
) -> None:
    """显式存储根创建布局、固定库根、保存设置并激活进程路径。"""
    root = tmp_path / "explicit-storage"
    prepared = prepare_storage(Settings(), storage=root)

    assert prepared is not None
    assert prepared.storage_root == str(root)
    assert prepared.library_root == str(root / "library-root")
    assert paths.storage_root() == root
    saved = json.loads(settings_file.read_text(encoding="utf-8"))
    assert saved["storageRoot"] == str(root)
    assert all((root / name).is_dir() for name in STORAGE_DIRS)


def test_prepare_storage_fresh_choice_saves_selected_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, settings_file: Path
) -> None:
    """fresh 选择建立新布局并持久化新根。"""
    old_root = tmp_path / "old-root"
    old_root.mkdir()
    monkeypatch.setattr(first_run, "writable_root", lambda: old_root)
    monkeypatch.setattr(first_run, "default_library_hint", lambda: tmp_path / "old-library")
    selected = tmp_path / "fresh-root"
    ui = _FakeUI(("fresh", selected))

    prepared = prepare_storage(Settings(), interactive=True, ui=ui)

    assert prepared is not None
    assert prepared.storage_root == str(selected)
    assert paths.storage_root() == selected
    assert json.loads(settings_file.read_text(encoding="utf-8"))["storageRoot"] == str(selected)
    assert (selected / "library-root").is_dir()


def test_prepare_storage_migrate_choice_copies_and_saves(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    settings_file: Path,
) -> None:
    """migrate 选择先复制旧库/数据，再写入并激活新布局。"""
    old_root = tmp_path / "old-root"
    old_data = old_root / "data"
    old_data.mkdir(parents=True)
    (old_data / "cache.bin").write_bytes(b"cache")
    old_library = tmp_path / "old-library"
    old_library.mkdir()
    (old_library / "library.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(first_run, "writable_root", lambda: old_root)
    monkeypatch.setattr(first_run, "default_library_hint", lambda: old_library)
    _set_disk_space(monkeypatch)
    selected = tmp_path / "migrated-root"
    ui = _FakeUI(("migrate", selected))

    prepared = prepare_storage(Settings(), interactive=True, ui=ui)

    assert prepared is not None
    assert prepared.library_root == str(selected / "library-root")
    assert (selected / "library-root" / "library.json").is_file()
    assert (selected / "data" / "cache.bin").read_bytes() == b"cache"
    assert (old_library / "library.json").is_file()
    assert (old_data / "cache.bin").is_file()
    assert ui.progress
    assert ui.finished is True
    assert json.loads(settings_file.read_text(encoding="utf-8"))["storageRoot"] == str(selected)


def test_prepare_storage_keep_choice_pins_legacy_locations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, settings_file: Path
) -> None:
    """keep 选择设置存储根为旧可写根，并保留旧库位置。"""
    old_root = tmp_path / "old-root"
    old_root.mkdir()
    old_library = tmp_path / "old-library"
    old_library.mkdir()
    (old_library / "library.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(first_run, "writable_root", lambda: old_root)
    monkeypatch.setattr(first_run, "default_library_hint", lambda: old_library)
    ui = _FakeUI(("keep", None))

    prepared = prepare_storage(Settings(), interactive=True, ui=ui)

    assert prepared is not None
    assert prepared.storage_root == str(old_root)
    assert prepared.library_root == str(old_library)
    assert paths.storage_root() == old_root
    assert json.loads(settings_file.read_text(encoding="utf-8"))["libraryRoot"] == str(
        old_library
    )


def test_prepare_storage_cancel_returns_none_without_writing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, settings_file: Path
) -> None:
    """取消向导返回 None，不修改设置或进程存储根。"""
    old_root = tmp_path / "old-root"
    old_root.mkdir()
    monkeypatch.setattr(first_run, "writable_root", lambda: old_root)
    monkeypatch.setattr(first_run, "default_library_hint", lambda: tmp_path / "old-library")

    assert prepare_storage(Settings(), interactive=True, ui=_FakeUI(None)) is None
    assert not settings_file.exists()
    assert paths.storage_root() is None


def test_prepare_storage_migration_failure_keeps_settings_and_old_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, settings_file: Path
) -> None:
    """迁移目标冲突时回退原设置，报告错误且不落盘。"""
    old_root = tmp_path / "old-root"
    old_data = old_root / "data"
    old_data.mkdir(parents=True)
    (old_data / "old.bin").write_bytes(b"old")
    monkeypatch.setattr(first_run, "writable_root", lambda: old_root)
    monkeypatch.setattr(first_run, "default_library_hint", lambda: tmp_path / "old-library")
    selected = tmp_path / "new-root"
    conflict = selected / "data"
    conflict.mkdir(parents=True)
    (conflict / "occupied.txt").write_text("occupied", encoding="utf-8")
    ui = _FakeUI(("migrate", selected))
    original = Settings(port=1234)

    prepared = prepare_storage(original, interactive=True, ui=ui)

    assert prepared is original
    assert prepared.storage_root == ""
    assert ui.errors and "必须为空" in ui.errors[0]
    assert not settings_file.exists()
    assert paths.storage_root() is None
    assert (old_data / "old.bin").read_bytes() == b"old"


def test_prepare_storage_settings_save_failure_keeps_new_root_active(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """设置落盘失败时提示错误，但返回并激活本次运行的新设置。"""
    old_root = tmp_path / "old-root"
    old_root.mkdir()
    monkeypatch.setattr(first_run, "writable_root", lambda: old_root)
    monkeypatch.setattr(first_run, "default_library_hint", lambda: tmp_path / "old-library")
    monkeypatch.setattr(
        first_run, "save_settings", lambda _settings: (_ for _ in ()).throw(OSError("只读"))
    )
    selected = tmp_path / "new-root"
    ui = _FakeUI(("fresh", selected))

    prepared = prepare_storage(Settings(), interactive=True, ui=ui)

    assert prepared is not None
    assert prepared.storage_root == str(selected)
    assert paths.storage_root() == selected
    assert ui.errors and "只读" in ui.errors[0]


def test_default_storage_root_is_absolute() -> None:
    """平台默认建议路径始终为绝对路径。"""
    assert default_storage_root().is_absolute()
