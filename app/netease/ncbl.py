from __future__ import annotations

import json
import math
import random
import secrets
import struct
import time
from typing import Any

from Crypto.Cipher import ChaCha20


_EAPI_UA = (
    "Mozilla/5.0 (Windows NT 10.0; WOW64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Safari/537.36 Chrome/91.0.4472.164 "
    "NeteaseMusicDesktop/3.1.17.204416"
)
_MOD = 0xFD90BD466FF9BC8A3FEC2FBCF263B90D5C564879FA5D7AAB89B31C1D5CB4139


def _le(value: int, size: int = 4) -> bytes:
    return (int(value) & ((1 << (size * 8)) - 1)).to_bytes(size, "little")


def _zstd_raw_frame(data: bytes) -> bytes:
    n = len(data)
    if n < 256:
        header = _le(32 + (n << 8), 2)
    else:
        header = _le(96 + ((n - 256) << 8), 3)
    block = _le((n << 3) | 1, 3)
    return b"\x28\xb5\x2f\xfd" + header + block + data


def encode_ncbl(meta: bytes, body: bytes, key: bytes, uuid: bytes, seq: int) -> bytes:
    n = len(body)
    if n + 10 > 32768 or len(meta) > 65461:
        raise ValueError("Record too large")
    packed = _zstd_raw_frame(body)

    k_bytes = bytearray(key[:32].ljust(32, b"\x00"))
    k_bytes[0] = min(k_bytes[0], 162)
    k_int = int.from_bytes(bytes(k_bytes), "big")
    v = k_int
    for _ in range(16):
        v = (v * v) % _MOD
    wrapped = ((v * k_int) % _MOD).to_bytes(32, "big")

    nonce = uuid[:12]
    counter = int.from_bytes(uuid[12:16], "little") >> 2

    cipher_meta = ChaCha20.new(key=wrapped, nonce=nonce)
    cipher_meta.seek(counter * 64)
    enc_meta = cipher_meta.encrypt(meta)

    cipher_body = ChaCha20.new(key=bytes(k_bytes), nonce=nonce)
    cipher_body.seek(counter * 64)
    enc_body = cipher_body.encrypt(packed)

    return b"".join(
        [
            b"NCBL",
            _le(3),
            _le(74 + len(meta), 2),
            uuid,
            wrapped,
            _le(seq),
            _le(seq),
            _le(len(packed) + 6),
            _le(0x4343, 2),
            _le(len(meta), 2),
            enc_meta,
            _le(len(packed), 2),
            _le(seq),
            enc_body,
        ]
    )


def build_play_record(
    song_id: str,
    duration_ms: float,
    quality: str = "exhigh",
    fee: int = 0,
    seconds: int | None = None,
    ended: bool = False,
    timestamp_ms: int | None = None,
) -> tuple[str, dict[str, Any]]:
    level = quality or "exhigh"
    sid = str(song_id)
    start = seconds is None
    ms = int(timestamp_ms if timestamp_ms is not None else time.time() * 1000)
    ref = f"[F:63][{ms}#{'933' if start else '616'}#3.1.17#204416#c9156c3][e][2]"
    indexes = (18, 12, 0, 5, 0) if start else (87, 81, 75, 69, 63)
    refs = [f"[F:26][s][{i}][_ai]" for i in indexes]
    if start:
        refs[2] = ref + "[8][cell_pc_main_tab_entrance:6|page_pc_main_tab][我喜欢的音乐:spm::|:::]"
    bitrate = {"standard": 128, "higher": 192, "exhigh": 320}.get(level, 999)

    record: dict[str, Any] = {
        "mode": "circulation",
        "download": 0,
        "alg": "",
        "status": "front",
        "id": sid,
        "bitrate": bitrate,
        "type": "song",
        "is_listentogether": 0,
        "source": "list",
        "is_heart": 0,
        "resource_ratio": "",
        "resource_time": max(0, int(math.trunc((duration_ms or 0) / 1000))),
        "musiceffect_id": "" if start else "1001",
        "app_mode": 2 if start else 1,
        "bitrate_level": level,
        "_addrefer": ref + (
            f"[23][cell_pc_songlist_song:2|page_pc_songlist_songflow|page_mine_like_music][{sid}:song:x:x|:::|{sid}:list::]"
            if start
            else f"[92][btn_pc_cover_play|cell_pc_songlist_song:6|page_pc_songlist_songflow|page_mine_like_music][:::|{sid}:song:x:x|{sid}:list::]"
        ),
        "_multirefers": refs,
        "vipType": "",
        "fee": int(fee or 0),
        "file": 4,
        "rightSource": 0,
        "sourceId": sid,
        "sourcetype": "track",
        "libra_abt": "",
        "channel": "netease",
        "curStartChannel": "",
    }
    if not start:
        record.update(
            {
                "time": max(0, int(seconds)),
                "realtime": max(0, int(seconds)),
                "end": "playend" if ended else "ui",
                "lyriceffect": "default",
                "displayMode": "classic",
            }
        )
    line = f"{ms // 1000}\x01{'_plv' if start else '_pld'}\x01" + json.dumps(
        record, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ) + "\n"
    return line, record


