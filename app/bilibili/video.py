from __future__ import annotations

import re
from typing import Any

import requests

from .web_client import USER_AGENT_WEB, wbi_sign

VIEW_URL = "https://api.bilibili.com/x/web-interface/view"
PLAYURL_URL = "https://api.bilibili.com/x/player/playurl"
NAV_URL = "https://api.bilibili.com/x/web-interface/nav"
REFERER = "https://www.bilibili.com/"

BV_TABLE = "fZodR9XQDSUm21yCkr6zBqiveYah8bt4xsWpHnJE7jL5VG3guMTKNPAwcF"
BV_POSITIONS = (11, 10, 3, 8, 4, 6)
BV_XOR = 177451812
BV_ADD = 8728348608

_BV_RE = re.compile(r"\b(BV1[A-Za-z0-9]{9})\b", re.ASCII)
_BV_EXACT_RE = re.compile(r"BV1[A-Za-z0-9]{9}", re.ASCII)
_AV_RE = re.compile(r"\bav(\d+)\b", re.IGNORECASE | re.ASCII)
_P_RE = re.compile(r"(?:[?&]|\b)p=(\d+)\b", re.IGNORECASE | re.ASCII)
_BV_TR = {char: index for index, char in enumerate(BV_TABLE)}


class BiliVideoError(Exception):
    pass


def extract_bvid(text: str) -> str | None:
    if not isinstance(text, str) or not text:
        return None
    match = _BV_RE.search(text)
    return match.group(1) if match else None


def extract_p_index(text: str) -> int:
    if not isinstance(text, str) or not text:
        return 1
    match = _P_RE.search(text)
    if not match:
        return 1
    value = int(match.group(1))
    return value if value >= 1 else 1


