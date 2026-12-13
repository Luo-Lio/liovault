"""从 Unity 预制体导出剧情演出粒子。

剧情的 ``prefabloadui`` / ``prefabshowui`` / ``prefabshowall`` 命令按路径引用
演出特效（如 ``AttributeAttack/Blue/NovelEF_MagicCircleBlue``）。这些预制体
不在场景依赖闭包里，播放层也没有 Unity 的渲染管线，所以导出阶段把每个
``ParticleSystem`` 的模块参数、贴图与在预制体里的位移/缩放读出来，写成一份
文档，由播放层用 Canvas 2D 重放。

像素深渊与闪耀星骑士共用这一份实现：前者按路径引用 ``Effects/Novel`` 下的
预制体，后者按 ``AE_####`` 名称引用 ``Adventure/Effects`` 下的预制体，读取
方式相同。游戏模块只负责把包字节与依赖交给 :func:`export_effect`。

与点击特效的区别：点击特效只有 8 层、参数固定；演出特效是完整预制体，层数
多、带层级位移、有循环发射与一次性爆发，因此文档保留原始模块结构，采样逻辑
留给播放层。

导出产物：

- ``<摘要>.json``：``layers`` 数组，每层带贴图落盘名与全部粒子模块；
- 若干 PNG：每层一张贴图，按内容摘要命名。

预制体里完全没有 ``ParticleSystem`` 时（例如抓屏用的 ``DotNovelBgGrab``，
只有 MeshFilter/MeshRenderer），导出一份 ``playable: false`` 的空文档。它没有
可重放的粒子，但结构本身是完整的，不能因此把整个代际标成不完整。

同理，粒子组件全部把 ``EmissionModule.enabled`` 关掉时也按空文档导出：这类
特效靠运行时脚本改发射参数，默认状态本来就不出粒子。只有「有粒子在发射、
却一层都导不出来」才说明缺材质或贴图，仍按失败处理。

复杂度：解析 O(包内对象数)，遍历 O(节点数)，贴图 O(各贴图像素)。
"""

from __future__ import annotations

import hashlib
import io
import json
import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

#: 文档格式与版本；播放层据此拒绝不认识的文档。
EFFECT_FORMAT = "dotabyss-effect"
EFFECT_VERSION = 1
#: 单份特效的层数与贴图边长上限：损坏资源不得把导出拖进超大分配。
MAX_LAYERS = 128
MAX_TEXTURE_SIDE = 4096
#: 粒子单位到设计稿像素的换算；与点击特效一致（1920×1080 设计稿）。
PIXELS_PER_UNIT = 108.0
#: 保留的粒子模块；顺序即播放层的采样顺序，不在这里的模块不导出。
LAYER_MODULES = (
    ("initial", "InitialModule"),
    ("emission", "EmissionModule"),
    ("shape", "ShapeModule"),
    ("velocity", "VelocityModule"),
    ("size", "SizeModule"),
    ("color", "ColorModule"),
    ("rotation", "RotationModule"),
)


#: 判定混合模式所需的材质浮点参数；其余参数对 Canvas 重放没有意义。
#: 内置管线写 ``_SrcBlend``/``_DstBlend``，URP 系着色器写
#: ``_BlendSrc``/``_BlendDst``，两套都读。
BLEND_FIELDS = ("_SrcBlend", "_DstBlend", "_BlendSrc", "_BlendDst", "_Blend", "_ZWrite")


def _number(value: Any) -> float:
    """把 Unity 的标量转成保留三位小数的浮点数。

    Args:
        value: 原始字段值(可能是 int、float、字符串或 ``None``)。

    Returns:
        float: 可转换时返回四舍五入到三位的值;转换失败返回 ``0.0``。

    复杂度:
        时间/空间 O(1)。
    """
    try:
        return round(float(value), 3)
    except (TypeError, ValueError):
        return 0.0


def _png_bytes(image: Any) -> bytes:
    """把位图编码成 PNG。

    Args:
        image: Pillow 图像对象(UnityPy 解出的贴图)。

    Returns:
        bytes: PNG 字节。

    复杂度:
        时间 O(像素数),空间 O(编码结果)。
    """
    buffer = io.BytesIO()
    image.save(buffer, format="PNG", optimize=False)
    return buffer.getvalue()


