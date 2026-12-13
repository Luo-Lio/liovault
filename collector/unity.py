"""导出:把 bundle 里被清单声明的资源取成字节(不落盘,由上层写入资源库)。

迁移自 ``tools/fetch_assets.py`` 的 Unity 导出逻辑(Texture2D→PNG、
AudioClip→WAV/Ogg 原样、TextAsset 原样字节),并把结果**严格分成三类**:

- ``role`` 不在 :data:`EXPORTABLE_ROLES`(如 ``material`` / ``prefab`` / ``video``)
  → 记入 :attr:`ExportResult.not_exportable`,**不是错误**,也不丢条目;
- ``role`` 可导出但**对象缺失**(清单声明了、包里没有)→ 记入
  :attr:`ExportResult.missing`:条目仍然不完整(不产文件、``complete=false`` 进缺口),
  但**不是本轮失败**——官方清单里确实存在找不到对象的占位条目,为此丢掉整轮导出
  不划算;
- ``text`` 角色命中**内容为空**的 TextAsset(TSKX 的 ``Sound/Voice`` 下有 8 个
  ``test.txt`` / ``リネーム済イベント用.txt``)→ 按零字节文件落盘。对象确实存在,
  内容也确实为空,落成 0 字节才是忠实结果;若还去找别的同名对象,只会把「源为空」
  长期误记成缺口。``atlas`` / ``skel`` 不套用这条:空对象仍跳过,避免拿占位骨架
  顶替真骨架;
- ``role`` 可导出但**读取失败 / 音频为空 / 导出字节魔数不符** → 记入
  :attr:`ExportResult.failures`(失败不得被当作完成,且本轮不得发布);
- 其余 → 记入 :attr:`ExportResult.files`,元素为 ``(key, role, 原文件名, 字节)``。

**导出字节自检**:``texture`` 的字节必须以 PNG 魔数
开头、``audio`` 的字节必须**是 UnityPy 能合法产出的两种之一** —— WAV
(``RIFF``…``WAVE``)**或** Ogg(``OggS``),否则记 ``failures``。理由①:导出层
**不解析** bundle 的 ``SerializedFile.externals``(那层是着色器 / Spine 运行时,
只有把 bundle 交给 Unity 加载才需要);既然接受该风险,就必须能检出「因缺外部引用
而被 UnityPy 静默产出的损坏图/音」,不能当成成功。理由②:UnityPy 对**存储为 Ogg 的**
AudioClip 是**原样返回 Ogg 字节**(``AudioClipConverter.py:36-41``),只有 FSB/PCM 才
转 WAV —— 自检**只认 WAV 会把 Ogg 语音误判成失败**(→ ``ExportIncomplete`` → 代际不
激活),故用 :func:`looks_like_audio` 认这两种。

与 ``tools/fetch_assets.py`` 的差异:原工具直接落盘到 ``data/library/<段>/...``
并用 CRC32 sidecar 记账;本模块只返回字节,落盘与寻址交给 ``collector.pipeline``
经 ``core.library.writer`` 完成(库内路径规则不同)。

复杂度:``export_entries`` 为 O(#包内对象 + #条目);包只解析一次。
"""
from __future__ import annotations

import dataclasses
import io
import sys
import threading
import types

#: 能落地的角色(与 ``tools/fetch_assets.py`` 的 ``EXPORTABLE`` 同值);
#: 其余角色只记进 index,不产出文件。
EXPORTABLE_ROLES = {"texture", "atlas", "skel", "audio", "text"}

#: PNG 文件头(8 字节签名);纹理导出字节必须以它开头。
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
#: WAV 的 RIFF 头(偏移 0..3)。
RIFF_MAGIC = b"RIFF"
#: WAV 的格式标识(偏移 8..11)。
WAVE_MAGIC = b"WAVE"
#: Ogg 文件头(偏移 0..3);UnityPy 对 Ogg 存储的 AudioClip 原样返回,故也算合法音频。
OGG_MAGIC = b"OggS"

#: FMOD 守卫的状态:整个进程只试一次真实导入,结果(真实模块或占位模块)之后复用。
_fmod_guard_lock = threading.Lock()
_fmod_guard_done = False


