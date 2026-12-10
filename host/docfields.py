"""用户可填 JSON 文档的**共用字段校验**:文本、链接与颜色。

``/registry.json`` 的 ``page`` 与 ``/home.json`` 都由人手工编辑,又都会被观看层
直接放进 DOM。这里把"什么样的字符串可以进 DOM"集中成一处,避免两个文档各自
松紧不一:

- 非空、不含 C0/``DEL`` 控制字符,并有长度上限(挡住误贴整篇文章);
- 链接只接受 ``http(s)``(挡住 ``javascript:`` / ``data:``);
- 颜色只接受 ``#RRGGBB``。

所有失败一律抛 :class:`ValueError`,由调用方决定是"整份文档不可用"还是"该字段
退化为缺省";本模块自己**不吞错、不猜值**。
"""

import re

#: 单个文本字段的默认长度上限(字符数)。主页/游戏页是给人看的短文本,不是正文。
DEFAULT_TEXT_LIMIT = 2000

#: 着色值必须形如 ``#RRGGBB``。
_HEX_COLOR = re.compile(r"\A#[0-9A-Fa-f]{6}\Z")


def plain_text(value: object, label: str, limit: int = DEFAULT_TEXT_LIMIT) -> str:
    """校验一段会被直接放进 DOM 的文本。

    Args:
        value: 待校验值。
        label: 出错信息里的字段路径(如 ``page.sections[0].label``)。
        limit: 允许的最大字符数;超出即拒绝,不截断。

    Returns:
        str: 原字符串(非空、无控制字符、未超长)。

    Raises:
        ValueError: 不是字符串、去空白后为空、含控制字符或超长。

    复杂度:
        时间 O(字符串长度),空间 O(1)。
    """
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} 必须是非空字符串")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value):
        raise ValueError(f"{label} 不能包含控制字符")
    if len(value) > limit:
        raise ValueError(f"{label} 过长(最多 {limit} 字符,当前 {len(value)})")
    return value


def http_url(value: object, label: str) -> str:
    """校验一个裸 ``http(s)`` 地址。

    Args:
        value: 待校验值。
        label: 出错信息里的字段路径。

    Returns:
        str: 原地址。

    Raises:
        ValueError: 不是字符串或协议不在白名单。

    复杂度:
        时间 O(地址长度),空间 O(1)。
    """
    url = plain_text(value, label)
    # javascript:/data: 之类一律拒绝:这些字符串会被直接放进 <a href>。
    if not url.startswith(("https://", "http://")):
        raise ValueError(f"{label} 必须是 http(s) 链接")
    return url


def http_link(value: object, label: str) -> dict:
    """校验一条外部链接。

    Args:
        value: 待校验值,形如 ``{"label": "…", "href": "https://…"}``。
        label: 出错信息里的字段路径。

    Returns:
        dict: ``{"label","href"}``;``href`` 只接受 ``http://`` 或 ``https://``。

    Raises:
        ValueError: 不是对象、含未声明字段、缺 ``label``/``href`` 或协议不在白名单。

    复杂度:
        时间/空间 O(字段数 + 链接长度)。
    """
    if not isinstance(value, dict):
        raise ValueError(f"{label} 必须是对象")
    unknown = sorted(set(value) - {"label", "href"})
    if unknown:
        raise ValueError(f"{label} 含未声明字段: {unknown}")
    return {
        "label": plain_text(value.get("label"), f"{label}.label", 120),
        "href": http_url(value.get("href"), f"{label}.href"),
    }


def hex_color(value: object, label: str) -> str:
    """校验一个 ``#RRGGBB`` 颜色。

    Args:
        value: 待校验值。
        label: 出错信息里的字段路径。

    Returns:
        str: 原颜色字符串。

    Raises:
        ValueError: 不是字符串或不匹配 ``#RRGGBB``。

    复杂度:
        时间/空间 O(1)。
    """
    if not isinstance(value, str) or not _HEX_COLOR.match(value):
        raise ValueError(f"{label} 必须是 #RRGGBB 形式的颜色")
    return value
