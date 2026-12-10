"""生成构建签名用的 Ed25519 密钥对。

私钥默认写到仓库根 ``local/keys/``(该目录已被 Git 忽略),公钥打印后由人粘进
``core/identity.py`` 随应用发布。复刻或轮换密钥时各自跑一遍本脚本,替换公钥即可。
"""

from __future__ import annotations

import argparse
import base64
import contextlib
import hashlib
import os
import sys
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

#: 发布树根;私钥不得写进这里,否则会被发布检查拦下或误提交。
PUBLISH_ROOT = Path(__file__).resolve().parents[1]
#: 仓库根;默认私钥位置以它为基准。
REPO_ROOT = PUBLISH_ROOT.parent
#: 默认私钥路径(已被 ``/local/`` 规则忽略)。
DEFAULT_OUT = REPO_ROOT / "local" / "keys" / "liovault-build-signing-ed25519.pem"

#: 指纹前缀,与 ``core/identity.py`` 的 ``KEY_ID`` 保持一致。
KEY_ID_PREFIX = "ed25519:"


def key_id(public_raw: bytes) -> str:
    """计算公钥指纹。

    Args:
        public_raw: Ed25519 公钥原始 32 字节。

    Returns:
        str: ``ed25519:`` 加 SHA-256 十六进制前 16 位。

    复杂度:
        时间 O(32),空间 O(1)。
    """
    return KEY_ID_PREFIX + hashlib.sha256(public_raw).hexdigest()[:16]


def inside_publish_tree(target: Path) -> bool:
    """判断路径是否落在发布树内。

    Args:
        target: 已解析为绝对路径的目标。

    Returns:
        bool: 目标等于发布树根或位于其下时为 ``True``。

    复杂度:
        时间 O(路径层数),空间 O(路径层数)。
    """
    return target == PUBLISH_ROOT or PUBLISH_ROOT in target.parents


def generate(out: Path, force: bool) -> int:
    """生成密钥对并写盘。

    Args:
        out: 私钥输出路径。
        force: 目标已存在时是否覆盖。

    Returns:
        int: 成功为 0,拒绝写发布树或目标已存在为 1。

    复杂度:
        时间 O(1)(只做一次密钥生成与写盘),空间 O(1)。
    """
    target = out.resolve()
    if inside_publish_tree(target):
        print(f"拒绝写入发布树: {target}", file=sys.stderr)
        return 1
    if target.exists() and not force:
        print(f"已存在 {target};加 --force 才会覆盖", file=sys.stderr)
        return 1

    private_key = Ed25519PrivateKey.generate()
    pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(pem)
    # Windows 的 chmod 只影响只读位;真正的保护靠目录不在 Git 内。
    with contextlib.suppress(OSError):
        os.chmod(target, 0o600)

    public_raw = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    print(f"私钥: {target}")
    print(f"公钥: {base64.b64encode(public_raw).decode('ascii')}")
    print(f"指纹: {key_id(public_raw)}")
    print("把公钥与指纹写进 core/identity.py。")
    return 0


def main(argv: list[str] | None = None) -> int:
    """解析参数并生成密钥。

    Args:
        argv: 命令行参数;``None`` 表示取 ``sys.argv``。

    Returns:
        int: :func:`generate` 的退出码。
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--out",
        default=str(DEFAULT_OUT),
        help="私钥输出路径(默认仓库根 local/keys/)",
    )
    parser.add_argument("--force", action="store_true", help="覆盖已存在的私钥")
    args = parser.parse_args(argv)
    reconfigure_out = getattr(sys.stdout, "reconfigure", None)
    reconfigure_err = getattr(sys.stderr, "reconfigure", None)
    if reconfigure_out is not None:
        reconfigure_out(encoding="utf-8")
    if reconfigure_err is not None:
        reconfigure_err(encoding="utf-8")
    return generate(Path(args.out), args.force)


if __name__ == "__main__":
    raise SystemExit(main())
