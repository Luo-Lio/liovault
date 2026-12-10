# tests/collector/test_audio.py
"""共享 AAC 编码器的边界测试。

编码器是所有游戏导出音频的公共出口,这里按输入维度把边界值列全:
采样率(标准 / 非标准 / 极低)、声道(1 / 2 / 3)、采样位宽(8 / 16)、
采样数(0 / 1 / 长音轨),再加上坏字节与缺依赖两条失败路径。
"""

import io
import math
import struct
import sys
import wave

import pytest

from collector.audio import (
    AAC_BITRATE_MONO,
    AudioToolingError,
    _target_rate,
    encode_aac,
)


def _pcm_wav(*, channels: int = 1, sample_rate: int = 8_000, frames: int = 1) -> bytes:
    """构造指定参数的 16-bit PCM WAV(440 Hz 正弦,默认单声道)。"""
    samples = []
    for index in range(frames):
        value = int(10_000 * math.sin(2 * math.pi * 440 * index / sample_rate))
        samples.extend([value] * channels)
    payload = struct.pack(f"<{len(samples)}h", *samples)
    output = io.BytesIO()
    with wave.open(output, "wb") as wav_file:
        wav_file.setnchannels(channels)
        wav_file.setsampwidth(2)
        wav_file.setframerate(sample_rate)
        wav_file.writeframes(payload)
    return output.getvalue()


def _header_only_wav(*, channels: int, sampwidth: int, frames: int) -> bytes:
    """构造指定声道数、采样宽度和帧数的 WAV(内容按位宽补零)。"""
    output = io.BytesIO()
    with wave.open(output, "wb") as wav_file:
        wav_file.setnchannels(channels)
        wav_file.setsampwidth(sampwidth)
        wav_file.setframerate(8_000)
        wav_file.writeframes(b"\x00" * channels * sampwidth * frames)
    return output.getvalue()


def _duration(encoded: bytes) -> float:
    """用 PyAV 读回编码结果的时长(秒)。"""
    av = pytest.importorskip("av")
    with av.open(io.BytesIO(encoded), "r") as container:
        return container.duration / av.time_base


def _sample_rate(encoded: bytes) -> int:
    """用 PyAV 读回编码结果的采样率。"""
    av = pytest.importorskip("av")
    with av.open(io.BytesIO(encoded), "r") as container:
        return container.streams.audio[0].rate


def test_encode_aac_encodes_44k_mono_to_m4a():
    """44.1 kHz 单声道:输出是 M4A、体积小于源、时长保留。"""
    wav = _pcm_wav(sample_rate=44_100, frames=22_050)

    encoded = encode_aac(wav)

    assert encoded[4:8] == b"ftyp"
    assert len(encoded) < len(wav)
    assert 0.45 <= _duration(encoded) <= 0.55


@pytest.mark.parametrize("channels", [1, 2])
def test_encode_aac_supports_mono_and_stereo(channels):
    """单声道与立体声都编码成 M4A。"""
    encoded = encode_aac(_pcm_wav(channels=channels, frames=8_000))

    assert encoded[4:8] == b"ftyp"


def test_encode_aac_accepts_single_sample():
    """恰好一个采样也要成功,不能因空帧崩溃。"""
    encoded = encode_aac(_pcm_wav(sample_rate=8_000, frames=1))

    assert encoded[4:8] == b"ftyp"


def test_encode_aac_resamples_nonstandard_rate():
    """非标准采样率先重采样再编码,时长保持不变。"""
    wav = _pcm_wav(sample_rate=37_453, frames=37_453)

    encoded = encode_aac(wav)

    assert encoded[4:8] == b"ftyp"
    assert _sample_rate(encoded) == 44_100
    assert 0.9 <= _duration(encoded) <= 1.1


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        (8_000, 8_000),
        (37_453, 44_100),
        (44_100, 44_100),
        (48_000, 48_000),
        (50_000, 48_000),
    ],
)
def test_target_rate_maps_nonstandard_rates(source, expected):
    """非标准率按不超过 44.1 kHz 升到 44100、更高的升到 48000。"""
    assert _target_rate(source) == expected


def test_encode_aac_honours_explicit_bitrate():
    """显式码率生效:64 kbps 的结果明显小于默认 128 kbps。"""
    wav = _pcm_wav(sample_rate=44_100, frames=44_100)

    low = encode_aac(wav, bitrate=64_000)
    default = encode_aac(wav)

    assert AAC_BITRATE_MONO == 128_000
    assert len(low) < len(default)


def test_encode_aac_rejects_8_bit_wav_with_actual_value():
    """8-bit WAV 被拒绝,错误里带实际采样宽度。"""
    with pytest.raises(AudioToolingError, match="sampwidth=1"):
        encode_aac(_header_only_wav(channels=1, sampwidth=1, frames=1))


def test_encode_aac_rejects_three_channels_with_actual_value():
    """三声道 WAV 被拒绝,错误里带实际声道数。"""
    with pytest.raises(AudioToolingError, match="channels=3"):
        encode_aac(_header_only_wav(channels=3, sampwidth=2, frames=1))


def test_encode_aac_rejects_zero_samples_with_actual_value():
    """零采样 WAV 被拒绝,错误里带 nframes=0。"""
    with pytest.raises(AudioToolingError, match="nframes=0"):
        encode_aac(_header_only_wav(channels=1, sampwidth=2, frames=0))


def test_encode_aac_rejects_truncated_payload():
    """数据块被截断时报长度不符,不产出半截音频。"""
    wav = _pcm_wav(sample_rate=8_000, frames=800)

    with pytest.raises(AudioToolingError, match="数据长度与头部不符"):
        encode_aac(wav[: len(wav) - 400])


@pytest.mark.parametrize("payload", [b"", b"not a wav at all", b"RIFF"])
def test_encode_aac_rejects_non_wav_bytes(payload):
    """非 WAV 字节统一报解析失败。"""
    with pytest.raises(AudioToolingError, match="WAV 解析失败"):
        encode_aac(payload)


def test_encode_aac_reports_missing_av(monkeypatch):
    """缺少 av 时报可诊断的错误,不抛 ImportError。"""
    monkeypatch.setitem(sys.modules, "av", None)

    with pytest.raises(AudioToolingError, match="缺少 av"):
        encode_aac(_pcm_wav())


def test_encode_aac_reports_missing_numpy(monkeypatch):
    """缺少 numpy 时报可诊断的错误。"""
    pytest.importorskip("av")
    monkeypatch.setitem(sys.modules, "numpy", None)

    with pytest.raises(AudioToolingError, match="缺少 numpy"):
        encode_aac(_pcm_wav())
