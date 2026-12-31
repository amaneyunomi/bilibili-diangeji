from __future__ import annotations

import hashlib
import hmac
import time

from app.bilibili import auth


def test_official_signature_vector(monkeypatch):
    vector_md5 = "fa6837e35b2f591865b288dfd859ce9d"
    timestamp = 1624594467
    nonce = "ad184c09-095f-91c3-0849-230dd3744045"
    expected_signature = (
        "a81c50234b6bbf15bc56e387ee4f19c6f871af2f70b837dc56db16517d4a341f"
    )

    signature_string = auth.build_signature_string(
        "xxxx", vector_md5, nonce, timestamp
    )
    assert signature_string == (
        "x-bili-accesskeyid:xxxx\n"
        "x-bili-content-md5:fa6837e35b2f591865b288dfd859ce9d\n"
        "x-bili-signature-method:HMAC-SHA256\n"
        "x-bili-signature-nonce:ad184c09-095f-91c3-0849-230dd3744045\n"
        "x-bili-signature-version:1.0\n"
        "x-bili-timestamp:1624594467"
    )
    assert auth.compute_signature("JzOzZfSHeYYnAMZ", signature_string) == expected_signature

    monkeypatch.setattr(auth, "_md5_hex", lambda _data: vector_md5)
    headers = auth.build_signed_headers(
        "xxxx",
        "JzOzZfSHeYYnAMZ",
        b"unused",
        timestamp=timestamp,
        nonce=nonce,
    )
    assert headers["Authorization"] == expected_signature
    assert headers["x-bili-timestamp"] == "1624594467"
    assert headers["x-bili-content-md5"] == vector_md5
    assert headers["x-bili-accesskeyid"] == "xxxx"
    assert headers["x-bili-signature-method"] == "HMAC-SHA256"
    assert headers["x-bili-signature-version"] == "1.0"
    assert headers["x-bili-signature-nonce"] == nonce
    assert headers["Content-Type"] == "application/json"
    assert headers["Accept"] == "application/json"


def test_timestamp_is_seconds_not_milliseconds(monkeypatch):
    monkeypatch.setattr(time, "time", lambda: 1700000000.987)
    headers = auth.build_signed_headers("ak", "sk", b"{}")
    assert headers["x-bili-timestamp"] == "1700000000"
    assert len(headers["x-bili-timestamp"]) == 10

    explicit = auth.build_signed_headers(
        "ak", "sk", b"{}", timestamp=1700000000.987, nonce="n"
    )
    assert explicit["x-bili-timestamp"] == "1700000000"
    # 如果是毫秒时间戳会被截断为 13 位，这里强调传入秒级时间戳
    assert len(explicit["x-bili-timestamp"]) == 10


def test_body_md5_and_signature_are_self_consistent():
    body = b'{"code":"123456","app_id":1711708120386}'
    headers = auth.build_signed_headers(
        "my-key",
        "my-secret",
        body,
        timestamp=1700000123,
        nonce="nonce-001",
    )
    expected_md5 = hashlib.md5(body).hexdigest()
    assert headers["x-bili-content-md5"] == expected_md5

    expected_string = (
        "x-bili-accesskeyid:my-key\n"
        f"x-bili-content-md5:{expected_md5}\n"
        "x-bili-signature-method:HMAC-SHA256\n"
        "x-bili-signature-nonce:nonce-001\n"
        "x-bili-signature-version:1.0\n"
        "x-bili-timestamp:1700000123"
    )
    expected_signature = hmac.new(
        b"my-secret", expected_string.encode("utf-8"), hashlib.sha256
    ).hexdigest()
    assert headers["Authorization"] == expected_signature


def test_different_body_or_secret_changes_signature():
    first = auth.build_signed_headers("ak", "sk", b"a", timestamp=1700000000, nonce="n")
    second = auth.build_signed_headers("ak", "sk", b"b", timestamp=1700000000, nonce="n")
    third = auth.build_signed_headers("ak", "sk2", b"a", timestamp=1700000000, nonce="n")
    assert first["x-bili-content-md5"] != second["x-bili-content-md5"]
    assert first["Authorization"] != second["Authorization"]
    assert first["Authorization"] != third["Authorization"]


def test_default_nonce_is_present_and_unique():
    first = auth.build_signed_headers("ak", "sk", b"{}", timestamp=1700000000)
    second = auth.build_signed_headers("ak", "sk", b"{}", timestamp=1700000000)
    assert first["x-bili-signature-nonce"]
    assert second["x-bili-signature-nonce"]
    assert first["x-bili-signature-nonce"] != second["x-bili-signature-nonce"]


def test_required_headers_are_all_present():
    headers = auth.build_signed_headers(
        "ak", "sk", b"{}", timestamp=1700000000, nonce="n"
    )
    required = {
        "x-bili-accesskeyid",
        "x-bili-content-md5",
        "x-bili-signature-method",
        "x-bili-signature-nonce",
        "x-bili-signature-version",
        "x-bili-timestamp",
        "Authorization",
        "Content-Type",
        "Accept",
    }
    assert required.issubset(headers.keys())
