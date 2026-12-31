from __future__ import annotations

import hashlib
import hmac
import time
import uuid

SIGNATURE_HEADER_ORDER: tuple[str, ...] = (
    "x-bili-accesskeyid",
    "x-bili-content-md5",
    "x-bili-signature-method",
    "x-bili-signature-nonce",
    "x-bili-signature-version",
    "x-bili-timestamp",
)


def _md5_hex(data: bytes) -> str:
    return hashlib.md5(data).hexdigest()


def build_signature_string(
    access_key_id: str,
    content_md5: str,
    nonce: str,
    timestamp: int | str,
) -> str:
    """按 B 站开放平台要求的固定顺序拼接待签名串。"""
    values = (
        str(access_key_id),
        str(content_md5),
        "HMAC-SHA256",
        str(nonce),
        "1.0",
        str(int(timestamp)),
    )
    return "\n".join(f"{key}:{value}" for key, value in zip(SIGNATURE_HEADER_ORDER, values))


def compute_signature(access_key_secret: str, signature_string: str) -> str:
    """使用 HMAC-SHA256 计算十六进制签名。"""
    digest = hmac.new(
        str(access_key_secret).encode("utf-8"),
        signature_string.encode("utf-8"),
        hashlib.sha256,
    )
    return digest.hexdigest()


def build_signed_headers(
    access_key_id: str,
    access_key_secret: str,
    body_bytes: bytes,
    timestamp: int | float | str | None = None,
    nonce: str | None = None,
) -> dict[str, str]:
    """构造 B 站开放平台 HTTP 接口所需的签名请求头。

    ``x-bili-timestamp`` 必须是秒级 Unix 时间戳，不能使用毫秒。
    """
    if timestamp is None:
        ts = int(time.time())
    else:
        ts = int(timestamp)
    if nonce is None:
        nonce_value = str(uuid.uuid4())
    else:
        nonce_value = str(nonce)

    payload = body_bytes if isinstance(body_bytes, (bytes, bytearray, memoryview)) else b""
    content_md5 = _md5_hex(bytes(payload))
    signature_string = build_signature_string(access_key_id, content_md5, nonce_value, ts)
    signature = compute_signature(access_key_secret, signature_string)

    return {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "x-bili-accesskeyid": str(access_key_id),
        "x-bili-content-md5": content_md5,
        "x-bili-signature-method": "HMAC-SHA256",
        "x-bili-signature-nonce": nonce_value,
        "x-bili-signature-version": "1.0",
        "x-bili-timestamp": str(ts),
        "Authorization": signature,
    }
