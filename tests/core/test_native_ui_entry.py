"""原生 UI 派生条目的落盘与路径校验。"""

import pytest

from core.library import paths, writer
from core.library.schema import SourceRef


def test_native_ui_relpath_builds_document_and_asset_paths():
    assert paths.native_ui_relpath("tskx") == "native-ui/tskx.json"
    assert paths.native_ui_relpath("tskx", "message_bg.png") == "native-ui/tskx/message_bg.png"


@pytest.mark.parametrize("bad", ["", "..", "a/b", "a\\b", "con"])
def test_native_ui_relpath_rejects_unsafe_names(bad):
    with pytest.raises(paths.UnsafePath):
        paths.native_ui_relpath(bad)


def test_add_native_ui_writes_document_with_assets_and_passes_gate(tmp_path):
    transaction = writer.GenerationWriter(tmp_path, "tskx", "g0001")
    entry = transaction.add_native_ui("tskx", b'{"schema":1}\n', [("message_bg.png", b"png-bytes", "texture")])
    assert entry.key == "native-ui/tskx.json"
    assert entry.tags == ["native-ui"] and entry.group == "native-ui"
    assert [file.path for file in entry.files] == ["native-ui/tskx.json", "native-ui/tskx/message_bg.png"]
    assert [file.role for file in entry.files] == ["text", "texture"]
    assert entry.complete is True
    transaction.write_index(SourceRef("v1", "c1"), [entry])
    assert transaction.verify_staging().ok


def test_native_ui_files_must_be_referenced_by_index(tmp_path):
    # 写了文件却不在索引里 -> 发布闸门必须拦住(与观看扩展同一条规则)。
    transaction = writer.GenerationWriter(tmp_path, "tskx", "g0001")
    transaction.add_native_ui("tskx", b'{"schema":1}\n')
    transaction.write_index(SourceRef("v1", "c1"), [])
    report = transaction.verify_staging()
    assert report.ok is False
    assert any("原生 UI" in failure for failure in report.failures)
