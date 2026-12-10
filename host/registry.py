"""合成 ``/registry.json``:可用游戏 + 已安装指针 + 显式的库错误。

观看层不直接读 ``manifest.json``(它拿不到库根路径),而是读这份**每次请求重建**的
合成文档,四种状态都必须可区分(fail-closed,不得互相掩盖):

- 库不存在 ``manifest.json`` → ``installed: {}``(**空库是正常状态**,不是错误);
- ``manifest.json`` 的 ``schema`` 不兼容 → ``libraryError``(**不得**当成空库);
- ``games/<id>/game.json`` 缺失或不可用 → 该游戏带 ``gameError`` 出现
  (**不静默、不丢游戏**,``name`` 退化为 id);
- ``game.json`` 里的 ``page``(游戏页展示声明)非法 → 该游戏带 ``pageError`` 出现、
  ``page`` 省略(**游戏照常可玩**,只是游戏页退回通用外观);
- ``game.json`` 里的 ``catalog``(首页卡片展示声明)非法 → 该游戏带 ``catalogError``
  出现,卡片声明退回基于游戏 id 与名称生成的缺省值。

``page`` 描述"这款游戏的独立页面长什么样":标题、一句话简介、主题色、hero 图,
以及按顺序排列的素材段(每段可再分桶)。它是**随工具分发的数据**,因此未安装的
游戏也有主题;素材本身仍只来自库。
"""

import json
import re
from pathlib import Path
from typing import TYPE_CHECKING

from core.library import manifest as library_manifest
from core.library.schema import SCHEMA, IncompatibleLibrary
from host.docfields import hex_color, http_link, plain_text

if TYPE_CHECKING:
    from core.plugins import PluginManager

#: 游戏注册元数据文件名(``games/<id>/game.json``)。
GAME_META_NAME = "game.json"

#: ``page`` 的字段白名单:出现未声明字段一律判为配置错误(不静默忽略)。
_PAGE_FIELDS = frozenset({"title", "tagline", "hero", "theme", "sections", "links"})

#: ``catalog`` 的字段白名单。
_CATALOG_FIELDS = frozenset({"title", "tagline", "icon", "cover", "stats", "import", "tag", "href"})

#: catalog 封面 CSS 类与同源页面路径格式。
_CATALOG_COVER = re.compile(r"[a-z][a-z0-9-]*")
_CATALOG_HREF = re.compile(r"/[a-z0-9][a-z0-9/_-]*")

#: 段落的展示方式白名单。``present`` 决定观看层用哪种版式渲染这一段。
_PAGE_PRESENT = frozenset({"chapters", "gallery", "audio", "list"})

#: 段的字段白名单。
_SECTION_FIELDS = frozenset({"id", "label", "summary", "present", "match", "buckets"})

#: 命中规则的字段白名单。
_MATCH_FIELDS = frozenset({"keyPrefix", "kinds"})

#: 桶的字段白名单。
_BUCKET_FIELDS = frozenset({"id", "label", "match"})

#: 主题字段白名单。
_THEME_FIELDS = frozenset({"accent", "accentInk", "glow", "mood"})

#: 主题基调白名单。
_THEME_MOODS = frozenset({"dark", "light"})


def _game_ids(games_root: Path, plugins: "PluginManager | None" = None) -> list[str]:
    """列出 games 目录与插件清单里的游戏 id(升序)。

    以**目录**为准(而不是以 ``game.json`` 为准):``game.json`` 缺失时该游戏仍要
    出现在注册文档里并带 ``gameError``。点开头与 ``_`` 开头的目录
    (``__pycache__`` 等)不算游戏。插件管理器补充目录外的已安装插件 id;
    同 id 只出现一次。

    Args:
        games_root: 游戏注册根目录(``games/``)。
        plugins: 可选的插件管理器。

    Returns:
        list[str]: 游戏 id 列表(升序);目录不存在且没有插件时为空列表。

    复杂度:
        时间 O(目录条目数 × log + 插件数),空间 O(游戏数)。
    """
    ids: set[str] = set()
    if games_root.is_dir():
        ids.update(
            child.name
            for child in games_root.iterdir()
            if child.is_dir() and not child.name.startswith((".", "_"))
        )
    if plugins is not None:
        ids.update(plugins.ids())
    return sorted(ids)


