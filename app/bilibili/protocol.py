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
    parsed = _timestamp_or_none(value)
    return parsed if parsed is not None else time.time()


def _timestamp_or_none(value: Any) -> float | None:
    try:
        ts = float(value)
    except (TypeError, ValueError):
        return None
    if ts <= 0:
        return None
    if ts > 1e12:
        ts /= 1000.0
    return ts


def _as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _to_int(value: Any, default: int = 0) -> int:
    if value is None or isinstance(value, bool):
        return default
    try:
        return int(float(value))
    except (TypeError, ValueError, OverflowError):
        return default


def _to_float(value: Any, default: float = 0.0) -> float:
    if value is None or isinstance(value, bool):
        return default
    try:
        return float(value)
    except (TypeError, ValueError, OverflowError):
        return default


def _to_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    return bool(value)


def _first_text(*values: Any) -> str:
    for value in values:
        text = _as_text(value).strip()
        if text:
            return text
    return ""


def _first_present(mapping: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        value = mapping.get(key)
        if value is not None and value != "":
            return value
    return None


def _normalize_guard_level(value: Any) -> int:
    level = _to_int(value, 0)
    return level if level in (1, 2, 3) else 0


def _parse_guard_level(*sources: dict[str, Any]) -> int:
    for source in sources:
        level = _normalize_guard_level(source.get("guard_level"))
        if level:
            return level
    return 0


def _normalize_color(value: Any, *, white_as_empty: bool = False) -> str:
    if value is None or isinstance(value, bool):
        return ""
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return ""
        if text.startswith("#"):
            digits = text[1:]
            if len(digits) == 3:
                digits = "".join(ch * 2 for ch in digits)
            if len(digits) == 6:
                try:
                    rgb = int(digits, 16)
                except ValueError:
                    return ""
            else:
                return ""
        else:
            try:
                rgb = int(float(text))
            except (TypeError, ValueError, OverflowError):
                return ""
    else:
        rgb = _to_int(value, -1)
    if rgb < 0 or rgb > 0xFFFFFF:
        return ""
    if white_as_empty and rgb == 0xFFFFFF:
        return ""
    return f"#{rgb:06x}"


def _parse_medal(raw: Any) -> tuple[str, int, str]:
    if isinstance(raw, dict):
        name = _first_text(raw.get("medal_name"), raw.get("medalName"), raw.get("name"))
        level = _to_int(
            _first_present(raw, "medal_level", "medalLevel", "level"),
            0,
        )
        color = _normalize_color(
            _first_present(raw, "medal_color", "medalColor", "color"),
        )
        return name, level, color
    if isinstance(raw, (list, tuple)):
        name = _as_text(raw[1]).strip() if len(raw) > 1 else ""
        level = _to_int(raw[0], 0) if raw else 0
        color = _normalize_color(raw[4]) if len(raw) > 4 else ""
        return name, level, color
    return "", 0, ""


def _extract_medal(*sources: dict[str, Any]) -> tuple[str, int, str]:
    for source in sources:
        if not source:
            continue
        for key in ("medal_info", "fans_medal", "medal"):
            if key in source:
                name, level, color = _parse_medal(source.get(key))
                if name or level or color:
                    return name, level, color
        name = _first_text(source.get("medal_name"), source.get("medalName"))
        level = _to_int(_first_present(source, "medal_level", "medalLevel"), 0)
        color = _normalize_color(_first_present(source, "medal_color", "medalColor"))
        if name or level or color:
            return name, level, color
    return "", 0, ""


def _extract_user_level(*sources: dict[str, Any]) -> int:
    for source in sources:
        if not source:
            continue
        for key in ("user_level", "userLevel", "level", "wealth_level"):
            if key in source:
                level = _to_int(source.get(key), 0)
                if level > 0:
                    return level
    return 0


def _extract_is_vip(*sources: dict[str, Any]) -> bool:
    for source in sources:
        if not source:
            continue
        for key in ("is_vip", "isVip", "vip"):
            if key in source:
                value = source.get(key)
                if isinstance(value, dict):
                    return bool(value)
                return _to_bool(value)
    return False


def _extract_room_admin(
    uid: Any,
    admins: set[str],
    *sources: dict[str, Any],
) -> bool:
    if _as_text(uid).strip() in admins:
        return True
    return any(
        _to_bool(source.get("is_room_admin")) or _to_bool(source.get("is_admin"))
        for source in sources
        if source
    )


def _extract_timestamp(
    payload: dict[str, Any],
    data: dict[str, Any] | None = None,
    fallback: Any = None,
) -> float:
    for source in (payload, data or {}):
        for key in ("timestamp", "ts", "start_time"):
            if key in source:
                parsed = _timestamp_or_none(source.get(key))
                if parsed is not None:
                    return parsed
    if fallback is not None:
        parsed = _timestamp_or_none(fallback)
        if parsed is not None:
            return parsed
    return time.time()


def _build_message(
    *,
    uid: Any,
    uname: str,
    msg: str,
    timestamp: float,
    kind: str = "danmaku",
    is_admin: bool = False,
    is_room_admin: bool = False,
    guard_level: int = 0,
    price: float = 0.0,
    gift_num: int = 0,
    gift_name: str = "",
    medal_name: str = "",
    medal_level: int = 0,
    medal_color: str = "",
    user_level: int = 0,
    is_vip: bool = False,
    color: str = "",
) -> DanmakuMessage:
    normalized_guard = _normalize_guard_level(guard_level)
    room_admin = bool(is_room_admin)
    admin = bool(is_admin or room_admin or normalized_guard)
    return DanmakuMessage(
        uid=_as_text(uid if uid is not None else ""),
        uname=uname,
        msg=msg,
        is_admin=admin,
        timestamp=timestamp,
        kind=kind,
        price=max(0.0, float(price or 0.0)),
        gift_num=max(0, int(gift_num or 0)),
        gift_name=gift_name,
        guard_level=normalized_guard,
        medal_name=medal_name,
        medal_level=max(0, int(medal_level or 0)),
        medal_color=medal_color,
        user_level=max(0, int(user_level or 0)),
        is_vip=bool(is_vip),
        is_room_admin=room_admin,
        color=color,
    )


GUARD_NAMES = {1: "总督", 2: "提督", 3: "舰长"}


def extract_danmaku(
    payload: dict[str, Any],
    admin_uids: Iterable[Any] | None = None,
) -> DanmakuMessage | None:
    """从 JSON 消息体中提取弹幕及直播间事件。"""
    if not isinstance(payload, dict):
        return None
    cmd = _as_text(payload.get("cmd"))
    admins = _normalize_admin_uids(admin_uids)

    if cmd.startswith("LIVE_OPEN_PLATFORM_DM"):
        data = _as_dict(payload.get("data"))
        if not data:
            return None
        user_info = _as_dict(data.get("user_info"))
        raw_uid = data.get("open_id")
        if raw_uid is None or raw_uid == "":
            raw_uid = data.get("uid")
        if raw_uid is None or raw_uid == "":
            raw_uid = user_info.get("uid")
        uid = _as_text(raw_uid if raw_uid is not None else "")
        uname = _first_text(data.get("uname"), data.get("user_name"), user_info.get("uname"))
        raw_msg = data.get("msg")
        if raw_msg is None:
            raw_msg = data.get("message")
        msg = _as_text(raw_msg)
        if not msg:
            return None
        medal_name, medal_level, medal_color = _extract_medal(data, user_info)
        guard_level = _parse_guard_level(data, user_info)
        is_room_admin = _extract_room_admin(uid, admins, data, user_info)
        return _build_message(
            uid=uid,
            uname=uname,
            msg=msg,
            timestamp=_extract_timestamp(payload, data),
            is_admin=is_room_admin or _to_bool(data.get("is_admin_flag")),
            is_room_admin=is_room_admin,
            guard_level=guard_level,
            medal_name=medal_name,
            medal_level=medal_level,
            medal_color=medal_color,
            user_level=_extract_user_level(data, user_info),
            is_vip=_extract_is_vip(data, user_info),
            color=_normalize_color(
                _first_present(data, "color", "danmaku_color"),
                white_as_empty=True,
            ),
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
        uid = _as_text(user[0] if user[0] is not None else "")
        uname = _as_text(user[1])
        is_room_admin = uid in admins or (
            len(user) > 2 and _to_bool(user[2])
        )
        guard_level = _normalize_guard_level(info[7]) if len(info) > 7 else 0
        medal_name, medal_level, medal_color = (
            _parse_medal(info[3]) if len(info) > 3 else ("", 0, "")
        )
        user_level = 0
        if len(info) > 4:
            raw_level = info[4]
            if isinstance(raw_level, (list, tuple)):
                user_level = _to_int(raw_level[0] if raw_level else 0, 0)
            else:
                user_level = _to_int(raw_level, 0)
        is_vip = False
        if len(user) > 3:
            raw_vip = user[3]
            if isinstance(raw_vip, (bool, int, float, str)):
                is_vip = _to_bool(raw_vip)
        color = ""
        if isinstance(info[0], (list, tuple)) and len(info[0]) > 3:
            color = _normalize_color(info[0][3], white_as_empty=True)
        fallback_timestamp = (
            info[0][4]
            if isinstance(info[0], (list, tuple)) and len(info[0]) > 4
            else None
        )
        return _build_message(
            uid=uid,
            uname=uname,
            msg=msg,
            timestamp=_extract_timestamp(payload, fallback=fallback_timestamp),
            is_admin=is_room_admin,
            is_room_admin=is_room_admin,
            guard_level=guard_level,
            medal_name=medal_name,
            medal_level=medal_level,
            medal_color=medal_color,
            user_level=user_level,
            is_vip=is_vip,
            color=color,
        )

    if cmd == "SUPER_CHAT_MESSAGE" or cmd.startswith("SUPER_CHAT_MESSAGE:"):
        data = _as_dict(payload.get("data"))
        if not data:
            return None
        user_info = _as_dict(data.get("user_info"))
        uid = _first_present(data, "uid")
        if uid is None:
            uid = _first_present(user_info, "uid")
        uname = _first_text(
            user_info.get("uname"),
            data.get("uname"),
            data.get("user_name"),
        )
        if not uname:
            return None
        msg = _first_text(data.get("message"), data.get("msg"), data.get("message_trans"))
        medal_name, medal_level, medal_color = _extract_medal(data, user_info)
        guard_level = _parse_guard_level(data, user_info)
        is_room_admin = _extract_room_admin(uid, admins, data, user_info)
        return _build_message(
            uid=uid,
            uname=uname,
            msg=msg,
            timestamp=_extract_timestamp(payload, data),
            kind="super_chat",
            is_admin=is_room_admin,
            is_room_admin=is_room_admin,
            guard_level=guard_level,
            price=_to_float(data.get("price"), 0.0),
            medal_name=medal_name,
            medal_level=medal_level,
            medal_color=medal_color,
            user_level=_extract_user_level(data, user_info),
            is_vip=_extract_is_vip(data, user_info),
        )

    if cmd == "SEND_GIFT" or cmd.startswith("SEND_GIFT:"):
        data = _as_dict(payload.get("data"))
        if not data:
            return None
        user_info = _as_dict(data.get("user_info"))
        uid = _first_present(data, "uid")
        if uid is None:
            uid = _first_present(user_info, "uid")
        uname = _first_text(
            data.get("uname"),
            data.get("username"),
            user_info.get("uname"),
        )
        gift_name = _first_text(
            data.get("giftName"),
            data.get("gift_name"),
            data.get("gift"),
        )
        if not uname or not gift_name:
            return None
        gift_num = _to_int(
            _first_present(data, "num", "gift_num"),
            1,
        )
        total_coin = _to_float(data.get("total_coin"), 0.0)
        unit_price = _to_float(data.get("price"), 0.0)
        if total_coin > 0:
            price = total_coin / 1000.0
        elif unit_price > 0:
            price = unit_price * max(gift_num, 1) / 1000.0
        else:
            price = 0.0
        medal_name, medal_level, medal_color = _extract_medal(data, user_info)
        guard_level = _parse_guard_level(data, user_info)
        is_room_admin = _extract_room_admin(uid, admins, data, user_info)
        return _build_message(
            uid=uid,
            uname=uname,
            msg="",
            timestamp=_extract_timestamp(payload, data),
            kind="gift",
            is_admin=is_room_admin,
            is_room_admin=is_room_admin,
            guard_level=guard_level,
            price=price,
            gift_num=gift_num,
            gift_name=gift_name,
            medal_name=medal_name,
            medal_level=medal_level,
            medal_color=medal_color,
            user_level=_extract_user_level(data, user_info),
            is_vip=_extract_is_vip(data, user_info),
        )

    if cmd.startswith("GUARD_BUY") or cmd.startswith("USER_TOAST_MSG"):
        data = _as_dict(payload.get("data"))
        if not data:
            return None
        user_info = _as_dict(data.get("user_info"))
        uid = _first_present(data, "uid")
        if uid is None:
            uid = _first_present(user_info, "uid")
        uname = _first_text(
            data.get("username"),
            data.get("uname"),
            user_info.get("uname"),
        )
        if not uname:
            return None
        guard_level = _parse_guard_level(data, user_info)
        gift_name = GUARD_NAMES.get(guard_level) or _first_text(
            data.get("gift_name"),
            data.get("giftName"),
            data.get("role_name"),
        )
        gift_num = _to_int(
            _first_present(data, "num", "gift_num"),
            1,
        )
        raw_price = _first_present(data, "price", "total_coin")
        price = max(0.0, _to_float(raw_price, 0.0) / 1000.0)
        medal_name, medal_level, medal_color = _extract_medal(data, user_info)
        is_room_admin = _extract_room_admin(uid, admins, data, user_info)
        return _build_message(
            uid=uid,
            uname=uname,
            msg="",
            timestamp=_extract_timestamp(payload, data),
            kind="guard",
            is_admin=is_room_admin,
            is_room_admin=is_room_admin,
            guard_level=guard_level,
            price=price,
            gift_num=gift_num,
            gift_name=gift_name,
            medal_name=medal_name,
            medal_level=medal_level,
            medal_color=medal_color,
            user_level=_extract_user_level(data, user_info),
            is_vip=_extract_is_vip(data, user_info),
        )

    if cmd == "INTERACT_WORD" or cmd.startswith("INTERACT_WORD:"):
        data = _as_dict(payload.get("data"))
        if not data:
            return None
        msg_type = _to_int(data.get("msg_type"), -1)
        if msg_type not in (1, 2):
            return None
        user_info = _as_dict(data.get("user_info"))
        uid = _first_present(data, "uid")
        if uid is None:
            uid = _first_present(user_info, "uid")
        uname = _first_text(
            data.get("uname"),
            data.get("user_name"),
            user_info.get("uname"),
        )
        if not uname:
            return None
        kind = "enter" if msg_type == 1 else "follow"
        msg = "进入直播间" if msg_type == 1 else "关注了直播间"
        medal_name, medal_level, medal_color = _extract_medal(data, user_info)
        guard_level = _parse_guard_level(data, user_info)
        is_room_admin = _extract_room_admin(uid, admins, data, user_info)
        return _build_message(
            uid=uid,
            uname=uname,
            msg=msg,
            timestamp=_extract_timestamp(payload, data),
            kind=kind,
            is_admin=is_room_admin,
            is_room_admin=is_room_admin,
            guard_level=guard_level,
            medal_name=medal_name,
            medal_level=medal_level,
            medal_color=medal_color,
            user_level=_extract_user_level(data, user_info),
            is_vip=_extract_is_vip(data, user_info),
        )

    if cmd.startswith("LIVE_OPEN_PLATFORM_GIFT"):
        data = _as_dict(payload.get("data"))
        if not data:
            return None
        user_info = _as_dict(data.get("user_info"))
        raw_uid = _first_present(data, "open_id", "uid")
        if raw_uid is None:
            raw_uid = _first_present(user_info, "uid")
        uname = _first_text(
            data.get("uname"),
            data.get("user_name"),
            user_info.get("uname"),
        )
        if not uname:
            return None
        gift_name = _first_text(
            data.get("gift_name"),
            data.get("giftName"),
            data.get("gift"),
        )
        gift_num = _to_int(
            _first_present(data, "num", "gift_num"),
            1,
        )
        raw_price = _first_present(data, "price", "gift_value")
        if raw_price is None or _to_float(raw_price, 0.0) <= 0:
            raw_price = data.get("gift_value")
        price = max(0.0, _to_float(raw_price, 0.0) / 1000.0)
        medal_name, medal_level, medal_color = _extract_medal(data, user_info)
        guard_level = _parse_guard_level(data, user_info)
        is_room_admin = _extract_room_admin(raw_uid, admins, data, user_info)
        return _build_message(
            uid=raw_uid,
            uname=uname,
            msg="",
            timestamp=_extract_timestamp(payload, data),
            kind="gift",
            is_admin=is_room_admin,
            is_room_admin=is_room_admin,
            guard_level=guard_level,
            price=price,
            gift_num=gift_num,
            gift_name=gift_name,
            medal_name=medal_name,
            medal_level=medal_level,
            medal_color=medal_color,
            user_level=_extract_user_level(data, user_info),
            is_vip=_extract_is_vip(data, user_info),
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
