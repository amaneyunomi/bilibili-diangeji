from __future__ import annotations

import json
import struct
import time
import zlib
from typing import Any, Iterable

import brotli

from app.models import DanmakuMessage

HEADER_SIZE = 16
HEADER_STRUCT = struct.Struct("!IHHII")
MAX_PACKET_SIZE = 64 * 1024 * 1024

OP_HEARTBEAT = 2
OP_HEARTBEAT_REPLY = 3
OP_DANMAKU_MESSAGE = 5
OP_AUTH = 7
OP_AUTH_REPLY = 8

PROTOCOL_VERSION_RAW = 0
PROTOCOL_VERSION_AUTH = 1
PROTOCOL_VERSION_COMPRESSED = 2
PROTOCOL_VERSION_BROTLI = 3


class BiliProtocolError(Exception):
    """B 站弹幕协议解析异常。"""


def pack_packet(
    body: bytes,
    operation: int,
    protocol_version: int = 1,
    sequence: int = 1,
) -> bytes:
    """打包一个 B 站弹幕协议包（16 字节头 + 消息体）。"""
    if isinstance(body, str):
        body_bytes = body.encode("utf-8")
    elif body is None:
        body_bytes = b""
    elif isinstance(body, (bytes, bytearray, memoryview)):
        body_bytes = bytes(body)
    else:
        raise TypeError("body 必须是 bytes 或 str")

    total_length = HEADER_SIZE + len(body_bytes)
    header = HEADER_STRUCT.pack(
        total_length,
        HEADER_SIZE,
        int(protocol_version),
        int(operation),
        int(sequence),
    )
    return header + body_bytes


def unpack_header(header: bytes) -> tuple[int, int, int, int, int]:
    """解包 16 字节包头，返回 (总长度, 包头长度, 版本, 操作码, 序列号)。"""
    if len(header) < HEADER_SIZE:
        raise BiliProtocolError(f"包头长度不足：需要 {HEADER_SIZE} 字节，实际 {len(header)} 字节")
    return HEADER_STRUCT.unpack_from(header, 0)


def decompress_body(body: bytes) -> bytes:
    """解压 version=2/3 的包体：优先 brotli，失败后回退 zlib。"""
    try:
        return brotli.decompress(body)
    except Exception as brotli_error:
        try:
            return zlib.decompress(body)
        except Exception as zlib_error:
            raise BiliProtocolError(
                f"弹幕包体解压失败：brotli={brotli_error}；zlib={zlib_error}"
            ) from zlib_error


def _is_compressed_version(version: int) -> bool:
    return version in (PROTOCOL_VERSION_COMPRESSED, PROTOCOL_VERSION_BROTLI)


def _validate_packet_lengths(packet_len: int, header_len: int) -> None:
    if header_len < HEADER_SIZE:
        raise BiliProtocolError(f"非法包头长度：{header_len}")
    if packet_len < header_len:
        raise BiliProtocolError(f"非法数据包长度：总长 {packet_len} 小于包头长度 {header_len}")
    if packet_len > MAX_PACKET_SIZE:
        raise BiliProtocolError(f"数据包过大：{packet_len} 字节")


def _parse_complete_packets(data: bytes) -> list[tuple[int, int, bytes]]:
    """解析一段完整缓冲区中的全部数据包，并递归展开压缩包。"""
    packets: list[tuple[int, int, bytes]] = []
    offset = 0
    total = len(data)
    while offset < total:
        if total - offset < HEADER_SIZE:
            raise BiliProtocolError(
                f"数据包不完整：剩余 {total - offset} 字节，不足 {HEADER_SIZE} 字节包头"
            )
        packet_len, header_len, version, operation, _sequence = HEADER_STRUCT.unpack_from(data, offset)
        _validate_packet_lengths(packet_len, header_len)
        if offset + packet_len > total:
            raise BiliProtocolError(
                f"内层数据包不完整：需要 {packet_len} 字节，实际剩余 {total - offset} 字节"
            )
        body = bytes(data[offset + header_len : offset + packet_len])
        if _is_compressed_version(version):
            inner = decompress_body(body)
            packets.extend(_parse_complete_packets(inner))
        else:
            packets.append((operation, version, body))
        offset += packet_len
    return packets


class BiliPacketBuffer:
    """流式弹幕包缓冲器，处理半包、粘包及压缩嵌套包。"""

    def __init__(self) -> None:
        self._buffer = bytearray()

    def clear(self) -> None:
        self._buffer.clear()

    @property
    def pending_bytes(self) -> int:
        return len(self._buffer)

    def feed(self, data: bytes) -> list[tuple[int, int, bytes]]:
        if data:
            self._buffer.extend(data)
        packets: list[tuple[int, int, bytes]] = []
        while len(self._buffer) >= HEADER_SIZE:
            packet_len, header_len, version, operation, _sequence = HEADER_STRUCT.unpack_from(
                self._buffer, 0
            )
            _validate_packet_lengths(packet_len, header_len)
            if len(self._buffer) < packet_len:
                break
            packet_bytes = bytes(self._buffer[:packet_len])
            del self._buffer[:packet_len]
            body = packet_bytes[header_len:packet_len]
            if _is_compressed_version(version):
                inner = decompress_body(body)
                packets.extend(_parse_complete_packets(inner))
            else:
                packets.append((operation, version, body))
        return packets


