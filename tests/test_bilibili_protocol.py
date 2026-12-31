from __future__ import annotations

import json
import struct

import brotli
import pytest
import zlib

from app.bilibili.protocol import (
    BiliPacketBuffer,
    BiliProtocolError,
    OP_AUTH_REPLY,
    OP_DANMAKU_MESSAGE,
    OP_HEARTBEAT,
    OP_HEARTBEAT_REPLY,
    extract_danmaku,
    pack_packet,
    parse_auth_reply,
    parse_message,
    unpack_header,
    unpack_packets,
)
from app.models import DanmakuMessage


def _json_bytes(payload: dict) -> bytes:
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


def _open_platform_payload(
    open_id="10001",
    uname="观众甲",
    msg="点歌 晴天",
    timestamp=1700000000000,
) -> dict:
    return {
        "cmd": "LIVE_OPEN_PLATFORM_DM",
        "data": {
            "open_id": open_id,
            "uname": uname,
            "msg": msg,
            "timestamp": timestamp,
        },
    }


def _danmu_msg_payload(
    uid=987654321,
    uname="观众乙",
    msg="点歌 稻香",
    is_admin_flag=0,
    guard_level=0,
    timestamp_ms=1700000000000,
) -> dict:
    return {
        "cmd": "DANMU_MSG",
        "info": [
            [0, 1, 25, 16777215, timestamp_ms, 0, 0],
            msg,
            [uid, uname, is_admin_flag, 0],
            [],
            [0],
            [],
            0,
            guard_level,
        ],
    }


def test_pack_packet_header_and_roundtrip():
    packet = pack_packet(b"{}", OP_HEARTBEAT, protocol_version=1, sequence=1)
    assert len(packet) == 18
    total_len, header_len, version, operation, sequence = struct.unpack("!IHHII", packet[:16])
    assert total_len == 18
    assert header_len == 16
    assert version == 1
    assert operation == 2
    assert sequence == 1
    assert packet[16:] == b"{}"
    assert unpack_header(packet[:16]) == (18, 16, 1, 2, 1)
    assert unpack_packets(packet) == [(OP_HEARTBEAT, 1, b"{}")]


def test_pack_packet_accepts_text_body():
    packet = pack_packet("hello", 5, protocol_version=0, sequence=7)
    assert unpack_header(packet[:16]) == (21, 16, 0, 5, 7)
    assert unpack_packets(packet) == [(5, 0, b"hello")]


def test_unpack_header_too_short():
    with pytest.raises(BiliProtocolError):
        unpack_header(b"\x00" * 15)


def test_buffer_half_and_sticky_packets():
    first = pack_packet(b"first-body", 5, 0, 1)
    second = pack_packet(b"second-body", 5, 0, 2)
    data = first + second

    buffer = BiliPacketBuffer()
    assert buffer.feed(data[:5]) == []
    assert buffer.pending_bytes == 5
    assert buffer.feed(data[5:16]) == []
    assert buffer.feed(data[16 : len(first) - 3]) == []
    packets = buffer.feed(data[len(first) - 3 :])
    assert packets == [(5, 0, b"first-body"), (5, 0, b"second-body")]
    assert buffer.pending_bytes == 0


def test_buffer_byte_by_byte():
    packet_a = pack_packet(b'{"a":1}', 5, 0, 1)
    packet_b = pack_packet(b'{"b":2}', 5, 0, 2)
    buffer = BiliPacketBuffer()
    collected = []
    for byte in packet_a + packet_b:
        collected.extend(buffer.feed(bytes([byte])))
    assert collected == [(5, 0, b'{"a":1}'), (5, 0, b'{"b":2}')]
    assert buffer.pending_bytes == 0


def test_zlib_nested_packets_flattened():
    inner_one = pack_packet(_json_bytes(_open_platform_payload()), 5, 0, 1)
    inner_two = pack_packet(_json_bytes(_danmu_msg_payload()), 5, 0, 2)
    outer = pack_packet(zlib.compress(inner_one + inner_two), 5, 2, 1)

    packets = BiliPacketBuffer().feed(outer)
    assert len(packets) == 2
    assert all(operation == OP_DANMAKU_MESSAGE and version == 0 for operation, version, _ in packets)
    assert json.loads(packets[0][2].decode("utf-8"))["cmd"] == "LIVE_OPEN_PLATFORM_DM"
    assert json.loads(packets[1][2].decode("utf-8"))["cmd"] == "DANMU_MSG"


def test_brotli_nested_packets_flattened():
    inner_one = pack_packet(_json_bytes(_open_platform_payload()), 5, 0, 1)
    inner_two = pack_packet(_json_bytes(_danmu_msg_payload()), 5, 0, 2)
    outer = pack_packet(brotli.compress(inner_one + inner_two), 5, 2, 1)

    packets = unpack_packets(outer)
    assert packets == [
        (5, 0, inner_one[16:]),
        (5, 0, inner_two[16:]),
    ]


def test_recursive_compression_brotli_then_zlib():
    innermost = pack_packet(_json_bytes(_open_platform_payload()), 5, 0, 1)
    zlib_layer = pack_packet(zlib.compress(innermost), 5, 2, 1)
    outer = pack_packet(brotli.compress(zlib_layer), 5, 2, 1)

    packets = unpack_packets(outer)
    assert packets == [(5, 0, innermost[16:])]


