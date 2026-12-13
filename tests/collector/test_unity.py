# tests/collector/test_unity.py
import sys
import types

import pytest

import collector.unity as unity_mod
from collector.unity import (
    ensure_unity_export_importable,
    export_entries,
    looks_like_audio,
    looks_like_ogg,
    looks_like_png,
    looks_like_wav,
)


def test_not_exportable_role_is_listed_not_dropped():
    r = export_entries(b"", [{"key": "a/b.mat", "role": "material", "section": "x"}])
    assert r.files == [] and r.not_exportable == ["a/b.mat"] and r.failures == []

def test_missing_object_is_reported_but_not_fatal():
    """包里没有的占位对象进 missing:条目仍不完整,但不丢整轮导出。"""
    r = export_entries(b"", [{"key": "a/b.png", "role": "texture", "section": "x"}])
    assert r.files == [] and r.failures == []
    assert r.missing and "未找到" in r.missing[0] and "a/b.png" in r.missing[0]

class _TextAsset:
    """只带 ``_extract`` 需要的两个属性。"""

    def __init__(self, name, body):
        self.m_Name = name
        self.m_Script = body


def test_empty_text_asset_is_written_as_a_zero_byte_file():
    """源对象确实存在但内容为空:落成 0 字节才算忠实,不能长期报成缺口。"""
    key = "Assets/AssetBundles/Sound/Voice/MainScenario/MainScenario0000/test.txt"
    r = export_entries(
        b"", [{"key": key, "role": "text", "section": "sound"}],
        objects_reader=lambda raw: ({}, {}, [("test", _TextAsset("test", ""))]),
    )
    assert r.missing == [] and r.failures == []
    assert r.files == [(key, "text", "test.txt", b"")]


def test_empty_text_asset_does_not_shadow_a_nonempty_sibling():
    """同名前缀下既有空占位又有真内容时,必须取真内容。"""
    key = "Assets/AssetBundles/Sound/Voice/a/test.txt"
    r = export_entries(
        b"", [{"key": key, "role": "text", "section": "sound"}],
        objects_reader=lambda raw: (
            {}, {},
            [("test", _TextAsset("test", "")), ("test_data", _TextAsset("test_data", "real"))],
        ),
    )
    assert r.files == [(key, "text", "test.txt", b"real")]


@pytest.mark.parametrize("role", ["atlas", "skel"])
def test_empty_text_asset_is_still_missing_for_atlas_and_skel(role):
    """空对象不能顶替真骨架/图集,这两类仍按缺失上报。"""
    key = "Assets/AssetBundles/Adventure/Spine/AE_0001/AE_0001.atlas.txt"
    r = export_entries(
        b"", [{"key": key, "role": role, "section": "adventure"}],
        objects_reader=lambda raw: ({}, {}, [("AE_0001.atlas", _TextAsset("AE_0001.atlas", ""))]),
    )
    assert r.files == [] and r.failures == []
    assert r.missing and "未找到" in r.missing[0]


def test_cache_gated_export_real_bundle(cache_root):
    p = cache_root / "bundle" / "a59fd3ab5360513b101628067483d8b8.bundle"
    if not p.is_file():
        pytest.skip("未缓存 stills bundle")
    r = export_entries(p.read_bytes(), [{"key": "Assets/AssetBundles/Stills/st_1001001/st_1001001.png",
                                         "role": "texture", "section": "stills"}])
    assert r.failures == [] and r.files[0][2] == "st_1001001.png"
    assert r.files[0][3][:8] == b"\x89PNG\r\n\x1a\n"      # 真导出的图必须是合法 PNG(第 7 版补充)

class _BrokenTexture:
    """假纹理:save() 写出的不是 PNG。"""
    class _Image:
        def save(self, fp, format=None):
            fp.write(b"NOTAPNG!" + b"\x00" * 8)
    image = _Image()

def test_looks_like_png_wav_ogg_are_pure_and_bounds_safe():
    assert looks_like_png(b"\x89PNG\r\n\x1a\n" + b"x")
    assert not looks_like_png(b"\x89PNG") and not looks_like_png(b"")     # 短/空 -> False,不抛
    assert not looks_like_png(None)
    assert looks_like_wav(b"RIFF" + b"\x00" * 4 + b"WAVE" + b"x")
    assert not looks_like_wav(b"RIFF" + b"\x00" * 4 + b"OGGS") and not looks_like_wav(b"")
    assert looks_like_ogg(b"OggS" + b"\x00" * 8)
    assert not looks_like_ogg(b"Ogg") and not looks_like_ogg(b"")
    assert looks_like_audio(b"RIFF" + b"\x00" * 4 + b"WAVE")
    assert looks_like_audio(b"OggS" + b"\x00" * 8)                        # 第 7.1 版:Ogg 也是合法音频
    assert not looks_like_audio(b"MP3!") and not looks_like_audio(b"")

