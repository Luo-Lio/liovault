"""合成 ``/home.json``:主页要展示的**用户自填**内容(公告、自备广告、各游戏资讯)。

内容文件是库根目录下的 ``home.json``,由用户手工编辑;观看层只读这一份**每次请求
重建**的合成文档。四种状态必须可区分,不得互相掩盖:

- 文件不存在 → ``authored: false`` 与三个空集合(**还没写内容**是正常状态,不是错误);
- 文件读不了或不是合法 JSON → ``authored: true`` + ``error``,集合为空(**不得**当成没写);
- 顶层 ``schema`` 不认识 → 同上,显式报错;
- 字段非法(超长、控制字符、非 http 链接、重复 id)→ 同上,显式报错。

合成文档**不回显**源文件路径以外的任何本机信息;读取只发生在库根目录内的固定文件名,
不接受外部传入的路径。
"""

import json
from pathlib import Path

from host.docfields import http_link, http_url, plain_text

#: 内容文件名(库根目录下)。
HOME_NAME = "home.json"

#: 文档格式版本;声明了就必须认识(不猜)。
SCHEMA = 1

#: 顶层字段白名单:出现未声明字段一律判为错误(不静默忽略)。
_HOME_FIELDS = frozenset({"schema", "announcements", "ads", "games"})

#: 公告字段白名单。
_ANNOUNCEMENT_FIELDS = frozenset({"id", "title", "body", "date"})

#: 广告字段白名单。
_AD_FIELDS = frozenset({"id", "title", "body", "href"})

#: 单游戏资讯字段白名单。
_GAME_FIELDS = frozenset({"note", "links"})

#: 各列表的长度上限,挡住误贴整份文档。
_MAX_ANNOUNCEMENTS = 100
_MAX_ADS = 50
_MAX_GAMES = 200
_MAX_LINKS = 20


def _empty(*, authored: bool, error: str | None = None) -> dict:
    """构造一份空内容文档。

    Args:
        authored: 内容文件是否存在(存在但不可用时仍为 ``True``)。
        error: 人类可读的失败原因;``None`` 表示没有失败。

    Returns:
        dict: ``{"schema","authored","announcements","ads","games"[,"error"]}``。

    复杂度:
        时间/空间 O(1)。
    """
    doc = {"schema": SCHEMA, "authored": authored, "announcements": [], "ads": [], "games": {}}
    if error is not None:
        doc["error"] = error
    return doc


def _identifiers(items: list, label: str) -> None:
    """校验一组条目对象的 ``id`` 唯一且合法。

    Args:
        items: 条目对象列表(每项是要放进 DOM 的字典)。
        label: 出错信息里的字段路径。

    Returns:
        None.

    Raises:
        ValueError: ``id`` 缺失、非法或重复。

    复杂度:
        时间 O(条目数),空间 O(条目数)。
    """
    seen: set[str] = set()
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            raise ValueError(f"{label}[{index}] 必须是对象")
        item_id = plain_text(item.get("id"), f"{label}[{index}].id", 120)
        if item_id in seen:
            raise ValueError(f"{label} 的 id 重复: {item_id}")
        seen.add(item_id)
        item["id"] = item_id


def _announcements(value: object, label: str) -> list[dict]:
    """校验公告列表。

    Args:
        value: 待校验值。
        label: 出错信息里的字段路径。

    Returns:
        list[dict]: ``{"id","title","body"[,"date"]}`` 列表。

    Raises:
        ValueError: 不是数组、超长或字段非法。

    复杂度:
        时间 O(公告数 × 字段长度),空间同阶。
    """
    if not isinstance(value, list):
        raise ValueError(f"{label} 必须是数组")
    if len(value) > _MAX_ANNOUNCEMENTS:
        raise ValueError(f"{label} 最多 {_MAX_ANNOUNCEMENTS} 条(当前 {len(value)})")
    parsed: list[dict] = []
    for index, item in enumerate(value):
        item_label = f"{label}[{index}]"
        if not isinstance(item, dict):
            raise ValueError(f"{item_label} 必须是对象")
        unknown = sorted(set(item) - _ANNOUNCEMENT_FIELDS)
        if unknown:
            raise ValueError(f"{item_label} 含未声明字段: {unknown}")
        entry = {
            "id": item.get("id"),
            "title": plain_text(item.get("title"), f"{item_label}.title", 200),
            "body": plain_text(item.get("body"), f"{item_label}.body"),
        }
        if "date" in item:
            entry["date"] = plain_text(item["date"], f"{item_label}.date", 40)
        parsed.append(entry)
    _identifiers(parsed, label)
    return parsed