def _page_match(value: object, label: str) -> dict:
    """校验段或桶的命中规则。

    Args:
        value: 待校验值,形如 ``{"keyPrefix": "…"}`` 或 ``{"kinds": ["…"]}``。
        label: 出错信息里的字段路径。

    Returns:
        dict: 仅含 ``keyPrefix``/``kinds`` 的副本;两者都未声明的 ``{}`` 是**全匹配**
        (允许,但只应作为最后一段兜底)。

    Raises:
        ValueError: 不是对象、含未声明字段、``keyPrefix`` 非法或 ``kinds`` 非法。

    复杂度:
        时间/空间 O(规则大小)。
    """
    if not isinstance(value, dict):
        raise ValueError(f"{label} 必须是对象")
    unknown = sorted(set(value) - _MATCH_FIELDS)
    if unknown:
        raise ValueError(f"{label} 含未声明字段: {unknown}")
    parsed: dict = {}
    if "keyPrefix" in value:
        prefix = value["keyPrefix"]
        if not isinstance(prefix, str) or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in prefix):
            raise ValueError(f"{label}.keyPrefix 必须是字符串且不含控制字符")
        parsed["keyPrefix"] = prefix
    if "kinds" in value:
        kinds = value["kinds"]
        if not isinstance(kinds, list) or not kinds:
            raise ValueError(f"{label}.kinds 必须是非空数组")
        parsed["kinds"] = [plain_text(kind, f"{label}.kinds[]") for kind in kinds]
    return parsed


def _page_buckets(value: object, label: str) -> list[dict]:
    """校验一段里的分桶声明。

    Args:
        value: 待校验值,桶数组。
        label: 出错信息里的字段路径。

    Returns:
        list[dict]: 校验后的桶(``id``/``label``/``match``);id 在段内唯一。

    Raises:
        ValueError: 不是数组、桶字段非法或 ``id`` 重复。

    复杂度:
        时间 O(桶数),空间 O(桶数)。
    """
    if not isinstance(value, list):
        raise ValueError(f"{label} 必须是数组")
    seen: set[str] = set()
    buckets: list[dict] = []
    for index, bucket in enumerate(value):
        item_label = f"{label}[{index}]"
        if not isinstance(bucket, dict):
            raise ValueError(f"{item_label} 必须是对象")
        unknown = sorted(set(bucket) - _BUCKET_FIELDS)
        if unknown:
            raise ValueError(f"{item_label} 含未声明字段: {unknown}")
        bucket_id = plain_text(bucket.get("id"), f"{item_label}.id")
        if bucket_id in seen:
            raise ValueError(f"{label} 的 id 重复: {bucket_id}")
        seen.add(bucket_id)
        # 桶少了 match 就没有命中语义,必须在书写时给出,而不是运行时猜成全匹配。
        if "match" not in bucket:
            raise ValueError(f"{item_label} 缺少 match")
        buckets.append({
            "id": bucket_id,
            "label": plain_text(bucket.get("label"), f"{item_label}.label"),
            "match": _page_match(bucket["match"], f"{item_label}.match"),
        })
    return buckets


