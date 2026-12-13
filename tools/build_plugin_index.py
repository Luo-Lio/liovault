"""从插件 zip 包生成在线仓库索引。"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import urllib.parse
import zipfile
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.identity import PLUGIN_KEY_ID
from core.plugins import is_link

#: 仓库根（发布树 ``LioVault/`` 的上一级）。
REPO_ROOT = Path(__file__).resolve().parents[2]

_PLUGIN_ID = re.compile(r"^[a-z][a-z0-9_-]*$")
_VERSION = re.compile(r"^\d+\.\d+\.\d+$")
_MANIFEST_MAX_BYTES = 1024 * 1024


class BuildPluginIndexError(RuntimeError):
    """插件仓库索引构建失败。"""


def _manifest_from_archive(path: Path) -> dict:
    try:
        with zipfile.ZipFile(path) as archive:
            entries = [info for info in archive.infolist() if info.filename == "plugin.json"]
            if len(entries) != 1 or entries[0].file_size > _MANIFEST_MAX_BYTES:
                raise BuildPluginIndexError(f"{path} 缺少有效的包根 plugin.json")
            document = json.loads(archive.read(entries[0]).decode("utf-8"))
    except BuildPluginIndexError:
        raise
    except (OSError, UnicodeError, ValueError, zipfile.BadZipFile) as exc:
        raise BuildPluginIndexError(f"{path} 无法读取包根 plugin.json（{type(exc).__name__}）") from None
    if not isinstance(document, dict):
        raise BuildPluginIndexError(f"{path} 的 plugin.json 必须是 JSON 对象")
    return document


def _validated_manifest(path: Path) -> dict:
    document = _manifest_from_archive(path)
    plugin_id = document.get("id")
    if not isinstance(plugin_id, str) or not _PLUGIN_ID.fullmatch(plugin_id):
        raise BuildPluginIndexError(f"{path} 的 plugin.json.id 格式无效")
    name = document.get("name")
    if not isinstance(name, str) or not name.strip():
        raise BuildPluginIndexError(f"{path} 的 plugin.json.name 必须是非空字符串")
    version = document.get("version")
    if not isinstance(version, str) or not _VERSION.fullmatch(version):
        raise BuildPluginIndexError(f"{path} 的 plugin.json.version 必须是三段数字版本")
    api_version = document.get("apiVersion")
    if isinstance(api_version, bool) or not isinstance(api_version, int) or api_version != 1:
        raise BuildPluginIndexError(f"{path} 的 plugin.json.apiVersion 必须是 1")
    min_app_version = document.get("minAppVersion")
    if not isinstance(min_app_version, str) or not _VERSION.fullmatch(min_app_version):
        raise BuildPluginIndexError(
            f"{path} 的 plugin.json.minAppVersion 必须是三段数字版本"
        )
    notes = document.get("notes")
    if notes is not None and not isinstance(notes, str):
        raise BuildPluginIndexError(f"{path} 的 plugin.json.notes 必须是字符串")
    return {
        "id": plugin_id,
        "name": name.strip(),
        "version": version,
        "apiVersion": api_version,
        "minAppVersion": min_app_version,
        "notes": notes,
    }


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _generated_at() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


def _load_release_status(
    path: Path,
    selected_versions: dict[str, set[str]],
    *,
    optional: bool,
) -> dict[str, dict]:
    if not path.exists() and optional:
        return {}
    if not path.is_file():
        raise BuildPluginIndexError(f"状态文件不存在或不是普通文件: {path}")
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError) as exc:
        raise BuildPluginIndexError(
            f"无法读取插件状态文件（{type(exc).__name__}）"
        ) from None
    if not isinstance(document, dict):
        raise BuildPluginIndexError("插件状态文件必须是 JSON 对象")

    statuses: dict[str, dict] = {}
    for plugin_id, raw in document.items():
        if plugin_id not in selected_versions:
            raise BuildPluginIndexError(f"插件状态文件包含未选中的插件 id: {plugin_id}")
        if not isinstance(raw, dict):
            raise BuildPluginIndexError(f"插件状态 {plugin_id} 必须是对象")
        status = raw.get("status")
        if not isinstance(status, str) or status not in {"released", "paused"}:
            raise BuildPluginIndexError(
                f"插件状态 {plugin_id}.status 只能是 released 或 paused"
            )
        note = raw.get("note")
        if "note" in raw and (not isinstance(note, str) or not note.strip()):
            raise BuildPluginIndexError(f"插件状态 {plugin_id}.note 必须是非空字符串")
        text_value = raw.get("text")
        if "text" in raw and (not isinstance(text_value, str) or not text_value.strip()):
            raise BuildPluginIndexError(f"插件状态 {plugin_id}.text 必须是非空字符串")
        version_meta = raw.get("versions", {})
        if not isinstance(version_meta, dict):
            raise BuildPluginIndexError(f"插件状态 {plugin_id}.versions 必须是对象")
        checked_versions: dict[str, dict] = {}
        for version, item in version_meta.items():
            if version not in selected_versions[plugin_id]:
                raise BuildPluginIndexError(
                    f"插件状态 {plugin_id}.versions 包含未选中的版本: {version}"
                )
            if not isinstance(item, dict):
                raise BuildPluginIndexError(
                    f"插件状态 {plugin_id}.versions.{version} 必须是对象"
                )
            unknown = sorted(set(item) - {"channel", "yanked", "note"})
            if unknown:
                raise BuildPluginIndexError(
                    f"插件状态 {plugin_id}.versions.{version} 含未知字段: {unknown}"
                )
            channel = item.get("channel", "stable")
            if channel not in {"stable", "canary"}:
                raise BuildPluginIndexError(
                    f"插件状态 {plugin_id}.versions.{version}.channel 只能是 stable 或 canary"
                )
            yanked = item.get("yanked", False)
            if not isinstance(yanked, bool):
                raise BuildPluginIndexError(
                    f"插件状态 {plugin_id}.versions.{version}.yanked 必须是布尔值"
                )
            version_note = item.get("note")
            if "note" in item and (
                not isinstance(version_note, str) or not version_note.strip()
            ):
                raise BuildPluginIndexError(
                    f"插件状态 {plugin_id}.versions.{version}.note 必须是非空字符串"
                )
            checked_versions[version] = {
                "channel": channel,
                "yanked": yanked,
                "note": version_note.strip() if isinstance(version_note, str) else None,
            }
        statuses[plugin_id] = {
            "status": status,
            "note": note.strip() if isinstance(note, str) else None,
            "text": text_value.strip() if isinstance(text_value, str) else None,
            "versions": checked_versions,
        }
    return statuses


def _version_record(
    manifest: dict,
    archive: Path,
    asset_base: str,
    meta: dict | None,
) -> dict:
    """由 zip 清单生成一条历史版本记录。"""
    record = {
        "version": manifest["version"],
        "apiVersion": manifest["apiVersion"],
        "minAppVersion": manifest["minAppVersion"],
        "url": asset_base + "/" + urllib.parse.quote(archive.name, safe=""),
        "sha256": _sha256(archive),
        "size": archive.stat().st_size,
    }
    if manifest["notes"] is not None:
        record["notes"] = manifest["notes"]
    meta = meta or {}
    if meta.get("channel") == "canary":
        record["channel"] = "canary"
    if meta.get("yanked"):
        record["yanked"] = True
        if meta.get("note") is not None:
            record["yankedReason"] = meta["note"]
    return record


def _version_key(value: str) -> tuple[int, int, int]:
    parts = value.split(".")
    return int(parts[0]), int(parts[1]), int(parts[2])


def build_plugin_index(
    directory: str | Path,
    base_url: str,
    output: str | Path | None = None,
    status_file: str | Path | None = None,
) -> Path:
    """扫描 zip 包、按 id 聚合全部版本并写入带历史版本的 JSON 索引。

    每个插件保留所有可用版本，按版本号降序排列；顶层字段取自最新的稳定、
    未撤回版本，供默认安装使用。旧版客户端读顶层字段仍可工作。
    """
    root = Path(directory)
    if not root.is_dir():
        raise BuildPluginIndexError(f"插件目录不存在: {root}")
    try:
        parsed_base = urllib.parse.urlsplit(base_url)
    except (TypeError, ValueError):
        raise BuildPluginIndexError("--base-url 必须是 HTTPS 资产基地址") from None
    if parsed_base.scheme != "https" or not parsed_base.hostname or parsed_base.query or parsed_base.fragment:
        raise BuildPluginIndexError("--base-url 必须是 HTTPS 资产基地址，且不能带查询或片段")

    collected: dict[str, list[tuple[dict, Path]]] = {}
    seen_versions: set[tuple[str, str]] = set()
    for archive in sorted(root.glob("*.zip"), key=lambda item: item.name):
        if is_link(archive):
            raise BuildPluginIndexError(f"插件包不能是链接: {archive}")
        manifest = _validated_manifest(archive)
        identity = (manifest["id"], manifest["version"])
        if identity in seen_versions:
            raise BuildPluginIndexError(
                f"插件 {manifest['id']} 存在重复版本 {manifest['version']}"
            )
        seen_versions.add(identity)
        collected.setdefault(manifest["id"], []).append((manifest, archive))

    status_path = Path(status_file) if status_file is not None else root / "release-status.json"
    statuses = _load_release_status(
        status_path,
        {
            plugin_id: {manifest["version"] for manifest, _ in entries}
            for plugin_id, entries in collected.items()
        },
        optional=status_file is None,
    )
    asset_base = base_url.rstrip("/")
    plugins = []
    for plugin_id in sorted(collected):
        entries = collected[plugin_id]
        version_meta = statuses.get(plugin_id, {}).get("versions", {})
        entries.sort(key=lambda item: _version_key(item[0]["version"]), reverse=True)
        versions = [
            _version_record(manifest, archive, asset_base, version_meta.get(manifest["version"]))
            for manifest, archive in entries
        ]
        top = next(
            (
                item
                for item in versions
                if item.get("channel") != "canary" and not item.get("yanked")
            ),
            None,
        )
        if top is None:
            raise BuildPluginIndexError(
                f"插件 {plugin_id} 没有可推荐的稳定版本（全部为预发布或已撤回）"
            )
        record = {
            "id": plugin_id,
            "name": entries[0][0]["name"],
            "status": statuses.get(plugin_id, {}).get("status", "released"),
            **top,
            "versions": versions,
        }
        status_note = statuses.get(plugin_id, {}).get("note")
        if status_note is not None:
            record["statusNote"] = status_note
        status_text = statuses.get(plugin_id, {}).get("text")
        if status_text is not None:
            record["statusText"] = status_text
        plugins.append(record)

    document = {
        "schema": 1,
        "generatedAt": _generated_at(),
        "keyId": PLUGIN_KEY_ID,
        "plugins": plugins,
    }
    target = Path(output) if output is not None else root / "plugins.json"
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            json.dumps(document, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    except OSError as exc:
        raise BuildPluginIndexError(f"无法写入插件索引（{type(exc).__name__}）") from None
    return target


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="build-plugin-index")
    parser.add_argument(
        "--dir",
        type=Path,
        default=REPO_ROOT / "local" / "plugin-packages",
        help="插件 zip 目录",
    )
    parser.add_argument("--base-url", required=True, help="Release 下载资产基地址（HTTPS）")
    parser.add_argument("--out", help="输出 JSON 路径，默认 <dir>/plugins.json")
    parser.add_argument(
        "--status-file",
        type=Path,
        help="发布状态 JSON，默认读取 <dir>/release-status.json（若存在）",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    try:
        target = build_plugin_index(args.dir, args.base_url, args.out, args.status_file)
    except BuildPluginIndexError as exc:
        parser.error(str(exc))
    print(target)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
