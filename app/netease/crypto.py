from __future__ import annotations

import base64
import hashlib
import json
import secrets
from typing import Any, Iterable, Mapping

from Crypto.Cipher import AES


SITE = "https://music.163.com"
EAPI = "https://interfacepc.music.163.com"
EAPI_KEY = "e82ckenh8dichen8"

WEAPI_PRESET_KEY = "0CoJUm6Qyw8W8jud"
WEAPI_IV = "0102030405060708"
WEAPI_MODULUS_HEX = (
    "e0b509f6259df8642dbc35662901477df22677ec152b5ff68ace615bb7b72515"
    "2b3ab17a876aea8a5aa76d2e417629ec4ee341f56135fccf695280104e0312ecb"
    "da92557c93870114af6c9d05c4f7f0c3685b7a46bee255932575cce10b424d81"
    "3cfe4875d3e82047b97ddef52741d546b8e289dc6935b3ece0462db0a22b8e7"
)
WEAPI_MODULUS = int(WEAPI_MODULUS_HEX, 16)
WEAPI_EXPONENT = 65537
WEAPI_ALPHABET = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
EAPI_SEPARATOR = "-36cd479b6b5-"

# 兼容常见命名
PRESET_KEY = WEAPI_PRESET_KEY
IV = WEAPI_IV
MODULUS = WEAPI_MODULUS
ALPHABET = WEAPI_ALPHABET


def _to_bytes(value: bytes | str, encoding: str = "utf-8") -> bytes:
    return value if isinstance(value, bytes) else str(value).encode(encoding)


def _pkcs7_pad(data: bytes, block_size: int = AES.block_size) -> bytes:
    pad_len = block_size - (len(data) % block_size)
    return data + bytes([pad_len]) * pad_len


def _pkcs7_unpad(data: bytes, block_size: int = AES.block_size) -> bytes:
    if not data:
        raise ValueError("空的 AES 密文")
    pad_len = data[-1]
    if pad_len < 1 or pad_len > block_size or data[-pad_len:] != bytes([pad_len]) * pad_len:
        raise ValueError("无效的 PKCS7 填充")
    return data[:-pad_len]


def aes_cbc_encrypt(
    data: bytes | str,
    key: bytes | str,
    iv: bytes | str = WEAPI_IV,
) -> bytes:
    cipher = AES.new(_to_bytes(key), AES.MODE_CBC, _to_bytes(iv))
    return cipher.encrypt(_pkcs7_pad(_to_bytes(data)))


def aes_cbc_decrypt(
    data: bytes,
    key: bytes | str,
    iv: bytes | str = WEAPI_IV,
) -> bytes:
    cipher = AES.new(_to_bytes(key), AES.MODE_CBC, _to_bytes(iv))
    return _pkcs7_unpad(cipher.decrypt(data))


def aes_ecb_encrypt(data: bytes | str, key: bytes | str) -> bytes:
    cipher = AES.new(_to_bytes(key), AES.MODE_ECB)
    return cipher.encrypt(_pkcs7_pad(_to_bytes(data)))


def aes_ecb_decrypt(data: bytes, key: bytes | str) -> bytes:
    cipher = AES.new(_to_bytes(key), AES.MODE_ECB)
    return _pkcs7_unpad(cipher.decrypt(data))


def _encode_fields(data: Mapping[str, Any], numeric_keys: Iterable[str] = ()) -> str:
    numeric = set(numeric_keys or ())
    if not numeric:
        return json.dumps(data, ensure_ascii=True, separators=(",", ":"))

    parts: list[str] = []
    for key, value in data.items():
        key_text = json.dumps(str(key), ensure_ascii=True)
        if key in numeric:
            value_text = str(value)
            if not value_text.isdigit():
                raise ValueError(f"字段 {key} 不是有效的非负整数")
            encoded_value = value_text
        else:
            encoded_value = json.dumps(value, ensure_ascii=True, separators=(",", ":"))
        parts.append(f"{key_text}:{encoded_value}")
    return "{" + ",".join(parts) + "}"


def rsa_encrypt(key: bytes | str) -> str:
    key_bytes = _to_bytes(key)
    if not key_bytes:
        raise ValueError("RSA 密钥不能为空")
    reversed_hex = key_bytes[::-1].hex()
    encrypted = pow(int(reversed_hex, 16), WEAPI_EXPONENT, WEAPI_MODULUS)
    return f"{encrypted:0256x}"


def weapi_encrypt(
    data: Mapping[str, Any],
    secret_key: bytes | str | None = None,
    numeric_keys: Iterable[str] = (),
) -> dict[str, str]:
    if secret_key is None:
        key_bytes = "".join(secrets.choice(WEAPI_ALPHABET) for _ in range(16)).encode("ascii")
    else:
        key_bytes = _to_bytes(secret_key)
    if len(key_bytes) != 16:
        raise ValueError("WEAPI 第二层 AES 密钥必须为 16 字节")

    text = _encode_fields(data, numeric_keys)
    first_layer = base64.b64encode(
        aes_cbc_encrypt(text.encode("utf-8"), WEAPI_PRESET_KEY.encode("ascii"), WEAPI_IV.encode("ascii"))
    )
    params = base64.b64encode(
        aes_cbc_encrypt(first_layer, key_bytes, WEAPI_IV.encode("ascii"))
    ).decode("ascii")
    return {"params": params, "encSecKey": rsa_encrypt(key_bytes)}


def weapi_decrypt(params: str, secret_key: bytes | str) -> dict[str, Any]:
    first_layer = aes_cbc_decrypt(
        base64.b64decode(params),
        _to_bytes(secret_key),
        WEAPI_IV.encode("ascii"),
    )
    text = aes_cbc_decrypt(
        base64.b64decode(first_layer),
        WEAPI_PRESET_KEY.encode("ascii"),
        WEAPI_IV.encode("ascii"),
    )
    return json.loads(text.decode("utf-8"))


def eapi_digest(path: str, text: str) -> str:
    return hashlib.md5(f"nobody{path}use{text}md5forencrypt".encode("utf-8")).hexdigest()


def eapi_plain(path: str, text: str) -> str:
    digest = eapi_digest(path, text)
    return f"{path}{EAPI_SEPARATOR}{text}{EAPI_SEPARATOR}{digest}"


def eapi_encrypt(
    path: str,
    data: Mapping[str, Any] | None = None,
    header: Mapping[str, Any] | None = None,
    numeric_keys: Iterable[str] = (),
) -> str:
    payload: dict[str, Any] = dict(data or {})
    if header is not None:
        payload["header"] = dict(header)
    payload["e_r"] = False
    text = _encode_fields(payload, numeric_keys)
    plain = eapi_plain(path, text)
    return aes_ecb_encrypt(plain.encode("utf-8"), EAPI_KEY.encode("ascii")).hex().upper()


def eapi_decrypt(params: str) -> str:
    raw = bytes.fromhex(str(params).strip())
    return aes_ecb_decrypt(raw, EAPI_KEY.encode("ascii")).decode("utf-8")


def eapi_decrypt_payload(params: str) -> tuple[str, dict[str, Any]]:
    plain = eapi_decrypt(params)
    parts = plain.split(EAPI_SEPARATOR)
    if len(parts) != 3:
        raise ValueError("EAPI 明文结构无效")
    path, text, _digest = parts
    return path, json.loads(text)


# 兼容常见命名
encode_weapi = weapi_encrypt
encode_eapi = eapi_encrypt