def build_upload_payload(
    cookies: dict[str, str],
    device_id: str,
    song_id: str,
    duration_ms: float,
    quality: str = "standard",
    seconds: int | None = None,
    ended: bool = False,
) -> tuple[bytes, str, dict[str, str]]:
    ms = int(time.time() * 1000)
    rand_hex = secrets.token_hex(3)
    meta = {
        "JSESSIONID-WYYY": cookies.get("JSESSIONID-WYYY", ""),
        "MUSIC_U": cookies.get("MUSIC_U", ""),
        "NMTID": cookies.get("NMTID", ""),
        "WEVNSM": "1.0.0",
        "WNMCID": cookies.get("WNMCID") or f"{rand_hex}.{ms}.01.0",
        "__csrf": cookies.get("__csrf", ""),
        "_iuqxldmzr_": "33",
        "_ntes_nnid": cookies.get("_ntes_nnid", ","),
        "_ntes_nuid": cookies.get("_ntes_nuid", ""),
        "appver": "3.1.17.204416",
        "channel": "netease",
        "clientSign": "",
        "deviceId": device_id,
        "mode": "",
        "ntes_kaola_ad": "1",
        "os": "pc",
        "osver": "Microsoft-Windows-10-Professional-build-19045-64bit",
    }
    cookie_parts = [
        f"{k}={v}" + ("; __remember_me=true" if k == "__csrf" else "") for k, v in meta.items()
    ]
    headers = {
        "Cookie": "; ".join(cookie_parts),
        "User-Agent": _EAPI_UA,
        "Referer": "https://music.163.com/di",
        "Accept-Language": "zh-CN,zh;q=0.8",
    }

    uuid = bytearray(secrets.token_bytes(16))
    uuid[6] = (uuid[6] & 15) | 64
    uuid[8] = (uuid[8] & 63) | 128
    line, _ = build_play_record(song_id, duration_ms, quality, 0, seconds, ended, ms)
    record_bytes = encode_ncbl(
        json.dumps(meta, separators=(",", ":")).encode("utf-8"),
        line.encode("utf-8"),
        secrets.token_bytes(32),
        bytes(uuid),
        int.from_bytes(secrets.token_bytes(2), "little"),
    )

    boundary = secrets.token_hex(16)
    name = f"op_{random.randint(10000, 99999)}_0_{random.randint(1, 2**31 - 1)}"
    body = b"".join(
        [
            (
                f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; "
                f"filename=\"{name}\"\r\nContent-Type: multipart/form-data\r\n\r\n"
            ).encode("utf-8"),
            record_bytes,
            f"\r\n--{boundary}--\r\n".encode("utf-8"),
        ]
    )
    headers["Content-Type"] = f"multipart/form-data; boundary={boundary}"
    return body, name, headers
