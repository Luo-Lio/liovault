"""构建程序更新包、更新清单与 Ed25519 签名。

发布流程固定为:

1. 先把 ``core/version.py`` 的 ``APP_VERSION`` 改成要发布的版本;
2. 生成源码 zip(默认)与可选的冻结 exe;
3. 写入 ``liovault-update.json`` 并用构建私钥签名;
4. 把目录里的文件作为同一个 GitHub Release 的资产上传。

私钥默认在仓库根 ``local/keys/liovault-build-signing-ed25519.pem``,不得复制进
发布树。签名用的公钥必须与 ``core/identity.py`` 内置公钥一致,否则客户端会按
``keyId`` 拒绝这次发布。
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import shutil
import sys
import zipfile
from collections.abc import Iterable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

#: 发布树根;源码包以它为根。
PUBLISH_ROOT = Path(__file__).resolve().parents[1]
#: 仓库根;默认私钥与发布产物目录以它为基准。
REPO_ROOT = PUBLISH_ROOT.parent
#: 默认构建私钥。
DEFAULT_KEY = REPO_ROOT / "local" / "keys" / "liovault-build-signing-ed25519.pem"
#: 默认产物根;每次发布写到 ``<out>/<version>/``。
DEFAULT_OUT = REPO_ROOT / "local" / "updates"

#: 源码包必须包含的文件(相对源码根),与安装端校验保持一致。
REQUIRED_SOURCE_FILES = (
    "collector/cli.py",
    "core/version.py",
    "viewer/index.html",
    "games/index.json",
)

#: 不进入源码包的目录名(任意层级)。``data``/``local`` 是运行期库与
#: 维护资料,按约定放在发布树外;这里再挡一层,避免误把游戏素材打进 GitHub。
SKIP_DIRS = frozenset({
    "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache",
    ".openchamber", ".playwright-mcp", ".pytest-deps", ".workbuddy",
    ".git", ".venv", "venv", "node_modules", "dist", "build", "data", "local",
})

#: 单个源码文件上限。程序源码与界面图都远小于这个值;超过时按疑似游戏
#: 素材拒绝打包,避免把整库视频或资源包带进 GitHub Release。
MAX_SOURCE_FILE_BYTES = 32 * 1024 * 1024

#: 不进入源码包的文件后缀。
SKIP_SUFFIXES = frozenset({".pyc", ".pyo"})

#: 一旦出现在发布树里就拒绝打包的凭据文件名/后缀。
FORBIDDEN_NAMES = frozenset({".env", "auth.json", ".e10-cred.json"})
FORBIDDEN_SUFFIXES = frozenset({".pem", ".key", ".p12", ".pfx"})

#: 固定 zip 时间戳,让同一份源码重复打包得到相同字节。
_ZIP_DATE = (2020, 1, 1, 0, 0, 0)


class BuildError(RuntimeError):
    """打包或签名前置条件不满足。"""


def sha256_file(path: Path) -> str:
    """计算文件 SHA-256。

    Args:
        path: 文件路径。

    Returns:
        str: 64 位小写十六进制摘要。

    复杂度:
        时间 O(文件大小),空间 O(1)。
    """
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        while True:
            chunk = stream.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _walk_source_tree(root: Path, prefix: Path) -> list[tuple[Path, Path]]:
    """遍历一棵源码树,返回 ``(本机路径, 带前缀的相对路径)``。

    Args:
        root: 源码树根。
        prefix: 相对路径前缀;根目录文件传 ``Path()``,额外目录传
            ``Path("vendor")`` 这类单段前缀。

    Returns:
        list[tuple[Path, Path]]: 文件路径与相对路径。

    Raises:
        BuildError: 根不存在、遇到符号链接、凭据文件或超大文件。

    复杂度:
        时间 O(文件数),空间 O(文件数)。
    """
    root = root.resolve()
    if not root.is_dir():
        raise BuildError(f"源码根不存在: {root}")
    result: list[tuple[Path, Path]] = []
    for current, dirs, names in os.walk(root, followlinks=False):
        current_path = Path(current)
        for directory in list(dirs):
            candidate = current_path / directory
            relative = prefix / candidate.relative_to(root)
            if directory in SKIP_DIRS:
                dirs.remove(directory)
                continue
            if candidate.is_symlink():
                raise BuildError(f"源码树含符号链接,拒绝打包: {relative}")
        for name in names:
            path = current_path / name
            relative = prefix / path.relative_to(root)
            if path.is_symlink():
                raise BuildError(f"源码树含符号链接,拒绝打包: {relative}")
            lower = name.lower()
            if lower in FORBIDDEN_NAMES or lower.startswith("credentials"):
                raise BuildError(f"源码树含凭据文件,拒绝打包: {relative}")
            if path.suffix.lower() in FORBIDDEN_SUFFIXES:
                raise BuildError(f"源码树含私钥/证书文件,拒绝打包: {relative}")
            if path.suffix.lower() in SKIP_SUFFIXES:
                continue
            try:
                size = path.stat().st_size
            except OSError as exc:
                raise BuildError(f"读不到源码文件 {relative}: {exc}") from exc
            if size > MAX_SOURCE_FILE_BYTES:
                raise BuildError(
                    f"源码树含超大文件,疑似游戏素材,拒绝打包: {relative} "
                    f"({size} 字节;上限 {MAX_SOURCE_FILE_BYTES})"
                )
            result.append((path, relative))
    return result


def source_files(
    root: Path, *, extra_roots: Iterable[tuple[Path, str]] = ()
) -> list[tuple[Path, Path]]:
    """列出要打进源码包的文件,并拒绝凭据与符号链接。

    Args:
        root: 源码树根(通常是 ``LioVault/``)。
        extra_roots: 额外的 ``(目录, 包内前缀)`` 对;目录不存在时跳过。

    Returns:
        list[tuple[Path, Path]]: ``(本机路径, 相对路径)``,按相对路径排序。

    Raises:
        BuildError: 源码根不存在、包内路径重复、遇到符号链接或凭据文件。

    复杂度:
        时间 O(文件数),空间 O(文件数)。
    """
    result = _walk_source_tree(Path(root), Path())
    seen = {relative.as_posix() for _path, relative in result}
    for extra_root, prefix in extra_roots:
        extra_root = Path(extra_root)
        if not extra_root.is_dir():
            continue
        for path, relative in _walk_source_tree(extra_root, Path(prefix)):
            name = relative.as_posix()
            if name in seen:
                raise BuildError(f"源码包路径重复: {name}")
            seen.add(name)
            result.append((path, relative))
    result.sort(key=lambda item: item[1].as_posix())
    return result


def build_source_zip(
    root: Path,
    output: Path,
    *,
    vendor_root: Path | None = None,
    require_vendor: bool = False,
) -> Path:
    """把源码树打包成 zip,根目录布局与安装目录一致。

    仓库根的 ``vendor/`` 默认一并打进 zip 根的 ``vendor/``,让源码安装也带
    Spine 与 Live2D 运行时;源码树没有同级 ``vendor/`` 时跳过。

    Args:
        root: 源码树根。
        output: 输出 zip 路径。
        vendor_root: 第三方运行时目录;``None`` 时取 ``root`` 同级的 ``vendor/``。
        require_vendor: 缺少 ``vendor/`` 时直接失败;发布构建应带上。

    Returns:
        Path: 写好的 zip 路径。

    Raises:
        BuildError: 缺少必需文件、缺少要求的 ``vendor/`` 或写盘失败。

    复杂度:
        时间 O(源码总字节数),空间 O(1)(流式写入)。
    """
    root = Path(root).resolve()
    vendor_dir = (
        Path(vendor_root).resolve()
        if vendor_root is not None
        else root.parent / "vendor"
    )
    extra_roots: list[tuple[Path, str]] = []
    if vendor_dir.is_dir():
        extra_roots.append((vendor_dir, "vendor"))
    elif require_vendor:
        raise BuildError(
            f"缺少第三方运行时目录 {vendor_dir};"
            "先运行 tools/vendor_live2d.py 并放入官方 Spine 运行时"
        )
    files = [
        (path, relative)
        for path, relative in source_files(root, extra_roots=extra_roots)
        if path.resolve() not in {output.resolve(), output.with_name(output.name + ".part").resolve()}
    ]
    names = {relative.as_posix() for _path, relative in files}
    missing = [name for name in REQUIRED_SOURCE_FILES if name not in names]
    if missing:
        raise BuildError(f"源码树缺少必需文件: {', '.join(missing)}")

    output.parent.mkdir(parents=True, exist_ok=True)
    partial = output.with_name(output.name + ".part")
    try:
        with zipfile.ZipFile(
            partial, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9
        ) as archive:
            for path, relative in files:
                name = relative.as_posix()
                info = zipfile.ZipInfo(name, date_time=_ZIP_DATE)
                info.compress_type = zipfile.ZIP_DEFLATED
                info.external_attr = (0o100644 & 0xFFFF) << 16
                if not name.isascii():
                    info.flag_bits |= 0x800
                with open(path, "rb") as source, archive.open(info, "w") as target:
                    while True:
                        chunk = source.read(1024 * 1024)
                        if not chunk:
                            break
                        target.write(chunk)
        os.replace(partial, output)
    except (OSError, zipfile.BadZipFile) as exc:
        partial.unlink(missing_ok=True)
        raise BuildError(f"写源码包失败: {exc}") from exc
    return output


def load_private_key(path: Path):
    """读取 Ed25519 私钥 PEM。

    Args:
        path: 私钥路径。

    Returns:
        Ed25519PrivateKey: 已加载的私钥。

    Raises:
        BuildError: 文件不存在、不是 Ed25519 或 PEM 无法解析。

    复杂度:
        时间 O(1),空间 O(1)。
    """
    try:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    except ImportError as exc:  # pragma: no cover - 正常安装时可用
        raise BuildError("缺少 cryptography,无法签名更新清单") from exc

    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise BuildError(f"读不到构建私钥 {path}: {exc}") from exc
    try:
        key = serialization.load_pem_private_key(raw, password=None)
    except (ValueError, TypeError) as exc:
        raise BuildError(f"构建私钥无法解析: {exc}") from exc
    if not isinstance(key, Ed25519PrivateKey):
        raise BuildError("构建私钥不是 Ed25519")
    return key


def key_id(public_raw: bytes) -> str:
    """按项目约定计算公钥指纹。

    Args:
        public_raw: Ed25519 公钥原始 32 字节。

    Returns:
        str: ``ed25519:`` 加 SHA-256 十六进制前 16 位。

    复杂度:
        时间 O(1),空间 O(1)。
    """
    return "ed25519:" + hashlib.sha256(public_raw).hexdigest()[:16]


def sign_manifest(raw: bytes, private_key) -> str:
    """给清单原始字节签名。

    Args:
        raw: ``liovault-update.json`` 的最终字节。
        private_key: Ed25519 私钥。

    Returns:
        str: base64 编码的 64 字节签名。

    复杂度:
        时间 O(清单大小),空间 O(1)。
    """
    return base64.b64encode(private_key.sign(raw)).decode("ascii")


def build_manifest(
    *,
    version: str,
    notes: str,
    published_at: str,
    destructive: bool,
    min_version: str,
    key_id_value: str,
    assets: dict[str, dict[str, Any]],
) -> bytes:
    """序列化更新清单。

    Args:
        version: 归一后的版本号。
        notes: 发布说明纯文本。
        published_at: ISO 发布时间;空串表示不写。
        destructive: 是否破坏性更新。
        min_version: 最低可升级版本;空串表示不限制。
        key_id_value: 签名公钥指纹。
        assets: ``source``/``frozen`` 到资产描述的映射。

    Returns:
        bytes: UTF-8 JSON 字节,签名对象就是这些字节。

    复杂度:
        时间/空间 O(清单大小)。
    """
    doc: dict[str, Any] = {
        "schema": 1,
        "version": version,
        "notes": notes,
        "publishedAt": published_at,
        "destructive": bool(destructive),
        "minVersion": min_version,
        "keyId": key_id_value,
        "assets": assets,
    }
    return (json.dumps(doc, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def asset_entry(path: Path) -> dict[str, Any]:
    """按清单格式描述一个程序包资产。

    Args:
        path: 资产文件路径。

    Returns:
        dict: ``name``/``sha256``/``size``。

    复杂度:
        时间 O(文件大小),空间 O(1)。
    """
    return {
        "name": path.name,
        "sha256": sha256_file(path),
        "size": path.stat().st_size,
    }


def prepare_output(out: Path, force: bool) -> None:
    """准备输出目录;非空且未加 ``--force`` 时拒绝覆盖。

    Args:
        out: 输出目录。
        force: 是否允许覆盖已有文件。

    Returns:
        None

    Raises:
        BuildError: 目录非空且未允许覆盖。

    复杂度:
        时间 O(目录项数),空间 O(1)。
    """
    if out.exists():
        if not out.is_dir():
            raise BuildError(f"输出路径不是目录: {out}")
        if any(out.iterdir()) and not force:
            raise BuildError(f"输出目录非空,加 --force 才会覆盖: {out}")
    out.mkdir(parents=True, exist_ok=True)


def build_onedir_zip(folder: Path, output: Path) -> Path:
    """把 onedir 程序文件夹打成 zip,文件夹内容直接位于 zip 根。

    Args:
        folder: PyInstaller onedir 产物文件夹,根目录恰好含一个 exe。
        output: 输出 zip 路径。

    Returns:
        Path: 写好的 zip 路径。

    Raises:
        BuildError: 文件夹缺少唯一 exe、含符号链接或写盘失败。

    复杂度:
        时间 O(文件夹总字节数),空间 O(1)(流式写入)。
    """
    folder = folder.resolve()
    exes = sorted(p for p in folder.iterdir() if p.is_file() and p.suffix.lower() == ".exe")
    if len(exes) != 1:
        raise BuildError(f"onedir 文件夹根目录必须恰好含一个 exe,实际 {len(exes)} 个: {folder}")
    files: list[tuple[Path, Path]] = []
    for current, dirs, names in os.walk(folder, followlinks=False):
        current_path = Path(current)
        for directory in dirs:
            if (current_path / directory).is_symlink():
                raise BuildError(f"onedir 文件夹不能含符号链接: {current_path / directory}")
        for name in names:
            path = current_path / name
            if path.is_symlink():
                raise BuildError(f"onedir 文件夹不能含符号链接: {path}")
            files.append((path, path.relative_to(folder)))
    files.sort(key=lambda item: item[1].as_posix())
    output.parent.mkdir(parents=True, exist_ok=True)
    partial = output.with_name(output.name + ".part")
    try:
        with zipfile.ZipFile(
            partial, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9
        ) as archive:
            for path, relative in files:
                name = relative.as_posix()
                info = zipfile.ZipInfo(name, date_time=_ZIP_DATE)
                info.compress_type = zipfile.ZIP_DEFLATED
                info.external_attr = (0o100644 & 0xFFFF) << 16
                if not name.isascii():
                    info.flag_bits |= 0x800
                with open(path, "rb") as source, archive.open(info, "w") as target:
                    while True:
                        chunk = source.read(1024 * 1024)
                        if not chunk:
                            break
                        target.write(chunk)
        os.replace(partial, output)
    except (OSError, zipfile.BadZipFile) as exc:
        partial.unlink(missing_ok=True)
        raise BuildError(f"写 onedir 程序包失败: {exc}") from exc
    return output


def build(
    *,
    version: str,
    notes: str,
    published_at: str,
    destructive: bool,
    min_version: str,
    private_key,
    out: Path,
    exe: Path | None,
    source_root: Path = PUBLISH_ROOT,
    with_source: bool = True,
    require_vendor: bool = False,
    force: bool = False,
) -> dict[str, Any]:
    """生成资产、清单与签名,返回可打印的摘要。

    Args:
        version: 发布版本(需与源码 ``APP_VERSION`` 一致,由调用方校验)。
        notes: 发布说明。
        published_at: ISO 发布时间。
        destructive: 是否破坏性更新。
        min_version: 最低可升级版本。
        private_key: Ed25519 私钥。
        out: 输出目录。
        exe: 可选的冻结 exe;``None`` 表示不发布 frozen 资产。
        source_root: 源码树根。
        with_source: 是否生成源码包。
        require_vendor: 源码包必须带同级 ``vendor/``;发布构建应带上。
        force: 是否覆盖已有输出。

    Returns:
        dict: ``out``/``version``/``assets``/``manifest``/``signature``。

    Raises:
        BuildError: 没有资产、exe 不存在、缺少要求的 ``vendor/``、版本或签名
        不满足发布条件。

    复杂度:
        时间 O(源码 + 程序包总字节数),空间 O(1)(流式处理)。
    """
    if not with_source and exe is None:
        raise BuildError("至少要发布源码包或 exe 其中一种资产")
    prepare_output(out, force)

    assets: dict[str, dict[str, Any]] = {}
    written: list[Path] = []
    if with_source:
        source_zip = out / f"liovault-{version}-source.zip"
        build_source_zip(source_root, source_zip, require_vendor=require_vendor)
        assets["source"] = asset_entry(source_zip)
        written.append(source_zip)
    if exe is not None:
        exe = exe.resolve()
        if exe.is_dir():
            # onedir 文件夹:打成 zip 作为 frozen 资产,客户端解压后整目录替换。
            frozen = build_onedir_zip(exe, out / f"liovault-{version}.zip")
        elif exe.is_file():
            with open(exe, "rb") as stream:
                if stream.read(2) != b"MZ":
                    raise BuildError(f"不是有效的 Windows 程序: {exe}")
            frozen = out / f"liovault-{version}.exe"
            if frozen.resolve() != exe:
                shutil.copyfile(exe, frozen)
        else:
            raise BuildError(f"找不到要发布的 exe 或程序文件夹: {exe}")
        assets["frozen"] = asset_entry(frozen)
        written.append(frozen)

    public_raw = private_key.public_key().public_bytes_raw()
    manifest_raw = build_manifest(
        version=version,
        notes=notes,
        published_at=published_at,
        destructive=destructive,
        min_version=min_version,
        key_id_value=key_id(public_raw),
        assets=assets,
    )
    manifest_path = out / "liovault-update.json"
    signature_path = out / "liovault-update.json.sig"
    manifest_path.write_bytes(manifest_raw)
    signature_path.write_text(sign_manifest(manifest_raw, private_key) + "\n", encoding="ascii")
    written += [manifest_path, signature_path]

    return {
        "out": out,
        "version": version,
        "assets": assets,
        "manifest": manifest_path,
        "signature": signature_path,
        "files": written,
    }


def _read_notes(args: argparse.Namespace) -> str:
    """从命令行参数读取发布说明。"""
    if args.notes and args.notes_file:
        raise BuildError("--notes 与 --notes-file 只能给一个")
    if args.notes_file:
        try:
            return Path(args.notes_file).read_text(encoding="utf-8")
        except OSError as exc:
            raise BuildError(f"读不到发布说明 {args.notes_file}: {exc}") from exc
    return args.notes or ""


def _print_summary(result: dict[str, Any]) -> None:
    """打印发布产物摘要与上传提示。"""
    print(f"输出目录: {result['out']}")
    print("资产:")
    for kind, asset in result["assets"].items():
        print(f"  {kind}: {asset['name']}  {asset['size']} 字节  sha256={asset['sha256']}")
    print(f"清单: {result['manifest'].name}")
    print(f"签名: {result['signature'].name}")
    names = " ".join(path.name for path in result["files"])
    print("上传:")
    print(f"  gh release create v{result['version']} {names}")


def main(argv: Iterable[str] | None = None) -> int:
    """解析命令行参数并生成发布产物。

    Args:
        argv: 参数序列;``None`` 表示取 ``sys.argv``。

    Returns:
        int: 成功为 0,前置条件不满足为 1。

    复杂度:
        时间由源码打包与哈希计算决定。
    """
    reconfigure_out = getattr(sys.stdout, "reconfigure", None)
    reconfigure_err = getattr(sys.stderr, "reconfigure", None)
    if reconfigure_out is not None:
        reconfigure_out(encoding="utf-8")
    if reconfigure_err is not None:
        reconfigure_err(encoding="utf-8")

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", required=True, help="发布版本,必须与 core/version.py 的 APP_VERSION 一致")
    parser.add_argument("--notes", default="", help="发布说明(纯文本,支持换行)")
    parser.add_argument("--notes-file", default="", help="从 UTF-8 文件读取发布说明")
    parser.add_argument("--published-at", default="", help="ISO 发布时间;缺省取当前 UTC 时间")
    parser.add_argument("--destructive", action="store_true", help="标记为破坏性更新")
    parser.add_argument("--min-version", default="", help="允许升级的最低当前版本")
    parser.add_argument("--exe", default="", help="要一并发布的冻结程序路径(onefile exe 文件,或 onedir 程序文件夹,后者打成 zip)")
    parser.add_argument("--no-source", action="store_true", help="不生成源码包")
    parser.add_argument("--key", default=str(DEFAULT_KEY), help="Ed25519 构建私钥路径")
    parser.add_argument("--out", default="", help="输出目录;缺省为 local/updates/<version>")
    parser.add_argument(
        "--require-vendor",
        action="store_true",
        help="源码包缺少同级 vendor/ 时直接失败;发布构建应带上",
    )
    parser.add_argument("--force", action="store_true", help="允许覆盖非空输出目录")
    args = parser.parse_args(list(argv) if argv is not None else None)

    try:
        sys.path.insert(0, str(PUBLISH_ROOT))
        from core import identity
        from core.version import APP_VERSION, normalize_version

        version = normalize_version(args.version)
        if version != APP_VERSION:
            raise BuildError(
                f"发布版本 {version} 与源码 APP_VERSION={APP_VERSION} 不一致;"
                "先把 core/version.py 的版本改成要发布的版本"
            )
        private_key = load_private_key(Path(args.key))
        expected = key_id(private_key.public_key().public_bytes_raw())
        if expected != identity.KEY_ID:
            raise BuildError(
                f"构建私钥指纹 {expected} 与内置公钥 {identity.KEY_ID} 不一致;"
                "换回对应私钥,或同步更新 core/identity.py"
            )
        out = Path(args.out) if args.out else DEFAULT_OUT / version
        exe = Path(args.exe) if args.exe else None
        result = build(
            version=version,
            notes=_read_notes(args),
            published_at=args.published_at or datetime.now(timezone.utc).isoformat(),
            destructive=args.destructive,
            min_version=normalize_version(args.min_version),
            private_key=private_key,
            out=out,
            exe=exe,
            with_source=not args.no_source,
            require_vendor=args.require_vendor,
            force=args.force,
        )
        _print_summary(result)
        return 0
    except BuildError as exc:
        print(f"打包失败: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
