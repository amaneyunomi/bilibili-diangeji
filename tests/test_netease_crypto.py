from __future__ import annotations

import base64
import hashlib
import json

import pytest

from app.netease.crypto import (
    EAPI_KEY,
    EAPI_SEPARATOR,
    WEAPI_EXPONENT,
    WEAPI_IV,
    WEAPI_MODULUS,
    WEAPI_PRESET_KEY,
    aes_cbc_decrypt,
    aes_cbc_encrypt,
    aes_ecb_decrypt,
    aes_ecb_encrypt,
    eapi_decrypt,
    eapi_decrypt_payload,
    eapi_digest,
    eapi_encrypt,
    rsa_encrypt,
    weapi_decrypt,
    weapi_encrypt,
)


def test_eapi_encrypt_decrypt_roundtrip_and_digest() -> None:
    path = "/api/login/qrcode/unikey"
    data = {"type": 3, "备注": "周杰伦"}
    header = {
        "deviceId": "A" * 52,
        "os": "pc",
        "appver": "3.1.17.204416",
        "requestId": "1700000000000_0001",
    }

    params = eapi_encrypt(path, data, header)

    assert params == params.upper()
    raw = bytes.fromhex(params)
    assert len(raw) % 16 == 0

    plain = eapi_decrypt(params)
    parts = plain.split(EAPI_SEPARATOR)
    assert len(parts) == 3
    decrypted_path, text, digest = parts
    assert decrypted_path == path
    assert digest == eapi_digest(path, text)
    assert digest == hashlib.md5(
        f"nobody{path}use{text}md5forencrypt".encode("utf-8")
    ).hexdigest()

    payload = json.loads(text)
    assert payload["type"] == 3
    assert payload["备注"] == "周杰伦"
    assert payload["header"] == header
    assert payload["e_r"] is False

    # 验证确实是 AES-128-ECB + PKCS7 密文
    decrypted_raw = aes_ecb_decrypt(raw, EAPI_KEY)
    assert decrypted_raw.decode("utf-8") == plain


def test_eapi_decrypt_payload_helper() -> None:
    params = eapi_encrypt("/api/song/detail", {"c": '[{"id":123}]'})
    path, payload = eapi_decrypt_payload(params)
    assert path == "/api/song/detail"
    assert payload["c"] == '[{"id":123}]'
    assert payload["e_r"] is False


def test_weapi_encrypt_structure_and_decrypt() -> None:
    data = {"s": "周杰伦", "limit": 5, "offset": 0, "csrf_token": "csrf-123"}
    secret_key = "abcdefghijklmnop"

    result = weapi_encrypt(data, secret_key=secret_key)

    assert set(result) == {"params", "encSecKey"}
    assert result["encSecKey"] == result["encSecKey"].lower()
    assert len(result["encSecKey"]) == 256
    assert int(result["encSecKey"], 16) == pow(
        int(secret_key[::-1].encode("ascii").hex(), 16),
        WEAPI_EXPONENT,
        WEAPI_MODULUS,
    )

    # 双层 AES-128-CBC + PKCS7，内层使用预设 key，外层使用随机 key
    first_layer = aes_cbc_decrypt(
        base64.b64decode(result["params"]),
        secret_key,
        WEAPI_IV,
    )
    inner_text = aes_cbc_decrypt(
        base64.b64decode(first_layer),
        WEAPI_PRESET_KEY,
        WEAPI_IV,
    ).decode("utf-8")
    assert "\\u5468\\u6770\\u4f26" in inner_text
    assert weapi_decrypt(result["params"], secret_key) == data


def test_weapi_encrypt_random_key_and_invalid_key_length() -> None:
    data = {"s": "test"}
    first = weapi_encrypt(data)
    second = weapi_encrypt(data)
    assert first["params"] != second["params"]
    assert first["encSecKey"] != second["encSecKey"]
    assert len(first["encSecKey"]) == 256

    with pytest.raises(ValueError):
        weapi_encrypt(data, secret_key="short")


def test_rsa_encrypt_pads_to_256_hex() -> None:
    encrypted = rsa_encrypt("0123456789abcdef")
    assert len(encrypted) == 256
    assert encrypted == encrypted.lower()
    assert int(encrypted, 16) == pow(
        int("0123456789abcdef"[::-1].encode("ascii").hex(), 16),
        WEAPI_EXPONENT,
        WEAPI_MODULUS,
    )


def test_aes_cbc_and_ecb_roundtrip() -> None:
    text = b"hello netease"
    key = b"0123456789abcdef"
    iv = b"0102030405060708"
    assert aes_cbc_decrypt(aes_cbc_encrypt(text, key, iv), key, iv) == text
    assert aes_ecb_decrypt(aes_ecb_encrypt(text, key), key) == text