def av_to_bv(aid: int | str) -> str:
    try:
        av = int(aid)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"无效的 AV 号：{aid}") from exc
    if av < 0:
        raise ValueError(f"无效的 AV 号：{aid}")
    value = (av ^ BV_XOR) + BV_ADD
    chars = list("BV1  4 1 7  ")
    for index, position in enumerate(BV_POSITIONS):
        chars[position] = BV_TABLE[(value // (58**index)) % 58]
    return "".join(chars)


def bv_to_av(bvid: str) -> int:
    candidate = bvid.strip() if isinstance(bvid, str) else ""
    if not candidate or not _BV_EXACT_RE.fullmatch(candidate):
        raise ValueError(f"无效的 BV 号：{bvid}")
    value = 0
    for index, position in enumerate(BV_POSITIONS):
        char = candidate[position]
        if char not in _BV_TR:
            raise ValueError(f"无效的 BV 号：{bvid}")
        value += _BV_TR[char] * (58**index)
    return (value - BV_ADD) ^ BV_XOR


def _to_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _ensure_https(url: Any) -> str:
    value = str(url or "").strip()
    if not value:
        return ""
    if value.startswith("//"):
        return f"https:{value}"
    if value.lower().startswith("http://"):
        return f"https://{value[7:]}"
    return value


def _extract_wbi_key(url: str) -> str:
    filename = url.rsplit("/", 1)[-1].split("?", 1)[0]
    return filename.split(".", 1)[0]


def _backup_url(item: dict[str, Any]) -> str:
    backups = item.get("backup_url")
    if backups is None:
        backups = item.get("backupUrl")
    if isinstance(backups, list) and backups:
        return _ensure_https(backups[0])
    if isinstance(backups, str):
        return _ensure_https(backups)
    return ""


class BiliVideoClient:
    def __init__(
        self,
        bili_login: Any | None = None,
        session: Any | None = None,
        timeout: float = 10.0,
    ) -> None:
        self.bili_login = bili_login
        self.timeout = timeout
        if session is not None:
            self.session = session
        elif bili_login is not None and getattr(bili_login, "session", None) is not None:
            self.session = bili_login.session
        else:
            self.session = requests.Session()

    def _headers(self) -> dict[str, str]:
        headers = {
            "User-Agent": USER_AGENT_WEB,
            "Referer": REFERER,
        }
        if self.bili_login is None:
            return headers
        getter = getattr(self.bili_login, "get_cookies", None)
        if not callable(getter):
            return headers
        try:
            raw_cookies = getter() or {}
            cookies = dict(raw_cookies) if raw_cookies else {}
        except Exception:
            cookies = {}
        if cookies:
            headers["Cookie"] = "; ".join(f"{key}={value}" for key, value in cookies.items())
        return headers

    def _get_json(self, url: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        try:
            response = self.session.get(
                url,
                params=params,
                headers=self._headers(),
                timeout=self.timeout,
            )
        except Exception as exc:
            raise BiliVideoError(f"请求 B 站接口失败：{exc}") from exc
        if isinstance(response, dict):
            return response
        try:
            payload = response.json()
        except Exception as exc:
            try:
                snippet = str(getattr(response, "text", "") or "")[:120]
            except Exception:
                snippet = ""
            status = getattr(response, "status_code", "?")
            raise BiliVideoError(
                f"B 站接口返回非 JSON 响应（HTTP {status}）：{snippet}"
            ) from exc
        if not isinstance(payload, dict):
            raise BiliVideoError("B 站接口返回格式异常")
        return payload

    def _get_wbi_keys(self) -> tuple[str, str] | None:
        try:
            payload = self._get_json(NAV_URL)
        except Exception:
            return None
        data = payload.get("data")
        if not isinstance(data, dict):
            return None
        wbi_img = data.get("wbi_img")
        if not isinstance(wbi_img, dict):
            return None
        img_key = _extract_wbi_key(str(wbi_img.get("img_url") or ""))
        sub_key = _extract_wbi_key(str(wbi_img.get("sub_url") or ""))
        if not img_key or not sub_key:
            return None
        return img_key, sub_key

    def get_video_info(self, bvid: str, p: int = 1) -> dict[str, Any]:
        payload = self._get_json(VIEW_URL, params={"bvid": bvid})
        code = payload.get("code")
        if code != 0:
            message = payload.get("message") or payload.get("msg") or "未知错误"
            raise BiliVideoError(f"获取视频信息失败：{message}（code={code}）")

        data = payload.get("data")
        if not isinstance(data, dict):
            raise BiliVideoError("获取视频信息失败：返回数据为空")
        try:
            page_no = int(p)
        except (TypeError, ValueError):
            page_no = 1
        if page_no < 1:
            raise BiliVideoError("分 P 序号必须大于等于 1")

        pages = data.get("pages")
        if not isinstance(pages, list):
            pages = []
        cid = data.get("cid")
        duration_raw = data.get("duration")
        if pages:
            count = len(pages)
            if page_no > count:
                raise BiliVideoError(f"该视频只有 {count} 分 P")
            selected = pages[page_no - 1]
            if isinstance(selected, dict):
                if selected.get("cid") is not None:
                    cid = selected.get("cid")
                if selected.get("duration") is not None and (
                    count > 1 or duration_raw is None
                ):
                    duration_raw = selected.get("duration")
        elif page_no > 1:
            raise BiliVideoError("该视频只有 1 分 P")

        if cid is None:
            raise BiliVideoError("获取视频信息失败：缺少分 P cid")

        owner = data.get("owner")
        if not isinstance(owner, dict):
            owner = {}
        return {
            "bvid": str(data.get("bvid") or bvid),
            "aid": data.get("aid"),
            "title": str(data.get("title") or ""),
            "desc": str(data.get("desc") or ""),
            "duration": _to_int(duration_raw),
            "pic": _ensure_https(data.get("pic")),
            "owner_name": str(owner.get("name") or ""),
            "owner_mid": owner.get("mid"),
            "cid": cid,
            "p": page_no,
        }

    @staticmethod
    def _parse_dash_audio(data: Any) -> dict[str, Any] | None:
        if not isinstance(data, dict):
            return None
        dash = data.get("dash")
        if not isinstance(dash, dict):
            return None
        audio = dash.get("audio")
        if not isinstance(audio, list):
            return None
        tracks: list[dict[str, Any]] = []
        for item in audio:
            if not isinstance(item, dict):
                continue
            url = item.get("base_url") or item.get("baseUrl")
            if str(url or "").strip():
                tracks.append(item)
        if not tracks:
            return None
        mp4a_tracks = [
            item for item in tracks if "mp4a.40" in str(item.get("codecs") or "").lower()
        ]
        candidates = mp4a_tracks or tracks
        selected = max(candidates, key=lambda item: _to_int(item.get("bandwidth")))
        url = _ensure_https(selected.get("base_url") or selected.get("baseUrl"))
        return {
            "url": url,
            "backup_url": _backup_url(selected),
            "id": _to_int(selected.get("id")),
            "bandwidth": _to_int(selected.get("bandwidth")),
        }

    @staticmethod
    def _parse_durl_audio(data: Any) -> dict[str, Any] | None:
        if not isinstance(data, dict):
            return None
        durl = data.get("durl")
        if not isinstance(durl, list) or not durl:
            return None
        first = durl[0]
        if not isinstance(first, dict):
            return None
        url = _ensure_https(first.get("url"))
        if not url:
            return None
        return {
            "url": url,
            "backup_url": _backup_url(first),
            "id": 0,
            "bandwidth": 0,
        }

    def get_audio_url(self, bvid: str, cid: int, p: int = 1) -> dict[str, Any]:
        base_params: dict[str, Any] = {
            "bvid": bvid,
            "cid": cid,
            "qn": 64,
            "fnval": 16,
            "fnver": 0,
            "fourk": 1,
        }
        wbi_keys = self._get_wbi_keys()
        if wbi_keys is not None:
            request_params = wbi_sign(base_params, wbi_keys[0], wbi_keys[1])
        else:
            request_params = dict(base_params)

        payload = self._get_json(PLAYURL_URL, params=request_params)
        if payload.get("code") == -352 and wbi_keys is not None:
            payload = self._get_json(PLAYURL_URL, params=dict(base_params))

        result = self._parse_dash_audio(payload.get("data"))
        if result is not None:
            return result

        legacy_params = dict(base_params)
        legacy_params["fnval"] = 0
        legacy_payload = self._get_json(PLAYURL_URL, params=legacy_params)
        result = self._parse_durl_audio(legacy_payload.get("data"))
        if result is not None:
            return result

        raise BiliVideoError("未能获取音频流，可能需要登录或该视频无播放权限")

    def resolve(self, text: str) -> dict[str, Any]:
        raw = text if isinstance(text, str) else ""
        bvid = extract_bvid(raw)
        if bvid is None:
            av_match = _AV_RE.search(raw)
            if av_match:
                try:
                    bvid = av_to_bv(int(av_match.group(1)))
                except (TypeError, ValueError):
                    bvid = None
        if bvid is None:
            raise BiliVideoError("请发送有效的 B 站视频 BV 号，例如：点播 BV1xx411c7mD")

        p = extract_p_index(raw)
        info = self.get_video_info(bvid, p=p)
        audio = self.get_audio_url(bvid, info["cid"], p=p)
        return {
            "bvid": info.get("bvid") or bvid,
            "cid": info.get("cid"),
            "p": info.get("p", p),
            "title": info.get("title", ""),
            "artist": info.get("owner_name", ""),
            "duration": info.get("duration", 0),
            "cover_url": info.get("pic", ""),
            "url": audio.get("url", ""),
            "backup_url": audio.get("backup_url", ""),
            "aid": info.get("aid"),
        }