def _page_sections(value: object, label: str) -> list[dict]:
    """校验游戏页的段落声明。

    Args:
        value: 待校验值,段数组;顺序即观看层的展示顺序。
        label: 出错信息里的字段路径。

    Returns:
        list[dict]: 校验后的段;``id`` 全段唯一,``present`` 取自白名单。

    Raises:
        ValueError: 不是数组、段字段非法、``present`` 未知或 ``id`` 重复。

    复杂度:
        时间 O(段数 × 规则大小),空间 O(段数与规则总量)。
    """
    if not isinstance(value, list):
        raise ValueError(f"{label} 必须是数组")
    seen: set[str] = set()
    sections: list[dict] = []
    for index, section in enumerate(value):
        item_label = f"{label}[{index}]"
        if not isinstance(section, dict):
            raise ValueError(f"{item_label} 必须是对象")
        unknown = sorted(set(section) - _SECTION_FIELDS)
        if unknown:
            raise ValueError(f"{item_label} 含未声明字段: {unknown}")
        section_id = plain_text(section.get("id"), f"{item_label}.id")
        if section_id in seen:
            raise ValueError(f"{label} 的 id 重复: {section_id}")
        seen.add(section_id)
        present = section.get("present")
        if present not in _PAGE_PRESENT:
            raise ValueError(f"{item_label}.present 未知: {present!r}(允许 {sorted(_PAGE_PRESENT)})")
        parsed = {
            "id": section_id,
            "label": plain_text(section.get("label"), f"{item_label}.label"),
            "present": present,
        }
        if "summary" in section:
            parsed["summary"] = plain_text(section["summary"], f"{item_label}.summary")
        # 缺 match 等价于全匹配,这样"最后一段兜底"既可以写 {} 也可以省略。
        parsed["match"] = _page_match(section.get("match", {}), f"{item_label}.match")
        if "buckets" in section:
            parsed["buckets"] = _page_buckets(section["buckets"], f"{item_label}.buckets")
        sections.append(parsed)
    return sections


def _page_theme(value: object, label: str) -> dict:
    """校验游戏页主题色。

    Args:
        value: 待校验值。
        label: 出错信息里的字段路径。

    Returns:
        dict: 仅含声明过的字段;``accent``/``accentInk``/``glow`` 为 ``#RRGGBB``,
        ``mood`` 为 ``dark``/``light``。

    Raises:
        ValueError: 不是对象、含未声明字段、颜色或基调非法。

    复杂度:
        时间/空间 O(主题字段数)。
    """
    if not isinstance(value, dict):
        raise ValueError(f"{label} 必须是对象")
    unknown = sorted(set(value) - _THEME_FIELDS)
    if unknown:
        raise ValueError(f"{label} 含未声明字段: {unknown}")
    parsed: dict = {}
    for key in ("accent", "accentInk", "glow"):
        if key not in value:
            continue
        parsed[key] = hex_color(value[key], f"{label}.{key}")
    if "mood" in value:
        mood = value["mood"]
        if mood not in _THEME_MOODS:
            raise ValueError(f"{label}.mood 未知: {mood!r}(允许 {sorted(_THEME_MOODS)})")
        parsed["mood"] = mood
    return parsed


def _page_links(value: object, label: str) -> list[dict]:
    """校验游戏页的外部链接。

    Args:
        value: 待校验值,链接数组。
        label: 出错信息里的字段路径。

    Returns:
        list[dict]: ``{"label","href"}`` 列表(``http_link`` 的校验结果)。

    Raises:
        ValueError: 不是数组或任一链接非法。

    复杂度:
        时间 O(链接数),空间 O(链接数)。
    """
    if not isinstance(value, list):
        raise ValueError(f"{label} 必须是数组")
    links: list[dict] = []
    for index, link in enumerate(value):
        links.append(http_link(link, f"{label}[{index}]"))
    return links


def validate_page(page: object, label: str) -> dict:
    """校验 ``game.json`` 的 ``page`` 段,返回观看层可直接消费的副本。

    Args:
        page: ``page`` 原始值。``null``(或 ``None``)合法,表示该游戏不声明游戏页。
        label: 出错信息里的字段路径(通常是 ``page``)。

    Returns:
        dict: 仅含声明过的字段;``theme``/``sections``/``links`` 均已递归校验。
        未声明的字段一律不出现在结果里(观看层据此走中性外观)。

    Raises:
        ValueError: ``page`` 不是对象或 ``null``、含未声明字段、任一子字段非法。

    复杂度:
        时间 O(段数 × 规则大小 + 链接数),空间同阶。
    """
    if page is None:
        return {}
    if not isinstance(page, dict):
        raise ValueError(f"{label} 必须是对象或 null")
    unknown = sorted(set(page) - _PAGE_FIELDS)
    if unknown:
        raise ValueError(f"{label} 含未声明字段: {unknown}")
    parsed: dict = {}
    for key in ("title", "tagline", "hero"):
        if key in page:
            parsed[key] = plain_text(page[key], f"{label}.{key}")
    if "theme" in page:
        parsed["theme"] = _page_theme(page["theme"], f"{label}.theme")
    if "sections" in page:
        parsed["sections"] = _page_sections(page["sections"], f"{label}.sections")
    if "links" in page:
        parsed["links"] = _page_links(page["links"], f"{label}.links")
    return parsed