def _fmod_unavailable(*_args, **_kwargs):
    """占位 FMOD 模块的解码入口:只在真要解 FSB/PCM 时才抛错。"""
    raise RuntimeError("FMOD 音频解码不可用:fmod_toolkit 导入失败(见 fmod_toolkit._load_error)")


def ensure_unity_export_importable() -> None:
    """让 UnityPy.export 的导入不被 FMOD 原生库加载失败拖垮。

    UnityPy 的 ``Texture2D.image`` / ``Sprite.image`` / ``AudioClip.samples``
    都从 ``UnityPy.export`` 包导入,而该包在初始化时就导入
    ``AudioClipConverter``,后者顶层 ``import fmod_toolkit``,再往下
    pyfmodex 在导入时用 ``ctypes.CDLL`` 加载 ``fmod.dll``。DLL 在冻结包里
    加载失败时(杀毒软件拦截 Temp 解压文件、旧构建漏带该 DLL 等),连纯纹理
    导出都会抛 ``PyInstallerImportError`` 整包失败。FMOD 只服务 FSB/PCM 的
    音频解码:真实模块导入失败时装一个占位模块,纹理与 Ogg/WAV/MP4 音频
    照常导出,真正需要 FMOD 的条目在取数时按单条失败上报。
    """
    global _fmod_guard_done
    if _fmod_guard_done:
        return
    with _fmod_guard_lock:
        if _fmod_guard_done:
            return
        if sys.modules.get("fmod_toolkit") is not None:
            _fmod_guard_done = True
            return
        # sys.modules 里是 None 表示有人主动堵过这个导入,直接走试导入让它
        # 抛错后装占位;其余情况正常试一次真实导入。
        try:
            import fmod_toolkit  # noqa: F401 - 延迟到导出时才试
        except Exception as exc:
            stub = types.ModuleType("fmod_toolkit")
            stub._load_error = exc  # type: ignore[attr-defined]
            stub.raw_to_wav = _fmod_unavailable  # type: ignore[attr-defined]
            stub.sound_to_wav = _fmod_unavailable  # type: ignore[attr-defined]
            stub.subsound_to_wav = _fmod_unavailable  # type: ignore[attr-defined]
            stub.get_pyfmodex_system_instance = _fmod_unavailable  # type: ignore[attr-defined]
            sys.modules["fmod_toolkit"] = stub
        _fmod_guard_done = True


@dataclasses.dataclass
class ExportResult:
    """一次导出的结果:成功文件、失败原因、缺失对象与不可导出键四份清单。

    Attributes:
        files: 成功取到的文件,元素为 ``(key, role, 原文件名, 字节)``。
        failures: 可导出但失败的原因列表(读取失败 / 音频为空 / 魔数不符)。
        not_exportable: 角色不可导出而被跳过的资源键列表(不是错误)。
        missing: 清单声明但包里不存在的对象,元素为 ``key: 未找到 ...``;条目不
            完整但不阻断本轮发布。放在最后以免改变既有位置参数的语义。
    """

    files: list[tuple[str, str, str, bytes]] = dataclasses.field(default_factory=list)
    failures: list[str] = dataclasses.field(default_factory=list)
    not_exportable: list[str] = dataclasses.field(default_factory=list)
    missing: list[str] = dataclasses.field(default_factory=list)