def _texture_map(value: Any) -> dict[str, Any]:
    """把材质里的 ``m_TexEnvs`` 归一成 ``贴图名 -> 环境参数``。

    UnityPy 对同一字段可能给出字典、单键字典列表,或 ``first/second``
    形式的键值对列表;三种都收,认不出的条目直接忽略。

    Args:
        value: ``m_SavedProperties.m_TexEnvs`` 的原始值。

    Returns:
        dict: 贴图名到环境参数的映射。

    复杂度:
        时间 O(条目数),空间同阶。
    """
    result: dict[str, Any] = {}
    if isinstance(value, dict):
        return dict(value)
    for item in value or []:
        if isinstance(item, dict):
            if "first" in item and "second" in item:
                result[str(item["first"])] = item["second"]
            else:
                result.update(item)
        elif isinstance(item, (list, tuple)) and len(item) == 2:
            result[str(item[0])] = item[1]
    return result


class EffectError(Exception):
    """演出特效无法导出；消息面向采集日志，不含堆栈。"""


class EffectEmpty(EffectError):
    """预制体里没有任何可画的粒子层；它不是错误，只是没有可播的内容。"""


@dataclass(frozen=True)
class EffectExport:
    """一份演出特效的导出结果。

    Attributes:
        document: JSON 字节；贴图字段是落盘名，不是路径。
        images: ``(落盘名, PNG 字节)`` 列表，按首次出现顺序去重。
    """

    document: bytes
    images: tuple[tuple[str, bytes], ...]