def _ads(value: object, label: str) -> list[dict]:
    """校验自备广告列表。

    Args:
        value: 待校验值。
        label: 出错信息里的字段路径。

    Returns:
        list[dict]: ``{"id","title","body"[,"href"]}`` 列表。

    Raises:
        ValueError: 不是数组、超长或字段非法。

    复杂度:
        时间 O(广告数 × 字段长度),空间同阶。
    """
    if not isinstance(value, list):
        raise ValueError(f"{label} 必须是数组")
    if len(value) > _MAX_ADS:
        raise ValueError(f"{label} 最多 {_MAX_ADS} 条(当前 {len(value)})")
    parsed: list[dict] = []
    for index, item in enumerate(value):
        item_label = f"{label}[{index}]"
        if not isinstance(item, dict):
            raise ValueError(f"{item_label} 必须是对象")
        unknown = sorted(set(item) - _AD_FIELDS)
        if unknown:
            raise ValueError(f"{item_label} 含未声明字段: {unknown}")
        entry = {
            "id": item.get("id"),
            "title": plain_text(item.get("title"), f"{item_label}.title", 200),
            "body": plain_text(item.get("body"), f"{item_label}.body"),
        }
        if "href" in item:
            entry["href"] = http_url(item["href"], f"{item_label}.href")
        parsed.append(entry)
    _identifiers(parsed, label)
    return parsed


def _games(value: object, label: str) -> dict:
    """校验各游戏资讯(按游戏 id 索引的附注与链接)。

    Args:
        value: 待校验值。
        label: 出错信息里的字段路径。

    Returns:
        dict: ``{游戏 id: {"note"?, "links"?}}``;未声明的游戏不出现在结果里。

    Raises:
        ValueError: 不是对象、游戏数超限或字段非法。

    复杂度:
        时间 O(游戏数 × 链接数),空间同阶。
    """
    if not isinstance(value, dict):
        raise ValueError(f"{label} 必须是对象")
    if len(value) > _MAX_GAMES:
        raise ValueError(f"{label} 最多 {_MAX_GAMES} 个游戏(当前 {len(value)})")
    parsed: dict = {}
    for game_id, item in value.items():
        item_label = f"{label}.{game_id}"
        if not isinstance(item, dict):
            raise ValueError(f"{item_label} 必须是对象")
        unknown = sorted(set(item) - _GAME_FIELDS)
        if unknown:
            raise ValueError(f"{item_label} 含未声明字段: {unknown}")
        entry: dict = {}
        if "note" in item:
            entry["note"] = plain_text(item["note"], f"{item_label}.note")
        if "links" in item:
            links = item["links"]
            if not isinstance(links, list):
                raise ValueError(f"{item_label}.links 必须是数组")
            if len(links) > _MAX_LINKS:
                raise ValueError(f"{item_label}.links 最多 {_MAX_LINKS} 条(当前 {len(links)})")
            entry["links"] = [http_link(link, f"{item_label}.links[{i}]") for i, link in enumerate(links)]
        parsed[game_id] = entry
    return parsed


def validate_home(doc: object, label: str) -> dict:
    """校验一份主页内容文档,返回观看层可直接消费的副本。

    Args:
        doc: 解析后的 JSON 对象(可带 ``schema``;不认得的版本一律拒绝)。
        label: 出错信息里的字段路径(通常是源文件路径)。

    Returns:
        dict: 仅含声明过字段的副本。

    Raises:
        ValueError: 不是对象、``schema`` 不认识、含未声明字段或任一子字段非法。

    复杂度:
        时间 O(文档大小),空间同阶。
    """
    if not isinstance(doc, dict):
        raise ValueError(f"{label} 不是 JSON 对象")
    if "schema" in doc and doc["schema"] != SCHEMA:
        raise ValueError(f"{label} 的 schema={doc['schema']!r} 与当前工具不兼容(需要 {SCHEMA})")
    unknown = sorted(set(doc) - _HOME_FIELDS)
    if unknown:
        raise ValueError(f"{label} 含未声明字段: {unknown}")
    parsed: dict = {}
    if "announcements" in doc:
        parsed["announcements"] = _announcements(doc["announcements"], f"{label} 的 announcements")
    if "ads" in doc:
        parsed["ads"] = _ads(doc["ads"], f"{label} 的 ads")
    if "games" in doc:
        parsed["games"] = _games(doc["games"], f"{label} 的 games")
    return parsed


def build_home(library_root: str | Path) -> dict:
    """构造 ``/home.json`` 文档(**每次请求重建**,不缓存)。

    Args:
        library_root: 库根目录;内容文件固定为其中的 ``home.json``。

    Returns:
        dict: ``{"schema":1,"authored":bool,"announcements":[],"ads":[],"games":{}[,"error"]}``;
        文件缺失时 ``authored=False``(正常的"还没写内容"),其余失败带 ``error``。

    复杂度:
        时间 O(文件大小),空间同阶。
    """
    path = Path(library_root) / HOME_NAME
    if not path.is_file():
        return _empty(authored=False)
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return _empty(authored=True, error=f"{path} 无法解析: {type(exc).__name__}: {exc}")
    try:
        parsed = validate_home(doc, str(path))
    except ValueError as exc:
        return _empty(authored=True, error=str(exc))
    return {"schema": SCHEMA, "authored": True, **parsed}
