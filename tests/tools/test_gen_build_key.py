"""``tools/gen_build_key.py`` 的用例:生成、拒绝覆盖、发布树护栏与指纹稳定。"""

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from tools.gen_build_key import PUBLISH_ROOT, generate, inside_publish_tree, key_id


def test_generate_writes_pkcs8_key(tmp_path):
    """默认生成 PKCS8 私钥,公钥为 32 字节 Ed25519。"""
    target = tmp_path / "k.pem"
    assert generate(target, force=False) == 0
    pem = target.read_bytes()
    assert pem.startswith(b"-----BEGIN PRIVATE KEY-----")
    loaded = serialization.load_pem_private_key(pem, password=None)
    assert isinstance(loaded, Ed25519PrivateKey)
    raw = loaded.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    assert len(raw) == 32


def test_generate_refuses_existing_key(tmp_path):
    """目标已存在且未加 ``--force`` 时返回 1,原文件字节不变。"""
    target = tmp_path / "k.pem"
    assert generate(target, force=False) == 0
    before = target.read_bytes()
    assert generate(target, force=False) == 1
    assert target.read_bytes() == before


def test_publish_tree_guard():
    """发布树内的路径一律判为不可写,仓库外的正常路径放行。"""
    assert inside_publish_tree((PUBLISH_ROOT / "nested" / "k.pem").resolve())
    assert inside_publish_tree(PUBLISH_ROOT.resolve())
    assert not inside_publish_tree((PUBLISH_ROOT.parent / "local" / "k.pem").resolve())


def test_key_id_is_stable():
    """指纹格式固定,便于日志与轮换时比对。"""
    raw = bytes(range(32))
    assert key_id(raw).startswith("ed25519:")
    assert len(key_id(raw)) == len("ed25519:") + 16
