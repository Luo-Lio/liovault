"""跨端访问凭证:访问密码、设备配对码与设备令牌。

职责与边界:

- 凭证落在平台用户数据目录的 ``auth.json``(与 ``settings.json`` 同级),
  不进库、不进发布树;
- **密码**用 :func:`hashlib.scrypt` 加随机盐存储,只保存参数与摘要;
- **会话**是登录成功后签发的一次性随机令牌,只存内存,默认 12 小时;
- **设备令牌**由面板的一次性配对码换取,只保存 SHA-256 摘要;设备记录可
  逐个撤销,撤销立即生效;
- 配对码只在内存里保存 10 分钟,单次使用,错误尝试按来源地址限速;
- 没有任何凭证时局域网请求一律 401;本机回环不经过本模块(由服务端直接放行)。

设计取舍:

- 不做 HTTPS(家用局域网明文 HTTP)。令牌在局域网内可被同网嗅探,所以
  设备令牌必须能随时撤销;这是本模块提供撤销与单次配对码的原因。
- 不做权限分级:认证设备与回环本机权限完全相同。
- 文件损坏时**显式报错**,不静默重建:不能让损坏的凭证文件悄悄把已配对
  设备全部清空。
"""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import json
import os
import secrets
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from core.fsutil import atomic_write_json

#: 凭证文件 schema 版本。
SCHEMA = 1

#: 凭证文件名(与 settings.json 同目录)。
AUTH_NAME = "auth.json"

#: 认证 cookie 名前缀;实际名称会再加监听端口,避免同机多实例互相覆盖。
COOKIE_PREFIX = "liovault_auth"

#: 密码会话有效期(秒):12 小时。
SESSION_TTL = 12 * 60 * 60

#: 设备令牌 cookie 有效期(秒):365 天。
DEVICE_TTL = 365 * 24 * 60 * 60

#: 配对码有效期(秒):10 分钟。
PAIRING_TTL = 10 * 60

#: 配对码字符数(不含分组连字符)。
PAIRING_CODE_LEN = 8

#: 配对码字母表:去掉 I/O/0/1 这类易混字符。
PAIRING_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"

#: 密码长度范围。
MIN_PASSWORD_LEN = 6
MAX_PASSWORD_LEN = 200

#: 设备显示名最大长度。
MAX_DEVICE_NAME = 80

#: 登录失败限速:窗口内最多 10 次,超过锁 15 分钟。
LOGIN_MAX_ATTEMPTS = 10
LOGIN_WINDOW = 5 * 60
LOGIN_LOCK = 15 * 60

#: 配对码兑换失败限速(与登录同口径)。
REDEEM_MAX_ATTEMPTS = 10

#: 设备最近使用时间的落盘节流(秒):每个请求都写盘没有意义。
LAST_USED_WRITE_INTERVAL = 60

#: 设备令牌前缀,便于日志与人工识别。
TOKEN_PREFIX = "lvd_"

#: scrypt 参数(内存约 16 MiB,单次校验毫秒级)。
SCRYPT_N = 2 ** 14
SCRYPT_R = 8
SCRYPT_P = 1
SCRYPT_DKLEN = 32
SALT_BYTES = 16


class AuthError(RuntimeError):
    """凭证操作失败;``status`` 是建议的 HTTP 状态码。

    Attributes:
        status: 建议返回给客户端的 HTTP 状态码。
        message: 面向用户的中文原因。
    """

    def __init__(self, status: int, message: str) -> None:
        """保存状态码与原因。

        Args:
            status: 建议的 HTTP 状态码。
            message: 中文原因。

        Returns:
            None
        """
        super().__init__(message)
        self.status = int(status)
        self.message = message


def auth_path() -> Path:
    """返回凭证文件路径(与设置文件同目录;**不创建目录**)。

    Returns:
        Path: ``<用户数据>/dmm-story-vault/auth.json``。

    复杂度:
        时间/空间 O(1)。
    """
    from host.settings import settings_path

    return settings_path().with_name(AUTH_NAME)