def validate_catalog(catalog: object, game_id: str, name: str) -> dict:
    """校验 ``game.json`` 的 ``catalog`` 段并合并首页卡片缺省值。

    Args:
        catalog: ``catalog`` 原始值;``None`` 表示使用全部缺省值。
        game_id: 游戏目录名,用于生成默认图标路径与页面路径。
        name: 游戏的有效显示名,用于 ``title`` 缺省值。

    Returns:
        dict: 包含必需展示字段的独立副本;未声明 ``tag`` 时不包含该字段。

    Raises:
        ValueError: 段不是对象、含未声明字段或字段值不符合契约。

    复杂度:
        时间/空间 O(字段数 + stats 长度)。
    """
    if catalog is None:
        catalog = {}
    if not isinstance(catalog, dict):
        raise ValueError("catalog 必须是对象或 null")
    unknown = sorted(set(catalog) - _CATALOG_FIELDS, key=str)
    if unknown:
        paths = [f"catalog.{field}" for field in unknown]
        raise ValueError(f"catalog 含未声明字段: {paths}")

    parsed = {
        "title": name,
        "tagline": "",
        "icon": f"app/assets/games/{game_id}/icon.png",
        "cover": "cover-default",
        "stats": ["剧情", "角色"],
        "import": False,
        "href": f"/{game_id}",
    }
    if "title" in catalog:
        parsed["title"] = plain_text(catalog["title"], "catalog.title")
    if "tagline" in catalog:
        tagline = catalog["tagline"]
        if not isinstance(tagline, str):
            raise ValueError("catalog.tagline 必须是字符串")
        if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in tagline):
            raise ValueError("catalog.tagline 不能包含控制字符")
        parsed["tagline"] = tagline
    if "icon" in catalog:
        icon = plain_text(catalog["icon"], "catalog.icon")
        if not icon.startswith("app/assets/") or ".." in icon:
            raise ValueError("catalog.icon 必须以 app/assets/ 开头且不含 ..")
        parsed["icon"] = icon
    if "cover" in catalog:
        cover = catalog["cover"]
        if not isinstance(cover, str) or not _CATALOG_COVER.fullmatch(cover):
            raise ValueError("catalog.cover 必须匹配 ^[a-z][a-z0-9-]*$")
        parsed["cover"] = cover
    if "stats" in catalog:
        stats = catalog["stats"]
        if not isinstance(stats, list) or len(stats) != 2:
            raise ValueError("catalog.stats 必须恰好包含 2 个字符串")
        parsed["stats"] = [plain_text(item, f"catalog.stats[{index}]") for index, item in enumerate(stats)]
    if "import" in catalog:
        import_enabled = catalog["import"]
        if not isinstance(import_enabled, bool):
            raise ValueError("catalog.import 必须是布尔值")
        parsed["import"] = import_enabled
    if "tag" in catalog:
        parsed["tag"] = plain_text(catalog["tag"], "catalog.tag")
    if "href" in catalog:
        href = catalog["href"]
        if not isinstance(href, str) or not _CATALOG_HREF.fullmatch(href):
            raise ValueError("catalog.href 必须匹配 ^/[a-z0-9][a-z0-9/_-]*$")
        parsed["href"] = href
    return parsed


