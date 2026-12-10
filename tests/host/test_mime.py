"""两套 MIME 策略的用例(观看层可执行、库内一律不可执行)。"""

import pytest

from host.mime import library_mime, viewer_mime


def test_ogg_name_but_wav_content_sniffs_wav():
    """扩展名不可信:``.ogg`` 里可能是 WAV,必须按魔数判定。"""
    assert library_mime("BGM_A001_intro.ogg", b"RIFF\x00\x00\x00\x00WAVEfmt ") == "audio/wav"


def test_library_html_js_svg_are_never_active():
    """库内的可执行扩展名一律降级为 ``text/plain``(两套 MIME 策略不得合并)。"""
    for name, body in [
        ("x.html", b"<script>alert(1)</script>"),
        ("x.js", b"alert(1)"),
        ("x.svg", b"<svg onload=alert(1)>"),
    ]:
        assert library_mime(name, body) == "text/plain; charset=utf-8"


def test_library_dangerous_extensions_are_all_downgraded():
    """规格点名的其余危险扩展名同样降级(含大小写不敏感)。"""
    for name in ("x.htm", "x.mjs", "x.css", "x.xml", "X.HTML"):
        assert library_mime(name, b"payload") == "text/plain; charset=utf-8"


def test_library_magic_numbers_win_over_extension():
    """魔数优先:PNG / JPEG / OGG 的判定只看头部字节。"""
    assert library_mime("x.png", b"\x89PNG\r\n\x1a\n") == "image/png"
    assert library_mime("x.bin", b"\xff\xd8\xff\xe0") == "image/jpeg"
    assert library_mime("x.wav", b"OggS\x00\x02") == "audio/ogg"


def test_m4a_is_audio_mp4():
    """资源库导出的 ``.m4a``(MP4 容器 / AAC)映射为 ``audio/mp4``,不得落到 octet-stream。"""
    assert library_mime("a.m4a", b"\x00\x00\x00\x18ftypM4A ") == "audio/mp4"


def test_mp4_magic_wins_over_extension():
    """``ftyp`` 魔数优先于扩展名(与 ``.ogg``/``.wav`` 交叉用例同风格)。"""
    assert library_mime("x.wav", b"\x00\x00\x00\x18ftypM4A ") == "audio/mp4"
    assert library_mime("x.m4a", b"RIFF\x00\x00\x00\x00WAVEfmt ") == "audio/wav"


def test_mp4_short_head_falls_back_to_extension():
    """头部不足 8 字节时切片比较不抛异常,按扩展名兜底。"""
    assert library_mime("b.m4a", b"\x00\x00\x00") == "audio/mp4"
    assert library_mime("b.m4a", b"") == "audio/mp4"


def test_unknown_name_with_ftyp_head_is_audio_mp4():
    """未知名 + ``ftyp`` 头 → ``audio/mp4``(确认魔数优先于兜底)。"""
    assert library_mime("weird.bin", b"\x00\x00\x00\x18ftypisom") == "audio/mp4"


def test_mp4_container_is_video_only_for_video_extensions():
    """``ftyp`` 只证明是 MP4 容器:带 ``.mp4`` / ``.m4v`` 才判视频,其余按音频。"""
    head = b"\x00\x00\x00\x18ftypisom"
    assert library_mime("1.mp4", head) == "video/mp4"
    assert library_mime("1.MP4", head) == "video/mp4"
    assert library_mime("clip.m4v", head) == "video/mp4"
    assert library_mime("a.m4a", head) == "audio/mp4"
    assert library_mime("a.bin", head) == "audio/mp4"


def test_video_extension_alone_is_enough_without_a_sniffable_head():
    """头部不足 8 字节时按扩展名兜底,``.mp4`` 仍是视频而不是 octet-stream。"""
    assert library_mime("1.mp4", b"") == "video/mp4"
    assert library_mime("1.mp4", b"\x00\x00") == "video/mp4"
    # 魔数仍然优先:WAV 内容套 ``.mp4`` 名字不得被当成视频。
    assert library_mime("1.mp4", b"RIFF\x00\x00\x00\x00WAVEfmt ") == "audio/wav"


def test_library_extension_map():
    """魔数不命中时按扩展名:JSON / 文本 / 两种音频。"""
    assert library_mime("index.json", b'{"a":1}') == "application/json"
    assert library_mime("note.txt", b"hi") == "text/plain; charset=utf-8"
    assert library_mime("a.atlas", b"[x]") == "text/plain; charset=utf-8"
    assert library_mime("b.wav", b"RIFF\x00\x00\x00\x00WAVE") == "audio/wav"
    assert library_mime("c.ogg", b"OggS\x00\x00") == "audio/ogg"


def test_viewer_static_keeps_active_types():
    """观看层静态文件按扩展名给类型(页面自己加载自己,允许可执行类型)。"""
    assert viewer_mime("app/games/tskx/page.js", b"export {}") == "text/javascript"
    assert viewer_mime("index.html", b"<html>") == "text/html"


def test_viewer_static_css_and_unknown():
    """观看层的样式表与未知扩展名。"""
    assert viewer_mime("app/app.css", b"body{}") == "text/css"
    assert viewer_mime("weird.bin", b"\x00") == "application/octet-stream"


def test_unknown_and_empty_fall_back_to_octet_stream():
    """都不命中(含空名字、空内容)一律 ``application/octet-stream``。"""
    assert library_mime("weird.bin", b"\x00\x01") == "application/octet-stream"
    assert library_mime("", b"") == "application/octet-stream"


def test_real_library_audio_is_sniffed_by_content_not_extension(repo_root):
    """真实库里的 ``.ogg`` 文件内容其实是 WAV,必须判成 ``audio/wav``。

    这条不是假想:本机真实采集到的 BGM 就是"扩展名 .ogg、内容 RIFF/WAVE"。
    库不存在时跳过(新机器或清过库)。

    Args:
        repo_root: 仓库根夹具。
    """
    generation = repo_root.parent / "data" / "library-root" / "generations" / "tskx" / "g0001"
    audio = sorted(generation.glob("assets/voice/*/*.ogg"))
    if not audio:
        pytest.skip("真实库里没有 .ogg 音频,跳过")
    for path in audio:
        head = path.read_bytes()[:16]
        # 先钉住用例前提:若哪天真实内容真的变成 Ogg,这里要响,而不是悄悄失去意义。
        assert head[:4] == b"RIFF" and head[8:12] == b"WAVE", f"{path.name} 已不是 WAV 内容"
        assert library_mime(path.name, head) == "audio/wav"
