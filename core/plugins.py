"""游戏插件包的发现、签名校验与载入。

插件包把一个游戏的 Python 模块、``game.json`` 与浏览页面收在同一个目录里，
由主程序按插件清单加载。三款现有游戏都按插件发布：仍随安装包内置，但可以
从可写插件目录安装更新版本，主程序版本不需要跟着变。

插件目录布局（安装态）::

    <plugins>/<id>/
      plugin.json          # 本模块解析的清单
      files.json           # 文件哈希清单，签名对象就是它的原始字节
      files.json.sig       # Ed25519 base64 签名
      game.json            # 与 games/<id>/game.json 同格式
      <id>/                # Python 包，入口统一写成 games.<id>.module:MODULE
      viewer/              # 可选，按 viewer/ 根布局提供游戏页面

``<id>/`` 会通过 ``games`` 包的 ``__path__`` 暴露成 ``games.<id>``，所以游戏模块
内部原有的 ``games.<id>.*`` 绝对导入不需要改写。默认插件直接从 ``games/<id>/``
读取，没有 ``files.json`` 时按随程序发布的受信内容处理；从可写目录安装的插件
必须带有效签名与完整哈希清单，校验失败不会加载。
"""

from __future__ import annotations

import hashlib
import importlib
import json
import os
import re
import stat
import sys
import threading
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from core.identity import PLUGIN_KEY_ID, plugin_public_key_bytes
from core.update.release import ReleaseError, verify_manifest_signature
from core.version import APP_VERSION, compare_versions, parse_version

#: 插件清单格式版本。
PLUGIN_SCHEMA = 1

#: 插件加载 API 版本。主程序只接受自己认识的版本，不猜测兼容性。
PLUGIN_API_VERSION = 1

#: 插件清单、文件清单与签名文件名。
PLUGIN_META_NAME = "plugin.json"
PLUGIN_FILES_NAME = "files.json"
PLUGIN_SIGNATURE_NAME = "files.json.sig"

#: 插件 id 同时用作目录名与 ``games.<id>`` 包名，因此限制为小写安全字符。
_PLUGIN_ID = re.compile(r"^[a-z][a-z0-9_-]*$")

#: ``module:attr`` 入口的标识符规则。
_ENTRY = re.compile(r"^[A-Za-z_][A-Za-z0-9_.]*:[A-Za-z_][A-Za-z0-9_]*$")

#: 文件哈希。
_SHA256 = re.compile(r"^[0-9a-f]{64}$")

#: 清单允许字段；多写字段按错误处理，避免拼写问题被静默忽略。
_MANIFEST_FIELDS = frozenset({
    "schema",
    "id",
    "name",
    "version",
    "apiVersion",
    "minAppVersion",
    "entry",
    "update",
    "game",
    "viewer",
})

#: 文件清单允许字段。
_FILES_FIELDS = frozenset({"schema", "id", "version", "files"})


class PluginError(ValueError):
    """插件清单、文件树或签名不合法。"""


@dataclass(frozen=True)
class PluginManifest:
    """校验通过的插件清单。

    Attributes:
        id: 插件 id，也是目录名与 ``games.<id>`` 包名。
        name: 展示名称。
        version: 插件版本，使用三段数字版本号。
        api_version: 插件加载 API 版本。
        min_app_version: 允许运行该插件的最低主程序版本。
        entry: 游戏模块入口，形如 ``games.<id>.module:MODULE``。
        update: 可选更新 provider 入口。
        game: ``game.json`` 相对路径。
        viewer: 可选观看层根相对路径。
    """

    id: str
    name: str
    version: str
    api_version: int
    min_app_version: str
    entry: str
    update: str | None
    game: str
    viewer: str | None