def _read_game_meta(
    game_dir: Path,
    meta_path: Path | None = None,
) -> tuple[str | None, dict | None, dict, str | None, str | None, str | None]:
    """读取 ``game.json`` 的名称、游戏页与首页卡片声明。

    Args:
        game_dir: 游戏目录 ``games/<id>``;仅用于 id 与缺省 catalog。
        meta_path: 实际清单路径;``None`` 时用 ``game_dir/game.json``。

    Returns:
        tuple: ``(name, page, catalog, name_error, page_error, catalog_error)``。
        各字段错误独立报告;非法 catalog 回退到基于目录名和有效显示名的缺省值。

    复杂度:
        时间 O(文件大小),空间同阶。
    """
    game_id = game_dir.name
    fallback_catalog = validate_catalog(None, game_id, game_id)
    meta = meta_path if meta_path is not None else game_dir / GAME_META_NAME
    if not meta.is_file():
        return None, None, fallback_catalog, f"缺少 {GAME_META_NAME}: {meta}", None, None
    try:
        doc = json.loads(meta.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return None, None, fallback_catalog, f"{meta} 无法解析: {type(exc).__name__}: {exc}", None, None
    if not isinstance(doc, dict):
        return None, None, fallback_catalog, f"{meta} 不是 JSON 对象", None, None
    # fail-closed:声明了 schema 就必须认识,不认识即不可用(不猜)。
    if "schema" in doc and doc["schema"] != SCHEMA:
        return (
            None, None, fallback_catalog,
            f"{meta} 的 schema={doc['schema']!r} 与当前工具不兼容(需要 {SCHEMA})", None, None,
        )
    name = doc.get("name")
    name_error: str | None = None
    # 观看层的注册文档解析要求 name 为非空且不含控制字符的字符串。
    if not isinstance(name, str) or not name.strip() or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in name):
        name_error = f"{meta} 缺少有效 name"
        name = None
    page_error: str | None
    try:
        page = validate_page(doc.get("page"), f"{meta} 的 page")
    except ValueError as exc:
        page = None
        page_error = str(exc)
    else:
        page_error = None
    catalog_error: str | None
    try:
        catalog = validate_catalog(doc.get("catalog"), game_id, name or game_id)
    except ValueError as exc:
        catalog = fallback_catalog if name is None else validate_catalog(None, game_id, name)
        catalog_error = str(exc)
    else:
        catalog_error = None
    return name, page, catalog, name_error, page_error, catalog_error


def build_registry(
    games_root: str | Path,
    library_root: str | Path,
    *,
    plugins: "PluginManager | None" = None,
) -> dict:
    """构造 ``/registry.json`` 文档(**每次请求重建**,不缓存)。

    Args:
        games_root: 游戏注册根目录(``games/``)。
        library_root: 库根目录(只读)。
        plugins: 可选的插件管理器;生效插件覆盖同 id 的 ``game.json``。

    Returns:
        dict: ``{"schema":1,"games":[{id,name,catalog,page?,pageError?,catalogError?,gameError?}],"installed":{...}}``;
        ``manifest.json`` 存在但不可用时额外带 ``libraryError``(此时 ``installed`` 为空)。

    复杂度:
        时间 O(游戏数 × game.json 大小 + 清单大小),空间同阶。
    """
    games_root = Path(games_root)
    games: list[dict] = []
    for game_id in _game_ids(games_root, plugins):
        entry: dict[str, object] = {"id": game_id, "name": game_id}
        meta_path = plugins.game_meta_path(game_id) if plugins is not None else None
        name, page, catalog, name_error, page_error, catalog_error = _read_game_meta(
            games_root / game_id,
            meta_path,
        )
        if name_error is None:
            entry["name"] = name
        else:
            entry["gameError"] = name_error
        entry["catalog"] = catalog
        # 名字、游戏页与首页卡片各自独立报告;任一展示声明写坏都不移除游戏。
        if page:
            entry["page"] = page
        if page_error is not None:
            entry["pageError"] = page_error
        if catalog_error is not None:
            entry["catalogError"] = catalog_error
        games.append(entry)

    doc = {"schema": SCHEMA, "games": games, "installed": {}}
    try:
        current = library_manifest.read_manifest(library_root)
    except IncompatibleLibrary as exc:
        doc["libraryError"] = str(exc)
        return doc
    except (OSError, ValueError) as exc:
        # 清单损坏/不可读同样**不伪装成空库**:显式报告,让观看层提示重建。
        doc["libraryError"] = f"{type(exc).__name__}: {exc}"
        return doc
    if current is not None:
        doc["installed"] = {entry.id: entry.to_dict() for entry in current.games}
    return doc