def export_effect(
    prefab: bytes,
    effect: str,
    dependencies: Sequence[bytes] = (),
    *,
    format: str = EFFECT_FORMAT,
) -> EffectExport:
    """解析一个演出特效预制体，导出粒子层与贴图。

    Args:
        prefab: 特效预制体所在 bundle 的原始字节。
        effect: 命令里的特效路径（``AttributeAttack/Blue/NextEF_...``），
            同时用于定位预制体根节点。
        dependencies: 该 bundle 的依赖包字节；材质与贴图可能落在依赖包里。
        format: 文档的 ``format`` 字段。像素深渊用默认值，闪耀星骑士传
            ``"tskx-effect"``，播放层据此选择校验口径。

    Returns:
        EffectExport: 文档与贴图。

    Raises:
        EffectError: bundle 解析失败、找不到预制体根节点、有粒子在发射但没有
            任何可导出的粒子层，或参数里出现非有限数。

    复杂度:
        时间 O(包内对象数 + 节点数 × 每节点组件数)，空间 O(贴图像素)。
    """
    from collector.unity import ensure_unity_export_importable

    ensure_unity_export_importable()
    import UnityPy

    try:
        env = UnityPy.load(prefab, *dependencies)
        objects = list(env.objects)
    except Exception as exc:
        raise EffectError(f"演出特效 bundle 解析失败:{exc!r}") from exc
    if not objects:
        raise EffectError("演出特效 bundle 里没有对象")

    index: dict[tuple[str, int], Any] = {}
    for obj in objects:
        index.setdefault((obj.assets_file.name, obj.path_id), obj)

    def components_of(game: Any) -> list[Any]:
        """读出一个 GameObject 的组件；缺组件时返回 ``None`` 占位。"""
        return [
            index.get((game.assets_file.name, int(item["component"].get("m_PathID", 0))))
            for item in game.parse_as_dict().get("m_Component") or []
        ]

    def transform_of(game: Any) -> Any | None:
        return next(
            (
                item
                for item in components_of(game)
                if item is not None and item.type.name in ("Transform", "RectTransform")
            ),
            None,
        )

    def children_of(game: Any) -> list[Any]:
        transform = transform_of(game)
        if transform is None:
            return []
        children: list[Any] = []
        for item in transform.parse_as_dict().get("m_Children") or []:
            child = index.get((transform.assets_file.name, int(item.get("m_PathID", 0))))
            if child is None:
                continue
            node = index.get(
                (child.assets_file.name, int((child.parse_as_dict().get("m_GameObject") or {}).get("m_PathID", 0)))
            )
            if node is not None:
                children.append(node)
        return children

    def root_game_object() -> Any:
        """按名字找预制体根；同名有多个时只认没有父节点的那个。"""
        name = effect.rsplit("/", 1)[-1]
        candidates = [
            game
            for game in objects
            if game.type.name == "GameObject" and _name(game) == name
        ]
        if not candidates:
            raise EffectError(f"演出特效缺少根节点 {name}")
        for game in candidates:
            transform = transform_of(game)
            if transform is None:
                continue
            if not int((transform.parse_as_dict().get("m_Father") or {}).get("m_PathID", 0)):
                return game
        return candidates[0]

    images: dict[str, bytes] = {}
    layers: list[dict[str, Any]] = []
    # 有粒子在发射却一层都没导出，说明缺材质/贴图，仍按失败处理；没有粒子
    # 组件、或粒子全部默认不发射，只是「这个预制体当前没有可重放的内容」，
    # 导出空文档即可。
    particle_nodes = 0
    emitting_nodes = 0
    mesh_names: list[str] = []

    def walk(game: Any, position: list[float], scale: list[float], depth: int) -> None:
        """按父级累积位移与缩放，逐节点收集粒子层。"""
        nonlocal particle_nodes, emitting_nodes
        if depth > 64 or len(layers) > MAX_LAYERS:
            return
        local_position = [0.0, 0.0, 0.0]
        local_scale = [1.0, 1.0, 1.0]
        transform = transform_of(game)
        if transform is not None:
            local = transform.parse_as_dict()
            raw_position = local.get("m_LocalPosition") or {}
            raw_scale = local.get("m_LocalScale") or {}
            local_position = [_number(raw_position.get(axis, 0.0)) for axis in "xyz"]
            local_scale = [_number(raw_scale.get(axis, 1.0)) for axis in "xyz"]
        node_position = [
            position[axis] + local_position[axis] * scale[axis] for axis in range(3)
        ]
        node_scale = [scale[axis] * local_scale[axis] for axis in range(3)]
        components = components_of(game)
        particles = next(
            (item for item in components if item is not None and item.type.name == "ParticleSystem"),
            None,
        )
        if particles is not None:
            particle_nodes += 1
            if _emitting(particles):
                emitting_nodes += 1
        elif any(item is not None and item.type.name == "MeshRenderer" for item in components):
            mesh_names.append(_name(game))
        layer = _layer(
            game, components, node_position, node_scale, local_scale, images
        )
        if layer is not None:
            layers.append(layer)
        for child in children_of(game):
            walk(child, node_position, node_scale, depth + 1)

    walk(root_game_object(), [0.0, 0.0, 0.0], [1.0, 1.0, 1.0], 0)
    if not layers and emitting_nodes:
        raise EffectEmpty("演出特效没有可导出的粒子层")

    document = {
        "schema": 1,
        "format": format,
        "version": EFFECT_VERSION,
        "effect": effect,
        "pixelsPerUnit": PIXELS_PER_UNIT,
        "playable": bool(layers),
        "layers": layers,
    }
    if not layers:
        # 纯网格/抓屏预制体，或粒子全部默认不发射：记录结构供排查，播放层
        # 不会把它当粒子特效。
        document["meshes"] = mesh_names
        document["reason"] = (
            "no-emitting-particles" if particle_nodes else "no-particle-components"
        )
    try:
        payload = json.dumps(
            _finite_tree(document), ensure_ascii=False, allow_nan=False, separators=(",", ":")
        )
    except ValueError as exc:
        raise EffectError(f"演出特效参数不是有限数:{exc}") from exc
    return EffectExport(
        document=(payload + "\n").encode("utf-8"),
        images=tuple(images.items()),
    )


def _emitting(particles: Any) -> bool:
    """判断粒子组件是否启用发射。

    读不出 ``EmissionModule`` 时按「在发射」处理：宁可让导出失败暴露结构问题，
    也不要把一份可能有内容的特效静默降级成空文档。

    Args:
        particles: ``ParticleSystem`` 组件。

    Returns:
        bool: 发射模块是否启用。
    """
    try:
        emission = particles.parse_as_dict().get("EmissionModule") or {}
    except Exception:
        return True
    return bool(emission.get("enabled"))