@dataclass(frozen=True)
class Plugin:
    """一个已发现的插件。

    Attributes:
        manifest: 校验后的清单。
        root: 插件清单与 ``game.json`` 所在目录。
        code_root: 要加入 ``games.__path__`` 的目录；其下必须有 ``<id>/`` 包。
        game_meta: ``game.json`` 的绝对路径。
        viewer_root: 观看层根；``None`` 表示使用主程序自带页面。
        bundled: 是否随程序发布，而不是从可写目录安装。
        verified: 是否通过签名与哈希校验。
        dev: 是否从 ``--plugin-dir`` 指定的未打包源码目录加载。
    """

    manifest: PluginManifest
    root: Path
    code_root: Path
    game_meta: Path
    viewer_root: Path | None
    bundled: bool
    verified: bool
    dev: bool = False

    @property
    def id(self) -> str:
        """返回插件 id。"""
        return self.manifest.id

    @property
    def version(self) -> str:
        """返回插件版本。"""
        return self.manifest.version

    @property
    def name(self) -> str:
        """返回插件展示名称。"""
        return self.manifest.name


def _plain_text(value: object, label: str) -> str:
    """校验非空、无控制字符的文本。"""
    if not isinstance(value, str) or not value.strip():
        raise PluginError(f"{label} 必须是非空字符串")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value):
        raise PluginError(f"{label} 不能包含控制字符")
    return value


def _relative_path(value: object, label: str) -> str:
    """校验包内相对路径；拒绝绝对路径、反斜杠与 ``..``。"""
    if not isinstance(value, str) or not value.strip():
        raise PluginError(f"{label} 必须是非空相对路径")
    if "\\" in value or value.startswith("/"):
        raise PluginError(f"{label} 必须是 POSIX 相对路径")
    if any(":" in part for part in PurePosixPath(value).parts):
        raise PluginError(f"{label} 不能包含冒号")
    parts = PurePosixPath(value).parts
    if not parts or any(part in ("", ".", "..") for part in parts):
        raise PluginError(f"{label} 不能包含空段、``.`` 或 ``..``")
    return value


def _version(value: object, label: str) -> str:
    """校验三段数字版本号，并返回去空白后的文本。"""
    text = _plain_text(value, label).strip()
    try:
        parse_version(text)
    except ValueError as exc:
        raise PluginError(f"{label} 不是有效版本号: {exc}") from None
    return text


def parse_manifest(
    document: object,
    *,
    label: str = PLUGIN_META_NAME,
    expected_id: str | None = None,
    app_version: str = APP_VERSION,
) -> PluginManifest:
    """解析并校验插件清单。

    Args:
        document: ``plugin.json`` 的 JSON 对象。
        label: 出错信息里的文件标识。
        expected_id: 目录名对应的 id；给出时要求清单与之一致。
        app_version: 当前主程序版本，用于检查 ``minAppVersion``。

    Returns:
        PluginManifest: 校验后的清单。

    Raises:
        PluginError: 字段缺失、未知、类型错误、版本不兼容或入口越界。

    复杂度:
        时间/空间 O(清单字段数)。
    """
    if not isinstance(document, Mapping):
        raise PluginError(f"{label} 必须是 JSON 对象")
    unknown = sorted(set(document) - _MANIFEST_FIELDS)
    if unknown:
        raise PluginError(f"{label} 含未声明字段: {unknown}")
    if document.get("schema") != PLUGIN_SCHEMA:
        raise PluginError(
            f"{label} 的 schema={document.get('schema')!r} 不受支持(需要 {PLUGIN_SCHEMA})"
        )
    plugin_id = _plain_text(document.get("id"), f"{label}.id")
    if not _PLUGIN_ID.fullmatch(plugin_id):
        raise PluginError(f"{label}.id 只能使用小写字母、数字、下划线与连字符")
    if expected_id is not None and plugin_id != expected_id:
        raise PluginError(f"{label}.id={plugin_id!r} 与目录名 {expected_id!r} 不一致")
    api_version = document.get("apiVersion")
    if isinstance(api_version, bool) or not isinstance(api_version, int):
        raise PluginError(f"{label}.apiVersion 必须是整数")
    if api_version != PLUGIN_API_VERSION:
        raise PluginError(
            f"{label}.apiVersion={api_version} 不受支持(当前 {PLUGIN_API_VERSION})"
        )
    min_app_version = _version(document.get("minAppVersion"), f"{label}.minAppVersion")
    try:
        compatible = compare_versions(min_app_version, app_version) <= 0
    except ValueError as exc:
        raise PluginError(f"比较主程序版本失败: {exc}") from None
    if not compatible:
        raise PluginError(
            f"{label} 需要主程序 {min_app_version} 或更高版本，当前 {app_version}"
        )
    entry = _entry(document.get("entry"), f"{label}.entry", plugin_id)
    update_value = document.get("update")
    update = None if update_value is None else _entry(
        update_value, f"{label}.update", plugin_id
    )
    game = _relative_path(document.get("game", "game.json"), f"{label}.game")
    viewer_value = document.get("viewer")
    viewer = None if viewer_value is None else _relative_path(
        viewer_value, f"{label}.viewer"
    )
    return PluginManifest(
        id=plugin_id,
        name=_plain_text(document.get("name"), f"{label}.name"),
        version=_version(document.get("version"), f"{label}.version"),
        api_version=api_version,
        min_app_version=min_app_version,
        entry=entry,
        update=update,
        game=game,
        viewer=viewer,
    )