def test_non_png_texture_bytes_are_a_failure_not_a_file():
    r = export_entries(b"", [{"key": "a/b.png", "role": "texture", "section": "x"}],
                       objects_reader=lambda raw: ({"b": _BrokenTexture()}, {}, []))
    assert r.files == [] and r.failures
    assert "魔数" in r.failures[0] and "a/b.png" in r.failures[0]

def test_non_audio_bytes_are_a_failure_not_a_file():
    class _BrokenAudio:
        class _Samples:
            def __init__(self, name): self.name = name
            def __getitem__(self, k): return b"MP3!" + b"\x00" * 8
        samples = None
        m_Name = "b"
        def __init__(self): self.samples = {"b.ogg": b"MP3!" + b"\x00" * 8}
    r = export_entries(b"", [{"key": "a/b.ogg", "role": "audio", "section": "x"}],
                       objects_reader=lambda raw: ({}, {"b": _BrokenAudio()}, []))
    assert r.files == [] and r.failures and "魔数" in r.failures[0]

def test_valid_magic_bytes_still_pass():
    # 正对照:自检不是无条件判失败,只拦坏字节
    class _OkAudio:
        def __init__(self): self.samples = {"b.wav": b"RIFF" + b"\x00" * 4 + b"WAVE" + b"x"}
        m_Name = "b"
    r = export_entries(b"", [{"key": "a/b.wav", "role": "audio", "section": "x"}],
                       objects_reader=lambda raw: ({}, {"b": _OkAudio()}, []))
    assert r.failures == [] and len(r.files) == 1

def test_valid_ogg_audio_bytes_still_pass():
    # 第 7.1 版防回归(超出计划块的补充):自检必须走 looks_like_audio 而非只认 WAV,
    # 否则 Ogg 语音会被误判失败 -> ExportIncomplete -> 代际不激活
    class _OggAudio:
        def __init__(self): self.samples = {"b.ogg": b"OggS" + b"\x00" * 8}
        m_Name = "b"
    r = export_entries(b"", [{"key": "a/b.ogg", "role": "audio", "section": "x"}],
                       objects_reader=lambda raw: ({}, {"b": _OggAudio()}, []))
    assert r.failures == [] and len(r.files) == 1

def test_fmod_guard_keeps_real_module(monkeypatch):
    """真实 fmod_toolkit 已加载时守卫什么都不做,不替换模块。"""
    fake_real = types.ModuleType("fmod_toolkit")
    monkeypatch.setattr(unity_mod, "_fmod_guard_done", False)
    monkeypatch.setitem(sys.modules, "fmod_toolkit", fake_real)
    ensure_unity_export_importable()
    assert sys.modules["fmod_toolkit"] is fake_real

def test_texture_export_survives_broken_fmod_import(monkeypatch):
    """fmod.dll 加载失败时纹理不该陪葬,只有真需要 FMOD 的音频条目失败。

    假纹理的 image 属性模拟 UnityPy 的链路:取图先导入 fmod_toolkit
    (等价于 UnityPy.export 初始化时导入 AudioClipConverter)。守卫应
    在导出前装好占位模块让纹理照常落地;FSB 音频调用占位解码入口时
    只坏自己这一条。
    """
    class _FakeImage:
        def save(self, fp, format=None):
            fp.write(b"\x89PNG\r\n\x1a\n" + b"\x00" * 8)

    class _TextureViaExport:
        @property
        def image(self):
            import fmod_toolkit  # noqa: F401 - 模拟 UnityPy.export 顶层导入

            return _FakeImage()

    class _FsbAudio:
        m_Name = "c"

        @property
        def samples(self):
            import fmod_toolkit

            return fmod_toolkit.raw_to_wav(b"FSB5" + b"\x00" * 8, "c", 1, 44100)

    monkeypatch.setattr(unity_mod, "_fmod_guard_done", False)
    monkeypatch.setitem(sys.modules, "fmod_toolkit", None)
    r = export_entries(
        b"",
        [
            {"key": "a/b.png", "role": "texture", "section": "x"},
            {"key": "a/c.fsb", "role": "audio", "section": "x"},
        ],
        objects_reader=lambda raw: ({"b": _TextureViaExport()}, {"c": _FsbAudio()}, []),
    )
    assert len(r.files) == 1 and r.files[0][0] == "a/b.png"
    assert r.failures and "a/c.fsb" in r.failures[0] and "FMOD" in r.failures[0]