def _tint(components: list[Any]) -> dict[str, Any] | None:
    """读粒子节点上材质颜色脚本的主贴图色与自发光色。

    每个粒子节点挂一个 ``MonoBehaviour``，``_mainTexColor`` 与
    ``_emissionMapColor`` 是 Unity 颜色四元组；粒子的最终颜色是贴图、
    起始色与这两个颜色的乘积。找不到时返回 ``None``，播放层按白色处理。

    Args:
        components: 该节点的组件表（含 ``None`` 占位）。

    Returns:
        dict | None: ``{"main": [...], "emission": [...]}``；节点上没有
        这样的脚本时为 ``None``。
    """

    def rgba(color: Any, default: tuple[float, float, float, float]) -> list[float]:
        if not isinstance(color, dict):
            return list(default)
        return [
            _number(color.get(channel, default[index]))
            for index, channel in enumerate("rgba")
        ]

    for item in components:
        if item is None or item.type.name != "MonoBehaviour":
            continue
        try:
            data = item.parse_as_dict()
        except Exception:
            continue
        main = data.get("_mainTexColor")
        emission = data.get("_emissionMapColor")
        if not isinstance(main, dict) and not isinstance(emission, dict):
            continue
        return {
            "main": rgba(main, (1.0, 1.0, 1.0, 1.0)),
            "emission": rgba(emission, (0.0, 0.0, 0.0, 1.0)),
        }
    return None


def _layer(
    game: Any,
    components: list[Any],
    position: list[float],
    scale: list[float],
    local_scale: list[float],
    images: dict[str, bytes],
) -> dict[str, Any] | None:
    """把单个节点的 ``ParticleSystem`` 读成一层；不参与渲染时返回 ``None``。

    Args:
        game: 节点。
        components: 该节点的组件表（含 ``None`` 占位）。
        position: 累积到该节点的位移。
        scale: 累积到该节点的缩放。
        local_scale: 该节点自身的局部缩放；``scalingMode`` 为 Local 时尺寸只乘它。
        images: 贴图表，就地写入。

    Returns:
        dict | None: 层参数；没有粒子、未启用或贴图读不出来时返回 ``None``。
    """
    particles = next(
        (item for item in components if item is not None and item.type.name == "ParticleSystem"),
        None,
    )
    renderer = next(
        (
            item
            for item in components
            if item is not None and item.type.name == "ParticleSystemRenderer"
        ),
        None,
    )
    if particles is None or renderer is None:
        return None
    try:
        data = particles.parse_as_dict()
        rendered = renderer.parse_as_dict()
    except Exception:
        return None
    emission = data.get("EmissionModule") or {}
    if not emission.get("enabled"):
        return None
    # UIParticle 把渲染交给 CanvasRenderer，会主动关掉 ParticleSystemRenderer；
    # 出现过 CanvasRenderer 就当这层仍在画。
    canvas_particle = any(
        item is not None and item.type.name == "CanvasRenderer" for item in components
    )
    pointers = rendered.get("m_Materials") or []
    if (not rendered.get("m_Enabled", 1) and not canvas_particle) or not pointers:
        return None
    texture = _texture(renderer, pointers)
    if texture is None:
        return None
    name, payload = texture
    images.setdefault(name, payload)
    blend, floats = _blend(renderer)
    layer: dict[str, Any] = {
        "name": _name(game),
        "file": name,
        "position": position,
        "scale": scale,
        "localScale": local_scale,
        "scalingMode": int(_number(data.get("scalingMode", 1))),
        "lengthInSec": _number(data.get("lengthInSec", 5.0)),
        "looping": bool(data.get("looping", True)),
        "startDelay": data.get("startDelay") or {},
        "blend": blend,
        "floats": floats,
        "renderMode": int(rendered.get("m_RenderMode", 0) or 0),
    }
    for key, field in LAYER_MODULES:
        layer[key] = data.get(field) or {}
    tint = _tint(components)
    if tint is not None:
        layer["tint"] = tint
    return layer


