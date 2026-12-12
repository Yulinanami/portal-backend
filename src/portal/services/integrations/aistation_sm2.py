"""AIStation 登录用国密 SM2（C1C2C3 mode=0）轻量封装。"""

from __future__ import annotations

from gmssl import sm2


class AIStationError(RuntimeError):
    """AIStation 认证、网络或业务接口错误。"""

    def __init__(self, message: str, *, status_code: int = 502) -> None:
        super().__init__(message)
        self.status_code = status_code


def sm2_encrypt_hex(public_hex: str, plaintext: str) -> str:
    """使用非压缩 04 公钥执行 C1C2C3 加密并输出 04 前缀十六进制串。"""
    cleaned = public_hex.strip()
    if len(cleaned) != 130 or not cleaned.lower().startswith("04"):
        raise AIStationError(f"SM2 公钥格式异常（长度 {len(cleaned)}）。", status_code=502)
    cipher = sm2.CryptSM2(public_key=cleaned[2:], private_key=None, mode=0)
    encrypted: bytes = cipher.encrypt(plaintext.encode("utf-8"))
    return "04" + encrypted.hex()
