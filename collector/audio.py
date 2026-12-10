"""采集阶段的音频编码:把 UnityPy 解出的 PCM WAV 转成浏览器可播的 AAC(M4A)。

UnityPy 只能交出解码后的 PCM:源音频若是 Vorbis(TSKX 语音实测约 54 kbps),
WAV 会把体积放大约 13 倍;源音频若本来就是 PCM(BGM、背景语音),WAV 与源体积
相当。游戏模块在 ``export_bundle`` 里按资源类别选目标码率,与源码率保持同一
量级,避免"解码再重编码"把库撑得比下载量还大。已经是 Ogg 或 M4A 的音轨不经
这里处理,由调用方原样保留。

编码依赖 PyAV(``av``)与 numpy;缺依赖或输入不可编码时抛
:class:`AudioToolingError`,由调用方记成导出失败,不静默写入未压缩文件。
"""

from __future__ import annotations

import io
import wave

#: RIFF 文件头;``collector.unity.looks_like_audio`` 接受的前缀之一。
RIFF_MAGIC = b"RIFF"
#: M4A(ISO BMFF)在偏移 4 处有 ``ftyp`` 品牌。
M4A_BRAND = b"ftyp"

# 默认码率:单声道 128 kbps、立体声 192 kbps,与 DOTABYSS 音频导出保持一致。
# 源码本身很低的资源(TSKX 语音 Vorbis 约 54 kbps)由调用方显式传更低码率,
# 否则重编码后的体积会超过源。
AAC_BITRATE_MONO = 128_000
AAC_BITRATE_STEREO = 192_000

#: AAC-LC 支持的采样率。不在表里的源(TSKX 实测有 36.7 到 40.3 kHz 的少数
#: 语音)直接编码会得到 ``avcodec_open2`` 参数错误,必须先重采样。
AAC_SAMPLE_RATES = frozenset(
    {8000, 11025, 12000, 16000, 22050, 24000, 32000, 44100, 48000, 64000, 88200, 96000}
)


class AudioToolingError(RuntimeError):
    """音频编码工具缺失,或输入的 WAV 不支持 AAC 编码。"""


def _target_rate(sample_rate: int) -> int:
    """给非标准采样率选一个 AAC 支持的目标率。

    Args:
        sample_rate: 源采样率(Hz)。

    Returns:
        int: 源采样率已在 :data:`AAC_SAMPLE_RATES` 中时原样返回;否则
        不超过 44.1 kHz 的升到 44100,更高的升到 48000。

    复杂度:
        时间/空间 O(1)。
    """
    if sample_rate in AAC_SAMPLE_RATES:
        return sample_rate
    return 44100 if sample_rate <= 44100 else 48000


def encode_aac(wav: bytes, *, bitrate: int | None = None) -> bytes:
    """把 16-bit PCM WAV 编码成 AAC 并封装为 M4A。

    Args:
        wav: RIFF/WAVE 格式的 16-bit PCM 字节,只接受单声道或立体声。
        bitrate: 目标码率(bps);``None`` 时单声道 128 kbps、立体声 192 kbps。

    Returns:
        bytes: 以 ``ftyp`` 开头的 MP4/M4A 容器字节。

    Raises:
        AudioToolingError: 未安装 ``av``/numpy、WAV 参数不支持、WAV 没有采样,
            或 AAC 编码失败。

    复杂度:
        时间 O(采样数),空间 O(WAV 字节 + 编码后 M4A 字节)。
    """
    try:
        import av
    except ImportError as exc:
        raise AudioToolingError("缺少 av 编码器(pip install av)") from exc

    try:
        with wave.open(io.BytesIO(wav), "rb") as source:
            channels = source.getnchannels()
            sample_width = source.getsampwidth()
            sample_rate = source.getframerate()
            frame_count = source.getnframes()
            compression = source.getcomptype()
            if compression != "NONE":
                raise AudioToolingError(
                    f"WAV 参数不支持: comptype={compression!r};仅支持未压缩 PCM"
                )
            if sample_width != 2 or channels not in (1, 2):
                raise AudioToolingError(
                    "WAV 参数不支持: "
                    f"sampwidth={sample_width}, channels={channels};"
                    "仅支持 16-bit PCM、1 或 2 声道"
                )
            if frame_count == 0:
                raise AudioToolingError("WAV 没有采样: nframes=0")
            if sample_rate <= 0:
                raise AudioToolingError(f"WAV 参数不支持: framerate={sample_rate}")
            pcm = source.readframes(frame_count)
    except AudioToolingError:
        raise
    except (EOFError, ValueError, wave.Error) as exc:
        raise AudioToolingError(f"WAV 解析失败:{exc!r}") from exc

    expected_bytes = frame_count * channels * sample_width
    if len(pcm) != expected_bytes:
        raise AudioToolingError(
            "WAV 数据长度与头部不符: "
            f"nframes={frame_count}, channels={channels}, 实际字节数={len(pcm)}"
        )

    try:
        import numpy as np
    except ImportError as exc:
        raise AudioToolingError("缺少 numpy(pip install numpy)") from exc

    # WAV 的 PCM 样本按帧交错存储;PyAV 要求数组按声道分组并保持 int16。
    samples = np.frombuffer(pcm, dtype="<i2").reshape(frame_count, channels).T
    samples = np.ascontiguousarray(samples, dtype=np.int16)
    layout = "mono" if channels == 1 else "stereo"
    target_rate = _target_rate(sample_rate)
    target_bitrate = bitrate or (
        AAC_BITRATE_MONO if channels == 1 else AAC_BITRATE_STEREO
    )
    output = io.BytesIO()
    try:
        with av.open(output, "w", format="ipod") as container:
            stream = container.add_stream("aac", rate=target_rate, layout=layout)
            stream.bit_rate = target_bitrate
            try:
                frame = av.AudioFrame.from_ndarray(samples, format="s16", layout=layout)
            except ValueError as exc:
                # PyAV 19 把 s16 视为 packed 格式,立体声要求交错的一行数据;
                # s16p 才接受规范的 (声道数, 采样数) 数组。保留首选调用以兼容
                # 接受该形状的 PyAV 版本,再对当前版本切换到等价的 planar 格式。
                if channels != 2 or "Expected packed" not in str(exc):
                    raise
                frame = av.AudioFrame.from_ndarray(samples, format="s16p", layout=layout)
            frame.sample_rate = sample_rate
            frame.pts = 0
            if target_rate == sample_rate:
                frames = [frame]
            else:
                # 非标准采样率先过重采样器;flush 出来的尾部帧也要编码,否则
                # 短音频会丢掉最后几十毫秒。
                resampler = av.AudioResampler(
                    format="s16", layout=layout, rate=target_rate
                )
                frames = list(resampler.resample(frame)) + list(resampler.resample(None))
            for item in frames:
                for packet in stream.encode(item):
                    container.mux(packet)
            for packet in stream.encode():
                container.mux(packet)
    except AudioToolingError:
        raise
    except Exception as exc:
        raise AudioToolingError(f"AAC 编码失败:{exc!r}") from exc

    encoded = output.getvalue()
    if len(encoded) < 12 or encoded[4:8] != M4A_BRAND:
        raise AudioToolingError("AAC 编码结果不是 M4A 容器")
    return encoded