def export_entries(raw: bytes, entries: list[dict], *, objects_reader=None) -> ExportResult:
    """从包字节里导出清单声明的资源,返回字节而非落盘。

    先按角色分流:不可导出角色直接进 ``not_exportable``(不解析包);只要存在可导出
    条目就解析包一次,再逐个取字节并做**导出字节自检**(texture→PNG 魔数、
    audio→WAV 或 Ogg 魔数)。整包解析失败时,把每个可导出条目记入 ``failures``
    (不抛异常,由上层按「导出失败」处理);单个对象取不到只影响该条目:包里根本
    没有的记 ``missing``(不阻断发布),取到了但读不了/格式不符的记 ``failures``。

    Args:
        raw: bundle 原始字节(调用方负责先过 ``collector.fetch.check_bundle``)。
        entries: 清单条目列表,每条至少含 ``key`` 与 ``role``(其余字段不参与导出)。
        objects_reader: 可选,签名 ``objects_reader(raw) -> (textures, clips, texts)``,
            替换「用 UnityPy 解析包」这一步;默认 ``None`` → 内置 :func:`_index_objects`。
            测试可注入假对象表来构造坏字节场景(不必依赖真包,也不必 monkeypatch 私有函数)。

    Returns:
        ExportResult: 四类清单互不混淆;``files`` 里元素为 ``(key, role, 原文件名, 字节)``。

    Complexity:
        O(#包内对象 + #条目);``texts`` 匹配在最坏情况下为 O(#条目 × #文本对象)。
    """
    result = ExportResult()
    exportable = []
    for entry in entries:
        if entry["role"] in EXPORTABLE_ROLES:
            exportable.append(entry)
        else:
            result.not_exportable.append(entry["key"])
    if not exportable:
        return result

    ensure_unity_export_importable()
    try:
        if objects_reader is None:
            textures, clips, texts = _index_objects(raw)
        else:
            textures, clips, texts = objects_reader(raw)
    except Exception as exc:
        result.failures.extend("{}: 读取失败:{!r}".format(e["key"], exc) for e in exportable)
        return result

    for entry in exportable:
        key, role = entry["key"], entry["role"]
        filename = key.rsplit("/", 1)[-1]       # 原文件名:库内落盘名恒为它
        stem = filename.split(".")[0]
        try:
            data, why = _extract(role, stem, textures, clips, texts)
        except Exception as exc:
            result.failures.append(f"{key}: 读取失败:{exc!r}")
            continue
        if data is None:
            if why.startswith("未找到"):
                result.missing.append(f"{key}: {why}")
            else:
                result.failures.append(f"{key}: {why}")
            continue
        bad_magic = _magic_mismatch(role, data)
        if bad_magic is not None:               # 第 7 版:坏字节不得算成功
            result.failures.append(f"{key}: {bad_magic}")
            continue
        result.files.append((key, role, filename, data))
    return result


def looks_like_png(data) -> bool:
    """字节是否以 PNG 魔数开头。

    Args:
        data: 待检查的字节(``bytes`` / ``bytearray``;``None`` 或其它类型一律返回
            ``False``,不抛异常)。

    Returns:
        bool: 前 8 字节等于 ``\\x89PNG\\r\\n\\x1a\\n`` 时为 ``True``;空字节或短于
        8 字节时为 ``False``。

    Complexity:
        O(1)(只比较固定长度的前缀)。
    """
    if not isinstance(data, (bytes, bytearray)):
        return False
    return data[:8] == PNG_MAGIC


def looks_like_wav(data) -> bool:
    """字节是否以 WAV 头(``RIFF`` + 4 字节长度 + ``WAVE``)开头。

    Args:
        data: 待检查的字节(``bytes`` / ``bytearray``;``None`` 或其它类型一律返回
            ``False``,不抛异常)。

    Returns:
        bool: 偏移 0..3 为 ``RIFF`` 且偏移 8..11 为 ``WAVE`` 时为 ``True``;空字节、
        短于 12 字节或格式标识不符(如 ``RIFF``…``OGGS``)时为 ``False``。

    Complexity:
        O(1)(只比较固定长度的前缀)。
    """
    if not isinstance(data, (bytes, bytearray)):
        return False
    return data[:4] == RIFF_MAGIC and data[8:12] == WAVE_MAGIC


def looks_like_ogg(data) -> bool:
    """字节是否以 Ogg 魔数(``OggS``)开头。

    Args:
        data: 待检查的字节(``bytes`` / ``bytearray``;``None`` 或其它类型一律返回
            ``False``,不抛异常)。

    Returns:
        bool: 前 4 字节等于 ``OggS`` 时为 ``True``;空字节、短于 4 字节时为 ``False``。

    Complexity:
        O(1)(只比较固定长度的前缀)。
    """
    if not isinstance(data, (bytes, bytearray)):
        return False
    return data[:4] == OGG_MAGIC