def _texture(renderer: Any, pointers: list[Any]) -> tuple[str, bytes] | None:
    """按渲染器的第一个材质取主贴图，返回 ``(落盘名, PNG)``。

    Args:
        renderer: ``ParticleSystemRenderer``。
        pointers: 材质的 PPtr 列表。

    Returns:
        tuple[str, bytes] | None: 贴图；材质或贴图读不出来时返回 ``None``。
    """
    try:
        material = _ref(renderer, pointers[0])
        textures = _texture_map(
            (material.parse_as_dict().get("m_SavedProperties") or {}).get("m_TexEnvs")
        )
        env = textures.get("_BaseMap") or textures.get("_MainTex") or {}
        pointer = env.get("m_Texture") or {}
        if not int(pointer.get("m_PathID", 0)):
            return None
        image = _ref(material, pointer).parse_as_object().image.convert("RGBA")
    except Exception:
        return None
    if image.width > MAX_TEXTURE_SIDE or image.height > MAX_TEXTURE_SIDE:
        return None
    payload = _png_bytes(image)
    return f"image-{hashlib.sha256(payload).hexdigest()[:20]}.png", payload


def _blend(renderer: Any) -> tuple[str, dict[str, float]]:
    """读材质混合模式，只留下判定所需的几个浮点参数。

    Unity 的加色混合是 dst 侧取 ``One(1)``；其余（尤其
    ``OneMinusSrcAlpha(10)``）按常规 alpha 混合画。

    Args:
        renderer: ``ParticleSystemRenderer``。

    Returns:
        tuple: ``(混合模式, 保留的浮点参数)``；读不到材质时是常规混合与空表。
    """
    source = _properties(_saved(renderer).get("m_Floats"))
    floats = {
        name: _number(source[name]) for name in BLEND_FIELDS if name in source
    }
    dst = floats.get("_DstBlend", floats.get("_BlendDst"))
    return ("additive" if dst == 1.0 else "alpha"), floats


def _finite_tree(value: Any) -> Any:
    """递归把非有限浮点换成 0。

    Unity 用 ``Infinity`` 表示曲线的瞬时跃变（``inSlope``/``outSlope`` 常见），
    而 JSON 没有无限大。换掉斜率只让过渡略硬，比整份文档写不出去好。

    Args:
        value: 任意 JSON 结构。

    Returns:
        Any: 不含非有限浮点的新结构。
    """
    if isinstance(value, float):
        return value if math.isfinite(value) else 0.0
    if isinstance(value, dict):
        return {key: _finite_tree(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_finite_tree(item) for item in value]
    return value


def _properties(value: Any) -> dict[str, Any]:
    """把 Unity 的属性表归一成 ``名字 -> 值``。

    UnityPy 对同一字段可能给出字典、单键字典列表，或 ``first/second`` 形式的
    键值对列表；三种都收，认不出的条目直接忽略。

    Args:
        value: ``m_SavedProperties`` 下的属性表。

    Returns:
        dict: 归一后的属性表；无法识别时是空表。
    """
    if isinstance(value, dict):
        return dict(value)
    result: dict[str, Any] = {}
    for item in value or []:
        if isinstance(item, dict):
            if "first" in item and "second" in item:
                result[str(item["first"])] = item["second"]
            else:
                result.update(item)
        elif isinstance(item, (list, tuple)) and len(item) == 2:
            result[str(item[0])] = item[1]
    return result


def _saved(owner: Any) -> dict[str, Any]:
    """读材质的 ``m_SavedProperties``；读不出来时返回空表。"""
    try:
        material = _ref(owner, (owner.parse_as_dict().get("m_Materials") or [])[0])
        return material.parse_as_dict().get("m_SavedProperties") or {}
    except Exception:
        return {}


def _ref(owner: Any, pointer: dict[str, Any]) -> Any:
    """把 ``m_FileID``/``m_PathID`` 引用解析成对象，支持跨包引用。"""
    from UnityPy.classes.PPtr import PPtr

    return PPtr(
        m_FileID=int(pointer.get("m_FileID", 0)),
        m_PathID=int(pointer.get("m_PathID", 0)),
        assetsfile=owner.assets_file,
    ).deref()


def _name(game: Any) -> str:
    """读 GameObject 名字，读不出时返回空串。"""
    try:
        return str(game.parse_as_dict().get("m_Name", ""))
    except Exception:
        return ""
