"""密码哈希（Argon2id）与 Fernet 对称加解密。"""

from __future__ import annotations

import base64
import binascii
import hashlib
from typing import Any

import orjson
from cryptography.fernet import Fernet, InvalidToken
from pwdlib import PasswordHash

_PASSWORD_HASH = PasswordHash.recommended()


def derive_fernet_key(secret: str) -> bytes:
    """支持直接传入 32 字节 URL-safe Base64 密钥或由任意强密钥通过 SHA256 派生。"""
    raw = secret.strip().encode("utf-8")
    try:
        decoded = base64.urlsafe_b64decode(raw)
        if len(decoded) == 32 and len(raw) == 44:
            Fernet(raw)
            return raw
    except (ValueError, binascii.Error):
        pass
    digest = hashlib.sha256(raw).digest()
    return base64.urlsafe_b64encode(digest)


class TokenCipher:
    """使用 Fernet 对数据库个人平台令牌与 Redis 上游会话进行认证加密。"""

    def __init__(self, secret_key: str) -> None:
        self._fernet = Fernet(derive_fernet_key(secret_key))

    def encrypt_text(self, plaintext: str) -> str:
        return self._fernet.encrypt(plaintext.encode("utf-8")).decode("ascii")

    def decrypt_text(self, ciphertext: str) -> str:
        try:
            return self._fernet.decrypt(ciphertext.encode("ascii")).decode("utf-8")
        except (InvalidToken, UnicodeError) as exc:
            raise ValueError("凭据密文解密失败，请检查 PORTAL_SECRET_KEY 配置。") from exc

    def encrypt_json(self, payload: Any) -> str:
        raw = orjson.dumps(payload)
        return self._fernet.encrypt(raw).decode("ascii")

    def decrypt_json(self, ciphertext: str) -> Any:
        try:
            raw = self._fernet.decrypt(ciphertext.encode("ascii"))
            return orjson.loads(raw)
        except (InvalidToken, orjson.JSONDecodeError) as exc:
            raise ValueError("会话密文校验失败。") from exc


def hash_password(password: str) -> str:
    """使用 Argon2id 生成强密码摘要。"""
    return _PASSWORD_HASH.hash(password)


def verify_and_update_password(password: str, stored_hash: str | None) -> tuple[bool, str | None]:
    """核验 Argon2id 密码；若参数升级则顺带返回新哈希。"""
    if not stored_hash or not password:
        return False, None
    try:
        verified, updated_hash = _PASSWORD_HASH.verify_and_update(password, stored_hash)
        return verified, updated_hash
    except Exception:
        return False, None


def sha256_hex(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def sha256_bytes_hex(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def issuer_sha256_bytes(issuer: str | None) -> bytes | None:
    """为定长联合唯一索引生成 Issuer 的 32 字节 SHA256 摘要。"""
    if not issuer:
        return None
    normalized = issuer.strip()
    if not normalized:
        return None
    return hashlib.sha256(normalized.encode("utf-8")).digest()