def looks_like_audio(data) -> bool:
    """字节是否是 UnityPy 能合法产出的音频格式(WAV 或 Ogg)。

    UnityPy 对 FSB/PCM 存储的 AudioClip 转出 WAV,对 **Ogg 存储的原样返回 Ogg**
    (``AudioClipConverter.py:36-41``);两者都合法,故自检用本函数而不是只认 WAV。

    Args:
        data: 待检查的字节(``bytes`` / ``bytearray``;``None`` 或其它类型一律返回
            ``False``,不抛异常)。

    Returns:
        bool: :func:`looks_like_wav` 或 :func:`looks_like_ogg` 为真时为 ``True``;
        空字节、短字节或其它格式(如 ``MP3!``)为 ``False``。

    Complexity:
        O(1)(只比较固定长度的前缀)。
    """
    return looks_like_wav(data) or looks_like_ogg(data)


def _magic_mismatch(role: str, data: bytes) -> str | None:
    """按角色自检导出字节的魔数。

    Args:
        role: 条目角色。
        data: :func:`_extract` 取到的字节。

    Returns:
        str | None: 魔数不符时返回失败说明(含「魔数不符」字样,调用方会拼上键名);
        通过或该角色无魔数要求(texture / audio 之外)时返回 ``None``。
    """
    if role == "texture" and not looks_like_png(data):
        return f"魔数不符:texture 导出字节不是 PNG(前 8 字节 {data[:8]!r})"
    if role == "audio" and not looks_like_audio(data):
        return f"魔数不符:audio 导出字节既不是 RIFF/WAVE 也不是 OggS(前 12 字节 {data[:12]!r})"
    return None


def _index_objects(raw: bytes):
    """解析包,把 Texture2D / AudioClip / TextAsset 按名归到三张表里。

    Args:
        raw: bundle 原始字节。

    Returns:
        tuple[dict[str, object], dict[str, object], list[tuple[str, object]]]:
        (纹理名→对象, 音频名→对象, ``[(文本名, 对象), ...]``);读不了的对象按旧
        口径跳过,其缺失由 :func:`_extract` 记入 failures。

    Complexity:
        O(#包内对象),每个对象最多一次 ``obj.read()``。
    """
    import UnityPy  # 延迟导入:只有不可导出角色时无需加载 UnityPy

    env = UnityPy.load(raw)
    textures: dict[str, object] = {}
    clips: dict[str, object] = {}
    texts: list[tuple[str, object]] = []
    for obj in env.objects:
        kind = obj.type.name
        if kind not in ("Texture2D", "TextAsset", "AudioClip"):
            continue
        try:
            asset = obj.read()
        except Exception:
            continue
        name = getattr(asset, "m_Name", "") or ""
        if kind == "Texture2D":
            textures[name] = asset
        elif kind == "AudioClip":
            clips[name] = asset
        else:
            texts.append((name, asset))
    return textures, clips, texts


def _extract(role: str, stem: str, textures: dict, clips: dict, texts: list) -> tuple[bytes | None, str]:
    """按角色取出该条目应落地的字节。

    Args:
        role: 已确认在 :data:`EXPORTABLE_ROLES` 内的角色。
        stem: 原文件名去掉扩展名的部分(包内对象名按它匹配,迁移原口径)。
        textures: :func:`_index_objects` 产出的纹理表。
        clips: :func:`_index_objects` 产出的音频表。
        texts: :func:`_index_objects` 产出的文本表 ``[(名, 对象), ...]``。

    Returns:
        tuple[bytes | None, str]: 取到时为 ``(字节, "")``;取不到时为
        ``(None, 原因)``——原因以「未找到」开头表示包里没有该对象(调用方记
        ``missing``),其余(音频为空等)记 ``failures``。``text`` 角色只要命中
        同名 TextAsset 就返回,内容为空时返回 ``b""``(空占位是真实内容)。
    """
    if role == "texture":
        asset = textures.get(stem)
        if asset is None:
            return None, f"未找到 Texture2D {stem!r}"
        buf = io.BytesIO()
        asset.image.save(buf, format="PNG")     # BytesIO 无文件名,必须显式给格式
        return buf.getvalue(), ""
    if role == "audio":
        asset = clips.get(stem)
        if asset is None:
            return None, f"未找到 AudioClip {stem!r}"
        samples = asset.samples or {}
        if not samples:
            return None, "音频为空"
        return next(iter(samples.values())), ""  # 多采样时取第一个(迁移原口径)
    # atlas / skel / text:按「文本 vs 二进制」与对象名匹配 TextAsset
    want_binary = role == "skel"
    empty_text_match = False
    for name, asset in texts:
        body = text_bytes(asset)
        matched = name == stem or name.startswith(stem)
        if not body:
            # 空 TextAsset 是官方占位对象:只有 text 角色按零字节落盘,atlas / skel
            # 继续跳过,免得拿空对象顶替真内容。先记住,等确认没有非空同名对象。
            if role == "text" and matched:
                empty_text_match = True
            continue
        if looks_text(body) == want_binary:
            continue
        if matched:
            return body, ""
    if empty_text_match:
        return b"", ""
    return None, f"未找到 TextAsset {stem!r}"


