"""观看服务的两套 MIME 策略。

- :func:`viewer_mime` —— 观看层**静态文件**(``viewer/`` 下的页面、脚本、样式)
  可以是 ``text/html`` / ``text/javascript`` / ``text/css``:它们与页面同源,
  本来就由页面自己加载;
- :func:`library_mime` —— 库内文件**一律不得被当成可执行内容**:先按魔数嗅探
  (扩展名不可信,``.ogg`` 里可能是 WAV),再按扩展名映射,危险扩展名降级为
  ``text/plain; charset=utf-8``,都不命中 → ``application/octet-stream``。

两套策略**不得合并**:合并会把库内的 ``.html/.js/.svg`` 变成可执行内容。
"""

import os

#: 观看层静态文件的扩展名 → MIME(**允许**可执行类型)。
_VIEWER_TYPES = {
    ".html": "text/html",
    ".htm": "text/html",
    ".js": "text/javascript",
    ".mjs": "text/javascript",
    ".css": "text/css",
    ".json": "application/json",
    ".map": "application/json",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".ico": "image/x-icon",
    ".woff2": "font/woff2",
    ".txt": "text/plain; charset=utf-8",
}

#: 库内可执行/主动内容扩展名:一律降级为纯文本(六个主动内容扩展名 + ``.htm``)。
_LIBRARY_FORBIDDEN = frozenset({".html", ".htm", ".js", ".mjs", ".css", ".svg", ".xml"})

#: 库内其余扩展名 → MIME(全部非可执行类型)。
_LIBRARY_TYPES = {
    ".json": "application/json",
    ".txt": "text/plain; charset=utf-8",
    ".atlas": "text/plain; charset=utf-8",
    ".wav": "audio/wav",
    ".ogg": "audio/ogg",
    ".m4a": "audio/mp4",
    ".mp4": "video/mp4",
    ".m4v": "video/mp4",
}

#: MP4 容器里算作视频的扩展名;其余(含未知名)按音频处理。
_MP4_VIDEO_EXTENSIONS = frozenset({".mp4", ".m4v"})

#: 都不命中时的兜底类型。
FALLBACK_MIME = "application/octet-stream"

#: 降级后的文本类型。
PLAIN_TEXT = "text/plain; charset=utf-8"


def _extension(name: str) -> str:
    """取文件名的扩展名(小写,含点;无扩展名 → 空串)。

    Args:
        name: 文件名或路径(只取 basename 的扩展名)。

    Returns:
        str: 形如 ``".json"`` 的小写扩展名。

    复杂度:
        时间/空间 O(文件名长度)。
    """
    return os.path.splitext(os.path.basename(name))[1].lower()


def _sniff(head: bytes, extension: str = "") -> str | None:
    """按文件头魔数判定类型(扩展名不可信)。

    识别:``RIFF…WAVE`` → WAV、``OggS`` → Ogg、PNG 八字节签名 → PNG、
    ``\\xff\\xd8\\xff`` → JPEG、偏移 4..8 为 ``ftyp`` 的 MP4 容器。

    ``ftyp`` 只说明是 MP4 容器,**分不出音频还是视频**:Aoharu 的场景片段是
    纯视频轨的 MP4,而语音是 AAC/M4A。容器类型因此再由扩展名细分
    (``.mp4`` / ``.m4v`` → ``video/mp4``,其余 → ``audio/mp4``);扩展名不可信
    的前提仍成立,因为它是与魔数一致时的补充判定,不会把非 MP4 内容判成 MP4。

    Args:
        head: 文件开头若干字节(建议 ≥ 12)。
        extension: 已小写、含点的扩展名(``""`` 表示未知)。

    Returns:
        str | None: 命中的 MIME;未命中为 ``None``。

    复杂度:
        时间/空间 O(1)。
    """
    if head[:4] == b"RIFF" and head[8:12] == b"WAVE":
        return "audio/wav"
    if head[:4] == b"OggS":
        return "audio/ogg"
    if head[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if head[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    # MP4 容器:偏移 4..8 是 box 类型 ``ftyp``。放宽到 ≥ 8 字节的头部即可判定,
    # 切片比较对短头部天然安全,不会抛异常。
    if head[4:8] == b"ftyp":
        return "video/mp4" if extension in _MP4_VIDEO_EXTENSIONS else "audio/mp4"
    return None


def viewer_mime(name: str, head: bytes) -> str:
    """观看层静态文件的 MIME(按扩展名;**允许** ``text/html`` 等可执行类型)。

    ``head`` 只保留在签名里以便与 :func:`library_mime` 调用形状一致:
    观看层静态文件是仓库自带资源,按扩展名给类型即可,不做魔数嗅探。

    Args:
        name: 文件名(或路径)。
        head: 文件头字节(本函数不使用)。

    Returns:
        str: MIME;未知扩展名 → ``application/octet-stream``。

    复杂度:
        时间/空间 O(文件名长度)。
    """
    return _VIEWER_TYPES.get(_extension(name), FALLBACK_MIME)


def library_mime(name: str, head: bytes) -> str:
    """库内文件的 MIME(**安全子集**:绝不给可执行类型)。

    判定顺序:

    1. **魔数优先**(扩展名不可信):WAV / Ogg / PNG / JPEG;``ftyp`` 容器按扩展名
       细分 ``video/mp4`` / ``audio/mp4``;
    2. 危险扩展名(``.html/.htm/.js/.mjs/.css/.svg/.xml``)→ ``text/plain``;
    3. 其余已知扩展名(JSON / 文本 / 音频 / 视频);
    4. 都不命中 → ``application/octet-stream``。

    Args:
        name: 文件名(或路径)。
        head: 文件开头若干字节(魔数嗅探用)。

    Returns:
        str: MIME;库内**永远不会**得到 ``text/html`` / ``text/javascript`` 等可执行类型。

    复杂度:
        时间/空间 O(文件名长度 + len(head))(只比较前 12 字节)。
    """
    extension = _extension(name)
    sniffed = _sniff(head, extension)
    if sniffed is not None:
        return sniffed
    # 先判危险扩展名:即使将来往 _LIBRARY_TYPES 里加项,降级规则也不会被绕过。
    if extension in _LIBRARY_FORBIDDEN:
        return PLAIN_TEXT
    return _LIBRARY_TYPES.get(extension, FALLBACK_MIME)