def _entry(value: object, label: str, plugin_id: str) -> str:
    """校验入口只指向本插件自己的 ``games.<id>`` 包。"""
    text = _plain_text(value, label)
    if not _ENTRY.fullmatch(text):
        raise PluginError(f'{label} 写法非法(期望 "module:attr"): {text!r}')
    module_name = text.partition(":")[0]
    expected_prefix = f"games.{plugin_id}."
    if not module_name.startswith(expected_prefix):
        raise PluginError(f"{label} 必须指向 {expected_prefix}*: {text!r}")
    if ".." in module_name:
        raise PluginError(f"{label} 不能包含 ``..``")
    return text


def load_manifest(
    path: str | Path,
    *,
    expected_id: str | None = None,
    app_version: str = APP_VERSION,
) -> PluginManifest:
    """读取并校验一个 ``plugin.json`` 文件。"""
    target = Path(path)
    try:
        document = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise PluginError(f"{target} 无法解析: {type(exc).__name__}: {exc}") from None
    return parse_manifest(
        document,
        label=str(target),
        expected_id=expected_id,
        app_version=app_version,
    )


def _sha256(path: Path) -> str:
    """计算文件 SHA-256；分块读取，避免把大页面一次读进内存。"""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def is_link(path: Path) -> bool:
    """判断路径是否是符号链接或 Windows reparse point(junction 等)。

    读取失败时按链接处理（fail-closed），路径不存在除外。
    """
    try:
        if path.is_symlink():
            return True
    except OSError:
        return True
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    except OSError:
        return True
    attributes = getattr(info, "st_file_attributes", 0)
    return bool(attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _safe_member(root: Path, relative: str) -> Path:
    """把已校验的相对路径拼到根下，并确认 realpath 仍在根内。"""
    candidate = root.joinpath(*PurePosixPath(relative).parts)
    real_root = os.path.realpath(root)
    real_candidate = os.path.realpath(candidate)
    if real_candidate != real_root and not real_candidate.startswith(real_root + os.sep):
        raise PluginError(f"路径越出插件目录: {relative}")
    return candidate


def verify_plugin_tree(
    root: str | Path,
    manifest: PluginManifest,
    *,
    public_key: bytes | None = None,
) -> None:
    """校验安装态插件的签名、文件清单与文件内容。

    ``files.json`` 必须覆盖除它自己和签名文件之外的全部普通文件；
    ``__pycache__`` 与 ``*.pyc`` 是 Python 运行产生的，允许存在但不参与清单。

    Args:
        root: 插件目录。
        manifest: 已解析的插件清单。
        public_key: 可注入的插件 Ed25519 公钥；``None`` 时用 ``PLUGIN_PUBLIC_KEY``。

    Raises:
        PluginError: 缺文件、未知文件、签名不对、哈希不符或路径越界。

    复杂度:
        时间 O(插件总字节数),空间 O(文件数 + 单个文件块)。
    """
    plugin_root = Path(root)
    if is_link(plugin_root):
        raise PluginError(f"插件目录不能是链接: {plugin_root}")
    files_path = plugin_root / PLUGIN_FILES_NAME
    signature_path = plugin_root / PLUGIN_SIGNATURE_NAME
    try:
        raw_files = files_path.read_bytes()
    except OSError as exc:
        raise PluginError(f"缺少插件文件清单 {files_path}: {exc}") from None
    try:
        signature = signature_path.read_text(encoding="ascii")
    except (OSError, UnicodeError) as exc:
        raise PluginError(f"缺少插件签名 {signature_path}: {exc}") from None
    try:
        verify_manifest_signature(
            raw_files,
            signature,
            public_key=public_key if public_key is not None else plugin_public_key_bytes(),
        )
    except ReleaseError as exc:
        raise PluginError(str(exc)) from None
    try:
        document = json.loads(raw_files.decode("utf-8"))
    except (UnicodeError, ValueError) as exc:
        raise PluginError(f"{files_path} 无法解析: {exc}") from None
    if not isinstance(document, Mapping):
        raise PluginError(f"{files_path} 必须是 JSON 对象")
    unknown = sorted(set(document) - _FILES_FIELDS)
    if unknown:
        raise PluginError(f"{files_path} 含未声明字段: {unknown}")
    if document.get("schema") != PLUGIN_SCHEMA:
        raise PluginError(f"{files_path} 的 schema 不受支持")
    if document.get("id") != manifest.id:
        raise PluginError(f"{files_path} 的 id 与 plugin.json 不一致")
    if document.get("version") != manifest.version:
        raise PluginError(f"{files_path} 的 version 与 plugin.json 不一致")
    entries = document.get("files")
    if not isinstance(entries, Mapping) or not entries:
        raise PluginError(f"{files_path}.files 必须是非空对象")
    declared: set[str] = set()
    for relative, digest in entries.items():
        name = _relative_path(relative, f"{files_path}.files 的键")
        if not isinstance(digest, str) or not _SHA256.fullmatch(digest):
            raise PluginError(f"{files_path}.files[{name!r}] 不是小写 SHA-256")
        path = _safe_member(plugin_root, name)
        if is_link(path):
            raise PluginError(f"插件文件不能是链接: {name}")
        if not path.is_file():
            raise PluginError(f"插件缺文件: {name}")
        if _sha256(path) != digest:
            raise PluginError(f"插件文件哈希不符: {name}")
        declared.add(name)
    if PLUGIN_META_NAME not in declared:
        raise PluginError(f"{files_path} 必须包含 {PLUGIN_META_NAME}")
    if manifest.game not in declared:
        raise PluginError(f"{files_path} 必须包含 {manifest.game}")
    package_dir = plugin_root / manifest.id
    if not package_dir.is_dir():
        raise PluginError(f"插件缺 Python 包目录: {package_dir}")
    for entry in (manifest.entry, manifest.update):
        if entry is None:
            continue
        module_name = entry.partition(":")[0]
        target = package_dir.joinpath(*module_name.split(".")[2:])
        if not target.with_suffix(".py").is_file() and not (target / "__init__.py").is_file():
            raise PluginError(f"插件入口模块不存在: {module_name}")
    if manifest.viewer is not None:
        viewer = _safe_member(plugin_root, manifest.viewer)
        if not viewer.is_dir():
            raise PluginError(f"插件观看层目录不存在: {manifest.viewer}")
    for path in plugin_root.rglob("*"):
        if is_link(path):
            raise PluginError(f"插件目录不能包含链接: {path.relative_to(plugin_root).as_posix()}")
        if not path.is_file():
            continue
        relative = path.relative_to(plugin_root).as_posix()
        if relative in (PLUGIN_FILES_NAME, PLUGIN_SIGNATURE_NAME):
            continue
        if relative.startswith("__pycache__/") or "/__pycache__/" in relative:
            continue
        if relative.endswith(".pyc"):
            continue
        if relative not in declared:
            raise PluginError(f"插件含未声明文件: {relative}")


class PluginManager:
    """发现内置与已安装插件，并按版本选择实际加载的包。

    内置插件从 ``games/<id>/plugin.json`` 读取；已安装插件从
    ``installed_root/<id>/plugin.json`` 读取。同一个 id 两边都存在时，版本更高
    的一方生效；版本相同由已安装包覆盖内置包。已安装包必须通过签名与哈希校验。

    Args:
        games_root: 内置游戏目录。
        installed_root: 可写插件目录；``None`` 时不加载外部插件。
        dev_roots: 未打包的开发插件仓根目录；每个目录下按 ``<id>/plugin.json``
            发现源码插件，不要求签名，且优先于内置与已安装版本。
        viewer_root: 主程序观看层根，内置插件没有自带页面时使用。
        public_key: 可注入的插件 Ed25519 公钥；``None`` 时用 ``PLUGIN_PUBLIC_KEY``。
        require_signature: 已安装插件是否必须验签；生产环境必须为 ``True``。
        app_version: 当前主程序版本，用于检查 ``minAppVersion``。
    """

    def __init__(
        self,
        games_root: str | Path,
        *,
        installed_root: str | Path | None = None,
        dev_roots: Iterable[str | Path] | None = None,
        viewer_root: str | Path | None = None,
        public_key: bytes | None = None,
        plugin_key_id: str = PLUGIN_KEY_ID,
        require_signature: bool = True,
        app_version: str = APP_VERSION,
    ) -> None:
        self.games_root = Path(games_root)
        self.installed_root = Path(installed_root) if installed_root is not None else None
        self.dev_roots = tuple(Path(root) for root in dev_roots or ())
        self.viewer_root = Path(viewer_root) if viewer_root is not None else None
        self.public_key = public_key if public_key is not None else plugin_public_key_bytes()
        self.plugin_key_id = str(plugin_key_id)
        self.require_signature = bool(require_signature)
        self.app_version = str(app_version)
        self.errors: list[str] = []
        self._plugins: dict[str, Plugin] = {}
        self._added_paths: list[str] = []
        self._refresh_lock = threading.RLock()
        self.refresh()

    def refresh(self) -> None:
        """重新扫描内置与已安装插件，并按 id 选择版本。

        单个插件损坏不会让整个服务起不来：错误记录在 :attr:`errors`，损坏的
        插件不进入注册表；同 id 的内置版本仍可继续使用。

        重新扫描会清掉版本或来源发生变化的游戏模块缓存（``games.<id>.*``），
        再让下一次导入按新的插件目录解析。这样安装、更新或移除插件后不必重启
        主程序；已经拿到旧模块对象的任务仍按旧代码跑完，不受影响。
        """
        with self._refresh_lock:
            previous = dict(self._plugins)
            self._plugins = {}
            self.errors = []
            for plugin in self._scan_bundled():
                self._plugins[plugin.id] = plugin
            for plugin in self._scan_installed():
                current = self._plugins.get(plugin.id)
                if current is None:
                    self._plugins[plugin.id] = plugin
                    continue
                try:
                    newer = compare_versions(plugin.version, current.version) >= 0
                except ValueError as exc:
                    self.errors.append(f"插件 {plugin.id} 版本比较失败: {exc}")
                    continue
                if newer:
                    self._plugins[plugin.id] = plugin
                else:
                    self.errors.append(
                        f"已安装插件 {plugin.id} {plugin.version} 低于内置版本 "
                        f"{current.version}，继续使用内置版本"
                    )
            for plugin in self._scan_dev():
                current = self._plugins.get(plugin.id)
                if current is not None and current.dev:
                    self.errors.append(
                        f"开发插件 {plugin.id} 在多个 --plugin-dir 中重复，使用 {plugin.root}"
                    )
                self._plugins[plugin.id] = plugin
            self.close()
            self._activate_paths()
            # 先切换 ``games.__path__`` 再清缓存：反过来的话，切换完成前有请求
            # 重新导入旧路径，会把刚清掉的模块又写回 ``sys.modules``。
            self._invalidate_modules(previous)

    def _invalidate_modules(self, previous: Mapping[str, Plugin]) -> None:
        """清掉版本或来源变化的 ``games.<id>`` 模块缓存。

        Args:
            previous: 刷新前的生效插件表。

        Returns:
            None

        复杂度:
            时间 O(旧插件数 + 相关模块数),空间 O(相关模块数)。
        """
        for game_id in sorted(set(previous) | set(self._plugins)):
            old = previous.get(game_id)
            new = self._plugins.get(game_id)
            if (
                old is not None
                and new is not None
                and old.version == new.version
                and old.root == new.root
            ):
                continue
            prefix = f"games.{game_id}"
            stale = [
                name
                for name in sys.modules
                if name == prefix or name.startswith(prefix + ".")
            ]
            for name in stale:
                sys.modules.pop(name, None)
        importlib.invalidate_caches()

    def plugins(self) -> list[Plugin]:
        """返回按 id 排序的生效插件。"""
        with self._refresh_lock:
            return [self._plugins[key] for key in sorted(self._plugins)]

    def ids(self) -> set[str]:
        """返回生效插件 id。"""
        with self._refresh_lock:
            return set(self._plugins)

    def get(self, game_id: str) -> Plugin | None:
        """按 id 取生效插件；不存在时返回 ``None``。"""
        with self._refresh_lock:
            return self._plugins.get(game_id)

    def game_meta_path(self, game_id: str) -> Path | None:
        """返回生效插件的 ``game.json`` 路径；不是插件时返回 ``None``。"""
        plugin = self.get(game_id)
        return plugin.game_meta if plugin is not None else None

    def viewer_for(self, game_id: str) -> Path | None:
        """返回插件自带的观看层根；没有时返回 ``None``。"""
        plugin = self.get(game_id)
        return plugin.viewer_root if plugin is not None else None

    def _scan_bundled(self) -> list[Plugin]:
        """扫描 ``games/<id>/plugin.json``。"""
        if not self.games_root.is_dir():
            return []
        plugins: list[Plugin] = []
        for meta in sorted(self.games_root.glob(f"*/{PLUGIN_META_NAME}")):
            root = meta.parent
            try:
                manifest = load_manifest(
                    meta,
                    expected_id=root.name,
                    app_version=self.app_version,
                )
                game_meta = _safe_member(root, manifest.game)
                if not game_meta.is_file():
                    raise PluginError(f"缺少 {game_meta}")
                plugins.append(
                    Plugin(
                        manifest=manifest,
                        root=root,
                        code_root=self.games_root,
                        game_meta=game_meta,
                        viewer_root=self.viewer_root,
                        bundled=True,
                        verified=False,
                    )
                )
            except PluginError as exc:
                self.errors.append(str(exc))
        return plugins

    def _scan_installed(self) -> list[Plugin]:
        """扫描可写插件目录，并要求通过签名与文件清单校验。"""
        root = self.installed_root
        if root is None or not root.is_dir():
            return []
        plugins: list[Plugin] = []
        for meta in sorted(root.glob(f"*/{PLUGIN_META_NAME}")):
            plugin_root = meta.parent
            if plugin_root.name.startswith("."):
                continue
            try:
                if is_link(plugin_root):
                    raise PluginError("插件目录不能是链接")
                manifest = load_manifest(
                    meta,
                    expected_id=plugin_root.name,
                    app_version=self.app_version,
                )
                if self.require_signature:
                    verify_plugin_tree(plugin_root, manifest, public_key=self.public_key)
                package_dir = plugin_root / manifest.id
                if not package_dir.is_dir():
                    raise PluginError(f"插件缺 Python 包目录: {package_dir}")
                game_meta = _safe_member(plugin_root, manifest.game)
                if not game_meta.is_file():
                    raise PluginError(f"缺少 {game_meta}")
                viewer_root = None
                if manifest.viewer is not None:
                    candidate = _safe_member(plugin_root, manifest.viewer)
                    if not candidate.is_dir():
                        raise PluginError(f"插件观看层目录不存在: {candidate}")
                    viewer_root = candidate
                plugins.append(
                    Plugin(
                        manifest=manifest,
                        root=plugin_root,
                        code_root=plugin_root,
                        game_meta=game_meta,
                        viewer_root=viewer_root,
                        bundled=False,
                        verified=self.require_signature,
                    )
                )
            except PluginError as exc:
                self.errors.append(f"{plugin_root}: {exc}")
        return plugins

    def _scan_dev(self) -> list[Plugin]:
        """扫描 ``--plugin-dir`` 指定的未打包插件仓。

        每个仓按 ``<id>/plugin.json`` 发现一个源码插件，``<id>/`` 本身是
        ``games.<id>`` 包目录；仓根加入 ``games.__path__``，仓内 ``viewer/``
        作为观看层根。开发插件不要求签名，但不跳过清单、入口与路径检查。
        """
        plugins: list[Plugin] = []
        for root in self.dev_roots:
            if not root.is_dir():
                self.errors.append(f"开发插件目录不存在: {root}")
                continue
            if is_link(root):
                self.errors.append(f"开发插件目录不能是链接: {root}")
                continue
            for meta in sorted(root.glob(f"*/{PLUGIN_META_NAME}")):
                source = meta.parent
                try:
                    if is_link(meta):
                        raise PluginError("插件清单不能是链接")
                    if is_link(source):
                        raise PluginError("插件源码目录不能是链接")
                    manifest = load_manifest(
                        meta,
                        expected_id=source.name,
                        app_version=self.app_version,
                    )
                    source = _safe_member(root, manifest.id)
                    if not (source / "__init__.py").is_file():
                        raise PluginError("插件源码目录缺少 __init__.py")
                    game_meta = _safe_member(source, manifest.game)
                    if is_link(game_meta):
                        raise PluginError(f"{manifest.game} 不能是链接")
                    if not game_meta.is_file():
                        raise PluginError(f"缺少 {game_meta}")
                    module_name = manifest.entry.partition(":")[0]
                    module_path = source.joinpath(*module_name.split(".")[2:])
                    if not module_path.with_suffix(".py").is_file() and not (
                        module_path / "__init__.py"
                    ).is_file():
                        raise PluginError(f"插件入口模块不存在: {module_name}")
                    viewer_root = None
                    if manifest.viewer is not None:
                        candidate = _safe_member(root, manifest.viewer)
                        if is_link(candidate):
                            raise PluginError("插件观看层目录不能是链接")
                        if not candidate.is_dir():
                            raise PluginError(f"插件观看层目录不存在: {candidate}")
                        viewer_root = candidate
                    elif (root / "viewer").is_dir():
                        if is_link(root / "viewer"):
                            raise PluginError("插件观看层目录不能是链接")
                        viewer_root = root / "viewer"
                    plugins.append(
                        Plugin(
                            manifest=manifest,
                            root=source,
                            code_root=root,
                            game_meta=game_meta,
                            viewer_root=viewer_root,
                            bundled=False,
                            verified=False,
                            dev=True,
                        )
                    )
                except PluginError as exc:
                    self.errors.append(f"开发插件 {source}: {exc}")
        return plugins

    def _activate_paths(self) -> None:
        """把生效插件的代码根加入 ``games.__path__``。

        已安装插件插到最前面，确保 ``games.<id>`` 命中外部版本；内置插件的
        ``games_root`` 追加到末尾，只用于源码树或测试里尚未在路径上的目录。
        """
        import games as games_package

        path = getattr(games_package, "__path__", None)
        if path is None:
            return
        wanted: list[tuple[str, bool]] = []
        for plugin in self._plugins.values():
            target = str(plugin.code_root.resolve())
            wanted.append((target, not plugin.bundled))
        for target, front in wanted:
            if target in path:
                continue
            if front:
                path.insert(0, target)
            else:
                path.append(target)
            self._added_paths.append(target)

    def close(self) -> None:
        """撤销本实例加入的 ``games.__path__`` 条目，供测试与热重载使用。"""
        import games as games_package

        path = getattr(games_package, "__path__", None)
        if path is None:
            return
        for target in self._added_paths:
            while target in path:
                path.remove(target)
        self._added_paths.clear()

    def __enter__(self) -> PluginManager:
        return self

    def __exit__(self, exc_type, exc, traceback) -> None:
        self.close()