def _iso(timestamp: float) -> str:
    """把 epoch 秒转成 UTC ISO 字符串。

    Args:
        timestamp: epoch 秒。

    Returns:
        str: ``YYYY-MM-DDTHH:MM:SSZ``。

    复杂度:
        时间/空间 O(1)。
    """
    return datetime.fromtimestamp(timestamp, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _b64encode(raw: bytes) -> str:
    """把字节串编码成 URL 安全的 base64 文本。"""
    import base64

    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64decode(text: str) -> bytes:
    """解码 :func:`_b64encode` 产生的文本;非法输入抛 ``ValueError``。"""
    import base64

    padded = text + "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(padded.encode("ascii"))


def _sha256(text: str) -> str:
    """返回 UTF-8 文本的 SHA-256 十六进制摘要。"""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _scrypt(password: str, salt: bytes, n: int, r: int, p: int, dklen: int) -> bytes:
    """按参数计算 scrypt 摘要。"""
    return hashlib.scrypt(
        password.encode("utf-8"), salt=salt, n=n, r=r, p=p, dklen=dklen,
        maxmem=64 * 1024 * 1024,
    )


def _hash_password(password: str) -> dict:
    """生成可落盘的密码记录(随机盐 + scrypt 参数 + 摘要)。

    Args:
        password: 明文;调用方已校验长度。

    Returns:
        dict: ``{"algo","n","r","p","salt","hash"}``。

    复杂度:
        时间 O(scrypt),空间 O(16 MiB)。
    """
    salt = secrets.token_bytes(SALT_BYTES)
    digest = _scrypt(password, salt, SCRYPT_N, SCRYPT_R, SCRYPT_P, SCRYPT_DKLEN)
    return {
        "algo": "scrypt",
        "n": SCRYPT_N,
        "r": SCRYPT_R,
        "p": SCRYPT_P,
        "salt": _b64encode(salt),
        "hash": _b64encode(digest),
    }


def _verify_hash(record: dict, password: str) -> bool:
    """校验密码是否与记录匹配(常数时间比较)。

    Args:
        record: :func:`_hash_password` 生成的记录。
        password: 待校验明文。

    Returns:
        bool: 匹配为 ``True``;记录损坏或参数不支持时 ``False``。
    """
    try:
        if record.get("algo") != "scrypt":
            return False
        salt = _b64decode(str(record["salt"]))
        expected = _b64decode(str(record["hash"]))
        actual = _scrypt(
            password, salt, int(record["n"]), int(record["r"]), int(record["p"]), len(expected)
        )
    except (KeyError, TypeError, ValueError):
        return False
    return hmac.compare_digest(actual, expected)


def _validate_password(password: object) -> str:
    """校验并返回密码文本。

    Args:
        password: 请求体里的密码值。

    Returns:
        str: 原密码。

    Raises:
        AuthError: 不是字符串、太短或太长。

    复杂度:
        时间/空间 O(密码长度)。
    """
    if not isinstance(password, str):
        raise AuthError(400, "密码必须是字符串")
    if len(password) < MIN_PASSWORD_LEN:
        raise AuthError(400, f"密码至少 {MIN_PASSWORD_LEN} 位")
    if len(password) > MAX_PASSWORD_LEN:
        raise AuthError(400, "密码过长")
    return password


def _normalize_code(code: object) -> str:
    """归一化配对码:去空白与连字符、转大写。

    Args:
        code: 用户输入。

    Returns:
        str: 归一化后的码;输入不是字符串时为空串。
    """
    if not isinstance(code, str):
        return ""
    return code.replace("-", "").replace(" ", "").strip().upper()


def _normalize_name(name: object) -> str:
    """归一化设备显示名(空值用占位名,超长截断)。"""
    if not isinstance(name, str):
        return "未命名设备"
    trimmed = name.strip()
    if not trimmed:
        return "未命名设备"
    return trimmed[:MAX_DEVICE_NAME]


def _public_device(device: dict) -> dict:
    """把内部设备记录转成可下发的公开字段(不含令牌摘要)。"""
    return {
        "id": device["id"],
        "name": device["name"],
        "createdAt": device["createdAt"],
        "lastUsedAt": device.get("lastUsedAt"),
    }


class AuthStore:
    """访问密码、会话、配对码与设备令牌的线程安全存储。

    所有公开方法都可以从 HTTP 处理线程并发调用;内部用 ``RLock`` 保护。
    时钟可注入,便于测试过期与限速。
    """

    def __init__(self, path: str | os.PathLike[str] | None = None, *, clock=None) -> None:
        """读取凭证文件(不存在是正常状态)。

        Args:
            path: 凭证文件路径;``None`` 用 :func:`auth_path`。
            clock: 返回 epoch 秒的可调用对象;``None`` 用 :func:`time.time`。

        Raises:
            AuthError: 文件存在但无法解析或字段非法。
        """
        self._path = Path(path) if path is not None else auth_path()
        self._clock = clock or time.time
        self._lock = threading.RLock()
        self._password: dict | None = None
        self._devices: list[dict] = []
        self._sessions: dict[str, float] = {}
        self._pairing: dict | None = None
        self._touched: dict[str, float] = {}
        self._limits: dict[tuple[str, str], dict] = {}
        self._load()

    # --- 持久化 ---------------------------------------------------------------

    def _load(self) -> None:
        """读取并校验凭证文件;不存在时保持空状态。"""
        if not self._path.is_file():
            return
        try:
            doc = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise AuthError(
                500, f"{self._path} 无法解析({exc});请人工检查或删除该文件。"
            ) from exc
        if not isinstance(doc, dict) or doc.get("schema") != SCHEMA:
            raise AuthError(500, f"{self._path} 的 schema 不认识;请人工检查。")
        password = doc.get("password")
        if password is not None:
            if not isinstance(password, dict):
                raise AuthError(500, f"{self._path} 的 password 字段非法。")
            if password.get("algo") != "scrypt" or not password.get("salt") or not password.get("hash"):
                raise AuthError(500, f"{self._path} 的 password 记录不完整;请人工检查。")
        devices = doc.get("devices", [])
        if not isinstance(devices, list):
            raise AuthError(500, f"{self._path} 的 devices 字段非法。")
        checked: list[dict] = []
        for item in devices:
            if not isinstance(item, dict):
                raise AuthError(500, f"{self._path} 的 devices 条目非法。")
            device_id = item.get("id")
            token_hash = item.get("tokenHash")
            if not isinstance(device_id, str) or not device_id:
                raise AuthError(500, f"{self._path} 的设备缺少 id。")
            if not isinstance(token_hash, str) or not token_hash:
                raise AuthError(500, f"{self._path} 的设备缺少 tokenHash。")
            checked.append({
                "id": device_id,
                "name": _normalize_name(item.get("name")),
                "tokenHash": token_hash,
                "createdAt": str(item.get("createdAt") or _iso(self._clock())),
                "lastUsedAt": item.get("lastUsedAt") if isinstance(item.get("lastUsedAt"), str) else None,
            })
        self._password = password
        self._devices = checked

    def _save(self) -> None:
        """原子落盘凭证文件,并尽量限制为仅当前用户可读写。"""
        doc = {
            "schema": SCHEMA,
            "password": self._password,
            "devices": [
                {
                    "id": device["id"],
                    "name": device["name"],
                    "tokenHash": device["tokenHash"],
                    "createdAt": device["createdAt"],
                    "lastUsedAt": device.get("lastUsedAt"),
                }
                for device in self._devices
            ],
        }
        self._path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_json(self._path, doc, mode=0o600)

    # --- 密码与会话 -----------------------------------------------------------

    @property
    def password_set(self) -> bool:
        """是否已经设置访问密码。"""
        with self._lock:
            return self._password is not None

    def set_password(self, password: object, *, keep_token: str | None = None) -> None:
        """设置或修改访问密码。

        密码变更后清除全部密码会话(``keep_token`` 指定的当前会话保留),设备
        令牌不受影响:已配对设备仍可用,但不再需要共用密码。

        Args:
            password: 新密码。
            keep_token: 需要保留的当前会话令牌(可 ``None``)。

        Raises:
            AuthError: 密码长度不合法。
            OSError: 落盘失败。
        """
        checked = _validate_password(password)
        record = _hash_password(checked)
        with self._lock:
            self._password = record
            now = self._clock()
            self._sessions = {
                token: expiry
                for token, expiry in self._sessions.items()
                if keep_token is not None and token == keep_token and expiry > now
            }
            self._save()

    def check_password(self, password: object) -> bool:
        """校验密码;未设置密码时恒为 ``False``。

        Args:
            password: 待校验明文。

        Returns:
            bool: 匹配为 ``True``。
        """
        if not isinstance(password, str):
            return False
        with self._lock:
            record = dict(self._password) if self._password else None
        if record is None:
            return False
        return _verify_hash(record, password)

    def create_session(self) -> tuple[str, int]:
        """签发一条内存会话。

        Returns:
            tuple[str, int]: ``(令牌, 有效期秒数)``。
        """
        token = secrets.token_urlsafe(32)
        now = self._clock()
        with self._lock:
            self._sessions = {
                key: expiry for key, expiry in self._sessions.items() if expiry > now
            }
            self._sessions[token] = now + SESSION_TTL
        return token, SESSION_TTL

    def forget_session(self, token: str) -> None:
        """使一条会话立即失效(不存在时无操作)。"""
        with self._lock:
            self._sessions.pop(token, None)

    # --- 配对与设备 -----------------------------------------------------------

    @property
    def device_count(self) -> int:
        """已配对设备数。"""
        with self._lock:
            return len(self._devices)

    def create_pairing(self, label: object = None) -> dict:
        """生成一次性配对码(替换未过期的旧码)。

        Args:
            label: 可选的设备名提示(仅用于面板显示,兑换时以设备自报名为准)。

        Returns:
            dict: ``{"code": "ABCD-EFGH", "expiresAt": ISO}``。
        """
        raw = "".join(secrets.choice(PAIRING_ALPHABET) for _ in range(PAIRING_CODE_LEN))
        code = raw[:4] + "-" + raw[4:]
        now = self._clock()
        with self._lock:
            self._pairing = {
                "code": raw,
                "display": code,
                "expires": now + PAIRING_TTL,
                "label": _normalize_name(label) if label else None,
            }
            return {"code": code, "expiresAt": _iso(now + PAIRING_TTL)}

    def pending_pairing(self) -> dict | None:
        """返回仍在有效期内的配对码;没有或已过期时为 ``None``。"""
        now = self._clock()
        with self._lock:
            pending = self._pairing
            if pending is None:
                return None
            if pending["expires"] <= now:
                self._pairing = None
                return None
            return {"code": pending["display"], "expiresAt": _iso(pending["expires"])}

    def redeem_pairing(self, code: object, name: object = None) -> tuple[dict, str] | None:
        """用配对码换取设备令牌(单次使用)。

        Args:
            code: 用户输入的配对码。
            name: 设备自报名称。

        Returns:
            tuple[dict, str] | None: 成功时 ``(公开设备记录, 令牌)``;码无效、
            过期或已使用时 ``None``。
        """
        normalized = _normalize_code(code)
        now = self._clock()
        with self._lock:
            pending = self._pairing
            if pending is None or pending["expires"] <= now:
                self._pairing = None
                return None
            if normalized != pending["code"]:
                return None
            self._pairing = None
            token = TOKEN_PREFIX + secrets.token_urlsafe(32)
            device_id = secrets.token_hex(8)
            device = {
                "id": device_id,
                "name": _normalize_name(name),
                "tokenHash": _sha256(token),
                "createdAt": _iso(now),
                "lastUsedAt": None,
            }
            self._devices.append(device)
            self._touched[device_id] = now
            self._save()
            return _public_device(device), token

    def list_devices(self) -> list[dict]:
        """列出全部已配对设备(不含令牌摘要)。"""
        with self._lock:
            return [_public_device(device) for device in self._devices]

    def revoke_device(self, device_id: object) -> bool:
        """撤销一台设备;撤销后其令牌立即失效。

        Args:
            device_id: 设备 id。

        Returns:
            bool: 删除成功为 ``True``;找不到为 ``False``。

        Raises:
            OSError: 落盘失败。
        """
        if not isinstance(device_id, str) or not device_id:
            return False
        with self._lock:
            remaining = [device for device in self._devices if device["id"] != device_id]
            if len(remaining) == len(self._devices):
                return False
            self._devices = remaining
            self._touched.pop(device_id, None)
            self._save()
            return True

    # --- 认证与限速 -----------------------------------------------------------

    def authenticate(self, token: object) -> bool:
        """判断令牌是否有效(会话或设备令牌)。

        Args:
            token: cookie 或 ``Authorization: Bearer`` 里的令牌。

        Returns:
            bool: 有效为 ``True``;设备令牌会顺带更新最近使用时间(节流落盘)。
        """
        if not isinstance(token, str) or not token:
            return False
        now = self._clock()
        with self._lock:
            expiry = self._sessions.get(token)
            if expiry is not None:
                if expiry > now:
                    return True
                self._sessions.pop(token, None)
                return False
            digest = _sha256(token)
            for device in self._devices:
                if hmac.compare_digest(device["tokenHash"], digest):
                    self._touch(device, now)
                    return True
        return False

    def _touch(self, device: dict, now: float) -> None:
        """更新设备最近使用时间(每 :data:`LAST_USED_WRITE_INTERVAL` 秒最多一次)。"""
        device_id = device["id"]
        if now - self._touched.get(device_id, 0.0) < LAST_USED_WRITE_INTERVAL:
            return
        device["lastUsedAt"] = _iso(now)
        self._touched[device_id] = now
        # 最近使用时间写失败不影响鉴权;真正常用的凭证仍在内存里。
        with contextlib.suppress(OSError):
            self._save()

    def check_rate(self, scope: str, key: str) -> int | None:
        """查询某个来源是否被限速。

        Args:
            scope: ``"login"`` 或 ``"redeem"``。
            key: 来源标识(通常是客户端 IP)。

        Returns:
            int | None: 被锁时返回建议等待秒数;未锁为 ``None``。
        """
        now = self._clock()
        with self._lock:
            entry = self._limits.get((scope, key))
            if entry is None:
                return None
            locked_until = float(entry.get("locked", 0.0))
            if locked_until > now:
                return max(1, int(locked_until - now + 0.999))
            if locked_until:
                self._limits.pop((scope, key), None)
                return None
            entry["hits"] = [stamp for stamp in entry["hits"] if now - stamp < LOGIN_WINDOW]
            if not entry["hits"]:
                self._limits.pop((scope, key), None)
            return None

    def record_rate_failure(self, scope: str, key: str) -> None:
        """记录一次失败;窗口内达到上限时锁定。"""
        now = self._clock()
        limit = REDEEM_MAX_ATTEMPTS if scope == "redeem" else LOGIN_MAX_ATTEMPTS
        with self._lock:
            entry = self._limits.setdefault((scope, key), {"hits": [], "locked": 0.0})
            hits = [stamp for stamp in entry["hits"] if now - stamp < LOGIN_WINDOW]
            hits.append(now)
            entry["hits"] = hits
            if len(hits) >= limit:
                entry["locked"] = now + LOGIN_LOCK

    def record_rate_success(self, scope: str, key: str) -> None:
        """清除某个来源的失败记录。"""
        with self._lock:
            self._limits.pop((scope, key), None)