def unpack_packets(data: bytes) -> list[tuple[int, int, bytes]]:
    """解包一段完整的协议数据，返回扁平化的 (operation, version, body) 列表。"""
    return BiliPacketBuffer().feed(data)


def _decode_json(body: bytes | str | bytearray) -> Any:
    if isinstance(body, (bytes, bytearray, memoryview)):
        text = bytes(body).decode("utf-8").strip()
    else:
        text = str(body).strip()
    if not text:
        return None
    return json.loads(text)


def parse_auth_reply(body: bytes | str) -> dict[str, Any]:
    """校验 op=8 鉴权回复，code 非 0 时抛出 BiliProtocolError。"""
    try:
        payload = _decode_json(body)
    except Exception as exc:
        raise BiliProtocolError(f"鉴权响应解析失败：{exc}") from exc
    if not isinstance(payload, dict):
        raise BiliProtocolError("鉴权响应格式错误：不是 JSON 对象")
    code = payload.get("code")
    if code != 0 and str(code) != "0":
        message = payload.get("message") or payload.get("msg") or "未知错误"
        raise BiliProtocolError(f"弹幕鉴权失败（code={code}）：{message}")
    return payload


def _normalize_admin_uids(admin_uids: Iterable[Any] | None) -> set[str]:
    if not admin_uids:
        return set()
    result: set[str] = set()
    for uid in admin_uids:
        if uid is None:
            continue
        text = str(uid).strip()
        if text:
            result.add(text)
    return result


def _as_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return str(value)


def _parse_timestamp(value: Any) -> float:
    try:
        ts = float(value)
    except (TypeError, ValueError):
        return time.time()
    if ts <= 0:
        return time.time()
    if ts > 1e12:
        ts /= 1000.0
    return ts


def extract_danmaku(
    payload: dict[str, Any],
    admin_uids: Iterable[Any] | None = None,
) -> DanmakuMessage | None:
    """从 JSON 消息体中提取弹幕，支持开放平台与普通直播间两种 cmd。"""
    if not isinstance(payload, dict):
        return None
    cmd = _as_text(payload.get("cmd"))
    admins = _normalize_admin_uids(admin_uids)

    if cmd.startswith("LIVE_OPEN_PLATFORM_DM"):
        data = payload.get("data")
        if not isinstance(data, dict):
            return None
        raw_uid = data.get("open_id")
        if raw_uid is None or raw_uid == "":
            raw_uid = data.get("uid")
        uid = str(raw_uid if raw_uid is not None else "")
        uname = _as_text(data.get("uname") or data.get("user_name") or "")
        raw_msg = data.get("msg")
        if raw_msg is None:
            raw_msg = data.get("message")
        msg = _as_text(raw_msg)
        if not msg:
            return None
        is_admin = uid in admins or bool(data.get("is_admin"))
        timestamp = _parse_timestamp(data.get("timestamp"))
        return DanmakuMessage(
            uid=uid,
            uname=uname,
            msg=msg,
            is_admin=is_admin,
            timestamp=timestamp,
        )

    if cmd.startswith("DANMU_MSG"):
        info = payload.get("info")
        if not isinstance(info, (list, tuple)) or len(info) < 3:
            return None
        msg = _as_text(info[1])
        if not msg:
            return None
        user = info[2]
        if not isinstance(user, (list, tuple)) or len(user) < 2:
            return None
        uid = str(user[0])
        uname = _as_text(user[1])
        is_admin = uid in admins
        if len(user) > 2 and user[2]:
            try:
                is_admin = is_admin or bool(int(user[2]))
            except (TypeError, ValueError):
                is_admin = is_admin or bool(user[2])
        # info[7] 为大航海等级：1 总督 / 2 提督 / 3 舰长，按管理员权限处理
        if len(info) > 7 and info[7] is not None:
            try:
                if int(info[7]) in (1, 2, 3):
                    is_admin = True
            except (TypeError, ValueError):
                pass
        timestamp = time.time()
        if isinstance(info[0], (list, tuple)) and len(info[0]) > 4:
            timestamp = _parse_timestamp(info[0][4])
        return DanmakuMessage(
            uid=uid,
            uname=uname,
            msg=msg,
            is_admin=is_admin,
            timestamp=timestamp,
        )

    return None


def parse_message(
    operation: int,
    body: bytes,
    admin_uids: Iterable[Any] | None = None,
) -> DanmakuMessage | dict[str, Any] | None:
    """按操作码解析收到的弹幕包。"""
    if operation == OP_AUTH_REPLY:
        return parse_auth_reply(body)
    if operation == OP_DANMAKU_MESSAGE:
        try:
            payload = _decode_json(body)
        except Exception:
            return None
        if not isinstance(payload, dict):
            return None
        return extract_danmaku(payload, admin_uids)
    if operation in (OP_HEARTBEAT_REPLY, OP_HEARTBEAT):
        try:
            payload = _decode_json(body)
        except Exception:
            return None
        return payload if isinstance(payload, dict) else None
    return None