def text_bytes(asset) -> bytes:
    """TextAsset → bytes(文本与二进制都要原样落地)。

    Args:
        asset: UnityPy 的 TextAsset 对象。

    Returns:
        bytes: ``m_Script``(或旧字段 ``script``)的字节;``str`` 时按 UTF-8 +
        ``surrogateescape`` 编码(保证非法字节可回写),缺失时返回 ``b""``。
    """
    body = getattr(asset, "m_Script", None)
    if body is None:
        body = getattr(asset, "script", None)
    if isinstance(body, str):
        return body.encode("utf-8", errors="surrogateescape")
    return body or b""


def looks_text(data: bytes) -> bool:
    """内容是不是可读文本(用来区分 spine 的 atlas 与 skel)。

    Args:
        data: 待判定字节。

    Returns:
        bool: 能按 UTF-8 解码为 ``True``,否则 ``False``。
    """
    try:
        data.decode("utf-8")
        return True
    except UnicodeDecodeError:
        return False


def read_bundle(path, stems=frozenset()):
    """扫描一个包的**全部**对象名与类型,并按需取出指定对象的字节。

    与 :func:`_index_objects` 的区别:那个只收三类可导出对象(导出用),这里收
    全部类型 —— 归因要能说出「对象在包里,但类型是 MonoBehaviour,导出规则不
    覆盖」,只收三类会把这种情况误报成「源站没有」。

    Args:
        path: 包文件路径(``Path`` 或字符串)。
        stems: 需要取字节的对象名集合;空集表示只取对象表(浅层归因)。

    Returns:
        BundleScan: ``objects`` 为 对象名 → 类型名列表,``blobs`` 为取到的字节。

    Raises:
        OSError: 包读不出来(调用方 ``core.library.gaps.scan_package`` 会接住
            并记成 ``unreadable-bundle``)。

    Complexity:
        O(#包内对象);``stems`` 非空时额外做至多 5 次字节提取尝试。
    """
    from pathlib import Path

    from core.library.gaps import BundleScan

    raw = Path(path).read_bytes()
    ensure_unity_export_importable()
    import UnityPy  # 延迟导入:只有真扫包时才需要

    env = UnityPy.load(raw)
    objects: dict[str, list[str]] = {}
    textures: dict[str, object] = {}
    clips: dict[str, object] = {}
    texts: list[tuple[str, object]] = []
    wanted = set(stems)
    for obj in env.objects:
        kind = obj.type.name
        try:
            asset = obj.read()
        except Exception:
            continue
        name = getattr(asset, "m_Name", "") or ""
        if not name:
            continue
        objects.setdefault(name, []).append(kind)
        if name not in wanted:
            continue
        # 命中目标名才留引用:包内对象动辄上百个,全留会白占内存。
        if kind == "Texture2D":
            textures[name] = asset
        elif kind == "AudioClip":
            clips[name] = asset
        elif kind == "TextAsset":
            texts.append((name, asset))

    blobs: dict[str, bytes] = {}
    for name in wanted:
        if name not in objects:
            continue
        # 不知道条目原本的 role,就按导出侧的五个角色依次试:任一能取出非空字节,
        # 就说明"这个对象现在拿得到数据,当初却没落地"。
        for role in ("texture", "audio", "atlas", "skel", "text"):
            try:
                data, _why = _extract(role, name, textures, clips, texts)
            except Exception:
                continue
            if data:
                blobs[name] = data
                break
    return BundleScan(objects=objects, blobs=blobs)