def test_streaming_compressed_packet_split():
    inner = pack_packet(_json_bytes(_danmu_msg_payload()), 5, 0, 1)
    outer = pack_packet(brotli.compress(inner), 5, 2, 1)
    buffer = BiliPacketBuffer()
    middle = len(outer) // 2
    assert buffer.feed(outer[:middle]) == []
    packets = buffer.feed(outer[middle:])
    assert packets == [(5, 0, inner[16:])]
    assert buffer.pending_bytes == 0


def test_invalid_compressed_body_raises():
    bad = pack_packet(b"not-a-compressed-payload", 5, 2, 1)
    with pytest.raises(BiliProtocolError):
        BiliPacketBuffer().feed(bad)


def test_invalid_packet_lengths_raise():
    header = struct.pack("!IHHII", 10, 16, 0, 5, 1)
    with pytest.raises(BiliProtocolError):
        BiliPacketBuffer().feed(header)

    bad_header_len = struct.pack("!IHHII", 16, 8, 0, 5, 1)
    with pytest.raises(BiliProtocolError):
        BiliPacketBuffer().feed(bad_header_len)


def test_extract_live_open_platform_dm_uid_is_string():
    payload = _open_platform_payload(open_id=123456789)
    message = extract_danmaku(payload)
    assert isinstance(message, DanmakuMessage)
    assert message.uid == "123456789"
    assert isinstance(message.uid, str)
    assert message.uname == "观众甲"
    assert message.msg == "点歌 晴天"
    assert message.is_admin is False
    assert message.timestamp == 1700000000.0

    admin_message = extract_danmaku(payload, admin_uids=["123456789"])
    assert admin_message is not None
    assert admin_message.is_admin is True


def test_extract_danmu_msg_supports_legacy_and_admin():
    payload = _danmu_msg_payload(uid=987654321)
    message = extract_danmaku(payload)
    assert isinstance(message, DanmakuMessage)
    assert message.uid == "987654321"
    assert isinstance(message.uid, str)
    assert message.uname == "观众乙"
    assert message.msg == "点歌 稻香"
    assert message.is_admin is False
    assert message.timestamp == 1700000000.0

    # 房管标记 info[2][2]
    room_admin = extract_danmaku(_danmu_msg_payload(is_admin_flag=1))
    assert room_admin is not None and room_admin.is_admin is True

    # 舰长等级 info[7]
    guard = extract_danmaku(_danmu_msg_payload(guard_level=3))
    assert guard is not None and guard.is_admin is True

    # 配置的管理员 uid
    configured = extract_danmaku(payload, admin_uids=["987654321"])
    assert configured is not None and configured.is_admin is True

    # cmd 带后缀或前缀参数也能识别
    prefixed = _danmu_msg_payload()
    prefixed["cmd"] = "DANMU_MSG:4:0:2:2:2:0"
    parsed = extract_danmaku(prefixed)
    assert parsed is not None and parsed.msg == "点歌 稻香"


def test_extract_ignores_unknown_and_malformed():
    assert extract_danmaku({"cmd": "SEND_GIFT", "data": {}}) is None
    assert extract_danmaku({"cmd": "LIVE_OPEN_PLATFORM_DM", "data": {}}) is None
    assert extract_danmaku({"cmd": "DANMU_MSG", "info": []}) is None
    assert extract_danmaku({"cmd": "DANMU_MSG", "info": ["x", "hello", [123]]}) is None
    assert extract_danmaku({}) is None


def test_parse_message_operations():
    open_body = _json_bytes(_open_platform_payload(open_id="abc-uid"))
    parsed = parse_message(OP_DANMAKU_MESSAGE, open_body)
    assert isinstance(parsed, DanmakuMessage)
    assert parsed.uid == "abc-uid"

    legacy_body = _json_bytes(_danmu_msg_payload(uid=42))
    legacy = parse_message(OP_DANMAKU_MESSAGE, legacy_body)
    assert isinstance(legacy, DanmakuMessage)
    assert legacy.uid == "42"

    assert parse_message(OP_DANMAKU_MESSAGE, b"not-json") is None
    assert parse_message(OP_HEARTBEAT_REPLY, b'{"code":0}') == {"code": 0}
    assert parse_message(OP_HEARTBEAT_REPLY, b"") is None
    assert parse_message(999, b"{}") is None


def test_auth_reply_validation():
    ok = parse_message(OP_AUTH_REPLY, b'{"code":0,"message":"ok"}')
    assert ok == {"code": 0, "message": "ok"}
    assert parse_auth_reply(b'{"code":0}') == {"code": 0}

    with pytest.raises(BiliProtocolError) as exc_info:
        parse_auth_reply('{"code":1001,"message":"参数错误"}'.encode("utf-8"))
    assert "1001" in str(exc_info.value)
    assert "参数错误" in str(exc_info.value)

    with pytest.raises(BiliProtocolError):
        parse_message(OP_AUTH_REPLY, b'{"code":-1}')
    with pytest.raises(BiliProtocolError):
        parse_auth_reply(b"not-json")
