from __future__ import annotations

import copy
import json
import os
import random
import re
import secrets
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote

import requests

from app.config import ConfigStore
from app.models import SongInfo

from .crypto import EAPI, SITE, eapi_encrypt, weapi_encrypt


_BROWSER_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Safari/605.1.15"
)
_EAPI_UA = (
    "Mozilla/5.0 (Windows NT 10.0; WOW64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Safari/537.36 Chrome/91.0.4472.164 "
    "NeteaseMusicDesktop/3.1.17.204416"
)
_DEVICE_ID_RE = re.compile(r"^[0-9A-F]{52}$")
_LONG_INT_DIGITS = 16


def _parse_int_preserving_long(raw: str) -> int | str:
    digits = raw[1:] if raw.startswith("-") else raw
    if len(digits) >= _LONG_INT_DIGITS:
        return raw
    return int(raw)


def parse_json_response(text: str) -> Any:
    if not text or not text.strip():
        return {}
    return json.loads(text, parse_int=_parse_int_preserving_long)


def _as_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


class NeteaseError(Exception):
    def __init__(self, message: str, code: int | None = None) -> None:
        super().__init__(message)
        self.code = _as_int(code)


class NeteaseClient:
    def __init__(
        self,
        store: ConfigStore | None = None,
        cookie_path: Path | str | None = None,
    ) -> None:
        self.store = store or ConfigStore()
        self.cookie_path = (
            Path(cookie_path)
            if cookie_path is not None
            else self.store.data_dir / "netease_session.json"
        )
        self._lock = threading.RLock()
        self._cookies: dict[str, str] = {}
        self._device_id = ""
        self._account: dict[str, str] | None = None
        self._qr_success: dict[str, dict[str, Any]] = {}
        self._session = requests.Session()
        self.session = self._session
        self._timeout = 10.0

        with self._lock:
            loaded = self._load_session()
            if not _DEVICE_ID_RE.fullmatch(self._device_id):
                self._device_id = self._new_device_id()
                loaded = False
            if not loaded:
                self._save_session()

    @staticmethod
    def _new_device_id() -> str:
        return "".join(secrets.choice("0123456789ABCDEF") for _ in range(52))

    def _load_session(self) -> bool:
        try:
            if not self.cookie_path.exists():
                return False
            raw = json.loads(self.cookie_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return False
        if not isinstance(raw, dict):
            return False

        cookies = raw.get("cookies")
        if isinstance(cookies, dict):
            self._cookies = {
                str(key): str(value)
                for key, value in cookies.items()
                if str(key) and value is not None
            }
        elif raw and all(isinstance(value, str) for value in raw.values()):
            # 兼容旧版直接保存 cookie 字典的格式
            self._cookies = {str(key): str(value) for key, value in raw.items() if str(key)}

        device = raw.get("deviceId") or raw.get("device_id") or ""
        if isinstance(device, str):
            self._device_id = device.strip().upper()
        return True

    def _save_session(self) -> None:
        with self._lock:
            payload = {"cookies": dict(self._cookies), "deviceId": self._device_id}
            try:
                self.cookie_path.parent.mkdir(parents=True, exist_ok=True)
                tmp = self.cookie_path.with_name(
                    f"{self.cookie_path.name}.{os.getpid()}.{threading.get_ident()}.tmp"
                )
                tmp.write_text(
                    json.dumps(payload, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
                os.replace(tmp, self.cookie_path)
            except OSError:
                pass

    def _cookie_header(self) -> str:
        return "; ".join(f"{key}={value}" for key, value in self._cookies.items())

    def _merge_cookie_pair(self, name: str, value: Any, *, expired: bool = False) -> bool:
        name = str(name or "").strip()
        if not name:
            return False
        if expired or value is None or str(value) == "":
            return self._cookies.pop(name, None) is not None
        text = str(value).strip()
        if len(text) >= 2 and text[0] == text[-1] == '"':
            text = text[1:-1]
        if self._cookies.get(name) == text:
            return False
        self._cookies[name] = text
        return True

    @staticmethod
    def _extract_set_cookie_lines(resp: Any) -> list[str]:
        lines: list[str] = []
        headers = getattr(resp, "headers", None)
        if headers is not None:
            get_all = getattr(headers, "get_all", None)
            values: Any = None
            if callable(get_all):
                try:
                    values = get_all("Set-Cookie")
                except Exception:
                    values = None
            if values is None and hasattr(headers, "get"):
                try:
                    values = headers.get("Set-Cookie") or headers.get("set-cookie")
                except Exception:
                    values = None
            if isinstance(values, (list, tuple)):
                lines.extend(str(item) for item in values if item)
            elif values:
                lines.extend(
                    part.strip()
                    for part in re.split(r",(?=\s*[^;,\s]+=)", str(values))
                    if part.strip()
                )

        raw = getattr(resp, "raw", None)
        raw_headers = getattr(raw, "headers", None) if raw is not None else None
        if raw_headers is not None:
            getlist = getattr(raw_headers, "getlist", None)
            if callable(getlist):
                try:
                    raw_values = getlist("Set-Cookie") or []
                except Exception:
                    raw_values = []
                if isinstance(raw_values, str):
                    raw_values = [raw_values]
                lines.extend(str(item) for item in raw_values if item)

        jar = getattr(resp, "cookies", None)
        if jar:
            try:
                items = jar.items()
            except Exception:
                items = []
            for name, value in items:
                if name:
                    lines.append(f"{name}={value}")

        deduped: list[str] = []
        seen: set[str] = set()
        for line in lines:
            if line not in seen:
                seen.add(line)
                deduped.append(line)
        return deduped

    def _merge_response_cookies(self, resp: Any) -> bool:
        changed = False
        for line in self._extract_set_cookie_lines(resp):
            first = line.split(";", 1)[0]
            if "=" not in first:
                continue
            name, value = first.split("=", 1)
            expired = False
            max_age = re.search(r";\s*max-age=(-?\d+)", line, re.IGNORECASE)
            if max_age is not None:
                try:
                    expired = int(max_age.group(1)) <= 0
                except ValueError:
                    expired = False
            if not expired and re.search(
                r";\s*expires=\s*thu,\s*01\s+jan\s+1970", line, re.IGNORECASE
            ):
                expired = True
            changed |= self._merge_cookie_pair(name, value, expired=expired)
        if changed:
            self._save_session()
        return changed

    def _merge_cookie_string(self, cookie_text: str) -> bool:
        changed = False
        attribute_names = {
            "path",
            "domain",
            "expires",
            "max-age",
            "samesite",
            "secure",
            "httponly",
        }
        for part in str(cookie_text).split(";"):
            part = part.strip()
            if not part or "=" not in part:
                continue
            name, value = part.split("=", 1)
            if name.strip().lower() in attribute_names:
                continue
            changed |= self._merge_cookie_pair(name, value)
        return changed

    def _merge_cookie_payload(self, data: dict[str, Any]) -> bool:
        changed = False
        candidates: list[Any] = [data.get("cookie"), data.get("cookies")]
        nested = data.get("data")
        if isinstance(nested, dict):
            candidates.extend([nested.get("cookie"), nested.get("cookies")])
        for candidate in candidates:
            if isinstance(candidate, str) and candidate.strip():
                changed |= self._merge_cookie_string(candidate)
            elif isinstance(candidate, dict):
                for name, value in candidate.items():
                    changed |= self._merge_cookie_pair(str(name), value)
        return changed

    def _play_report_allowed(self) -> bool:
        try:
            return bool(getattr(self.store.config, "netease_scrobble", False))
        except Exception:
            return False

    @staticmethod
    def _is_play_log_endpoint(url: str) -> bool:
        low = str(url or "").lower()
        return (
            "/clientlog/" in low
            or "clientlog3.music.163.com" in low
            or "/weblog" in low
        )

    def _request(self, method: str, url: str, **kwargs: Any) -> Any:
        if self._is_play_log_endpoint(url) and not self._play_report_allowed():
            raise NeteaseError("已开启「不上传播放记录」，已拦截向网易云上传听歌日志")
        kwargs.setdefault("timeout", self._timeout)
        with self._lock:
            try:
                resp = self._session.request(method, url, **kwargs)
            except requests.RequestException as exc:
                raise NeteaseError(f"网络请求失败: {exc}") from exc
            self._merge_response_cookies(resp)
        return resp

    def _decode_response(self, resp: Any) -> Any:
        text = getattr(resp, "text", None)
        if isinstance(text, str) and text.strip():
            try:
                return parse_json_response(text)
            except (json.JSONDecodeError, ValueError) as exc:
                raise NeteaseError(f"网易云响应解析失败: {exc}") from exc
        content = getattr(resp, "content", None)
        if isinstance(content, (bytes, bytearray)) and content.strip():
            try:
                return parse_json_response(bytes(content).decode("utf-8", errors="replace"))
            except (json.JSONDecodeError, ValueError) as exc:
                raise NeteaseError(f"网易云响应解析失败: {exc}") from exc
        json_method = getattr(resp, "json", None)
        if callable(json_method):
            try:
                return json_method()
            except Exception as exc:
                raise NeteaseError(f"网易云响应解析失败: {exc}") from exc
        return {}

    @staticmethod
    def _extract_message(data: Any) -> str:
        if not isinstance(data, dict):
            return ""
        for key in ("message", "msg", "error"):
            value = data.get(key)
            if value:
                return str(value).strip()
        return ""

    def _request_json(self, method: str, url: str, **kwargs: Any) -> dict[str, Any]:
        resp = self._request(method, url, **kwargs)
        status = _as_int(getattr(resp, "status_code", 200)) or 200
        try:
            data = self._decode_response(resp)
        except NeteaseError:
            if status >= 400:
                raise NeteaseError(f"HTTP 请求失败 ({status})", status)
            raise
        if status >= 400:
            code = _as_int(data.get("code")) if isinstance(data, dict) else None
            message = self._extract_message(data)
            detail = f": {message}" if message else ""
            raise NeteaseError(f"HTTP 请求失败 ({status}){detail}", code if code is not None else status)
        if not isinstance(data, dict):
            raise NeteaseError("网易云接口返回了非 JSON 对象")
        return data

    def _check_code(
        self,
        data: dict[str, Any],
        path: str,
        allowed: tuple[int, ...] = (200,),
    ) -> dict[str, Any]:
        if "code" not in data:
            return data
        code = _as_int(data.get("code"))
        if code is None:
            return data
        if code in allowed:
            return data
        message = self._extract_message(data) or "请求失败"
        raise NeteaseError(f"网易云接口 {path} 失败: {message} ({code})", code)

    def _build_eapi_header(self) -> dict[str, str]:
        now_ms = int(time.time() * 1000)
        header = {
            "osver": "Microsoft-Windows-10-Professional-build-19045-64bit",
            "deviceId": self._device_id,
            "os": "pc",
            "appver": "3.1.17.204416",
            "versioncode": "140",
            "mobilename": "",
            "buildver": str(int(time.time())),
            "resolution": "1920x1080",
            "channel": "netease",
            "requestId": f"{now_ms}_{random.randint(0, 999):04d}",
            "__csrf": self._cookies.get("__csrf", ""),
        }
        for key in ("MUSIC_U", "MUSIC_A", "NMTID"):
            value = self._cookies.get(key)
            if value:
                header[key] = value
        return header

    def _eapi(
        self,
        path: str,
        data: dict[str, Any] | None = None,
        allowed: tuple[int, ...] = (200,),
    ) -> dict[str, Any]:
        with self._lock:
            header = self._build_eapi_header()
            params = eapi_encrypt(path, data or {}, header)
            url = EAPI + path.replace("/api/", "/eapi/", 1)
            cookie_header = "; ".join(
                f"{quote(str(key), safe='')}={quote(str(value), safe='')}"
                for key, value in header.items()
            )
            result = self._request_json(
                "POST",
                url,
                headers={
                    "Content-Type": "application/x-www-form-urlencoded",
                    "User-Agent": _EAPI_UA,
                    "Cookie": cookie_header,
                },
                data={"params": params},
            )
            self._check_code(result, path, allowed)
            return result

    def _weapi(
        self,
        path: str,
        data: dict[str, Any] | None = None,
        allowed: tuple[int, ...] = (200,),
    ) -> dict[str, Any]:
        with self._lock:
            csrf = self._cookies.get("__csrf", "")
            payload = dict(data or {})
            payload["csrf_token"] = csrf
            encoded = weapi_encrypt(payload)
            url = f"{SITE}{path.replace('/api/', '/weapi/', 1)}?csrf_token={quote(csrf, safe='')}"
            headers = {
                "Content-Type": "application/x-www-form-urlencoded",
                "User-Agent": _BROWSER_UA,
                "Origin": SITE,
                "Referer": f"{SITE}/",
                "Accept": "*/*",
                "Accept-Language": "en-US,en;q=0.5",
            }
            cookie_header = self._cookie_header()
            if cookie_header:
                headers["Cookie"] = cookie_header
            result = self._request_json(
                "POST",
                url,
                headers=headers,
                data=encoded,
            )
            self._check_code(result, path, allowed)
            return result

    def _web(
        self,
        path: str,
        data: dict[str, Any] | None = None,
        method: str = "GET",
        allowed: tuple[int, ...] = (200,),
    ) -> dict[str, Any]:
        with self._lock:
            method = method.upper()
            headers = {
                "User-Agent": _BROWSER_UA,
                "Referer": f"{SITE}/",
            }
            cookie_header = self._cookie_header()
            if cookie_header:
                headers["Cookie"] = cookie_header
            kwargs: dict[str, Any] = {"headers": headers}
            if method == "GET":
                if data:
                    kwargs["params"] = data
            else:
                headers["Content-Type"] = "application/x-www-form-urlencoded"
                kwargs["data"] = data or {}
            result = self._request_json(method, f"{SITE}{path}", **kwargs)
            self._check_code(result, path, allowed)
            return result

    @staticmethod
    def _extract_unikey(data: dict[str, Any]) -> str:
        candidates: list[Any] = [data.get("unikey"), data.get("key")]
        nested = data.get("data")
        if isinstance(nested, dict):
            candidates.extend([nested.get("unikey"), nested.get("key")])
        for candidate in candidates:
            if candidate:
                text = str(candidate).strip()
                if text:
                    return text
        return ""

    def get_qr_key(self) -> str:
        with self._lock:
            last_error: NeteaseError | None = None
            try:
                data = self._eapi("/api/login/qrcode/unikey", {"type": 3}, allowed=(200,))
                key = self._extract_unikey(data)
                if key:
                    return key
                last_error = NeteaseError("网易云未返回二维码 unikey")
            except NeteaseError as exc:
                last_error = exc

            try:
                data = self._weapi("/api/login/qrcode/unikey", {"type": 3}, allowed=(200,))
                key = self._extract_unikey(data)
                if key:
                    return key
                last_error = NeteaseError(
                    "网易云未返回二维码 unikey",
                    last_error.code if last_error else None,
                )
            except NeteaseError as exc:
                last_error = exc

            code = last_error.code if last_error else None
            raise NeteaseError(f"获取网易云登录二维码失败: {last_error}", code) from last_error

    def get_qr_url(self, key: str) -> str:
        return f"{SITE}/login?codekey={quote(str(key), safe='')}"

    @staticmethod
    def _extract_qr_user(data: dict[str, Any]) -> dict[str, str]:
        source: dict[str, Any] = {}
        nested = data.get("data")
        if isinstance(nested, dict):
            source.update(nested)
        source.update(data)
        account = source.get("account")
        if isinstance(account, dict):
            source.update(account)
        profile = source.get("profile")
        if isinstance(profile, dict):
            source.update(profile)
        user_id = source.get("userId") or source.get("user_id") or source.get("id") or ""
        nickname = source.get("nickname") or source.get("name") or ""
        avatar = source.get("avatarUrl") or source.get("avatar_url") or source.get("avatar") or ""
        return {
            "user_id": str(user_id),
            "nickname": str(nickname),
            "avatar_url": str(avatar),
        }

    def check_qr_login(self, key: str) -> dict[str, Any]:
        key = str(key or "").strip()
        if not key:
            raise NeteaseError("二维码 key 不能为空")
        with self._lock:
            cached = self._qr_success.get(key)
            if cached is not None:
                if self._cookies.get("MUSIC_U") or self._cookies.get("MUSIC_A"):
                    return copy.deepcopy(cached)
                self._qr_success.pop(key, None)

            data = self._eapi(
                "/api/login/qrcode/client/login",
                {"key": key, "type": 3},
                allowed=(800, 801, 802, 803),
            )
            code = _as_int(data.get("code"))
            if code == 801:
                return {"status": "waiting"}
            if code == 802:
                return {
                    "status": "scanned",
                    "nickname": str(data.get("nickname") or data.get("uname") or ""),
                    "avatar": str(data.get("avatarUrl") or data.get("avatar") or ""),
                }
            if code == 800:
                return {"status": "expired"}
            if code == 803:
                if self._merge_cookie_payload(data):
                    self._save_session()
                user = self._extract_qr_user(data)
                if not (user.get("user_id") and user.get("nickname")):
                    try:
                        account = self.get_account()
                    except Exception:
                        account = None
                    if account:
                        user = {
                            "user_id": str(account.get("user_id") or user.get("user_id") or ""),
                            "nickname": str(account.get("nickname") or user.get("nickname") or ""),
                            "avatar_url": str(
                                account.get("avatar_url") or user.get("avatar_url") or ""
                            ),
                        }
                result = {
                    "status": "success",
                    "user": {
                        "user_id": str(user.get("user_id") or ""),
                        "nickname": str(user.get("nickname") or ""),
                        "avatar_url": str(user.get("avatar_url") or ""),
                    },
                    "cookie": self._cookie_header(),
                }
                self._qr_success[key] = copy.deepcopy(result)
                while len(self._qr_success) > 8:
                    self._qr_success.pop(next(iter(self._qr_success)))
                return result
            raise NeteaseError(f"网易云扫码登录返回了未知状态: {code}", code)

    def get_account(self) -> dict[str, str] | None:
        with self._lock:
            try:
                data = self._web("/api/nuser/account/get", {}, method="GET")
            except NeteaseError as exc:
                if exc.code in (301, 302, 401):
                    self._account = None
                    return None
                try:
                    data = self._web("/api/user/account", {}, method="POST")
                except NeteaseError as exc2:
                    if exc2.code in (301, 302, 401):
                        self._account = None
                        return None
                    raise

            profile = data.get("profile")
            if not isinstance(profile, dict):
                nested = data.get("data")
                profile = nested.get("profile") if isinstance(nested, dict) else None
            if not isinstance(profile, dict):
                self._account = None
                return None

            user_id = profile.get("userId") or profile.get("user_id") or profile.get("id")
            if not user_id:
                self._account = None
                return None
            account = {
                "user_id": str(user_id),
                "nickname": str(profile.get("nickname") or profile.get("name") or ""),
                "avatar_url": str(
                    profile.get("avatarUrl") or profile.get("avatar_url") or ""
                ),
            }
            self._account = account
            return dict(account)

    def is_logged_in(self) -> bool:
        with self._lock:
            return bool(
                self._cookies.get("MUSIC_U")
                or self._cookies.get("MUSIC_A")
                or self._account is not None
            )

    def logout(self) -> None:
        with self._lock:
            self._cookies.clear()
            self._account = None
            self._qr_success.clear()
            try:
                self._session.cookies.clear()
            except Exception:
                pass
            self._save_session()

    @staticmethod
    def _parse_duration(item: dict[str, Any]) -> float:
        raw = item.get("dt")
        if raw is None:
            raw = item.get("duration")
        try:
            value = float(raw or 0)
        except (TypeError, ValueError):
            value = 0.0
        if value <= 0:
            return 0.0
        if item.get("dt") is not None or value > 10000:
            return value / 1000.0
        return value

    def _parse_song(self, item: Any) -> SongInfo | None:
        if not isinstance(item, dict):
            return None
        sid = item.get("id")
        if sid is None or str(sid).strip() == "":
            return None
        name = str(item.get("name") or "").strip()

        artists_raw = item.get("ar")
        if not artists_raw:
            artists_raw = item.get("artists")
        if not artists_raw:
            artists_raw = item.get("artist")
        artist_names: list[str] = []
        if isinstance(artists_raw, list):
            for artist in artists_raw:
                if isinstance(artist, dict):
                    artist_name = artist.get("name")
                else:
                    artist_name = artist
                if artist_name:
                    artist_names.append(str(artist_name).strip())
        elif isinstance(artists_raw, dict):
            artist_name = artists_raw.get("name")
            if artist_name:
                artist_names.append(str(artist_name).strip())
        elif artists_raw:
            artist_names.append(str(artists_raw).strip())
        artist = " / ".join(name for name in dict.fromkeys(artist_names) if name)

        album_raw = item.get("al")
        if not isinstance(album_raw, dict) or not album_raw:
            album_raw = item.get("album")
        if not isinstance(album_raw, dict):
            album_raw = {}
        album = str(album_raw.get("name") or item.get("albumName") or "")
        cover_url = str(
            album_raw.get("picUrl")
            or album_raw.get("pic_url")
            or item.get("cover_url")
            or item.get("picUrl")
            or ""
        )
        return SongInfo(
            sid=str(sid),
            name=name,
            artist=artist,
            duration=self._parse_duration(item),
            album=album,
            cover_url=cover_url,
            platform="wy",
        )

    def search_song(self, keyword: str, limit: int = 5) -> list[SongInfo]:
        keyword = str(keyword or "").strip()
        limit_int = _as_int(limit)
        if limit_int is None:
            limit_int = 5
        if not keyword or limit_int <= 0:
            return []
        payload = {
            "s": keyword,
            "type": 1,
            "limit": limit_int,
            "offset": 0,
            "total": True,
        }
        with self._lock:
            try:
                data = self._web("/api/cloudsearch/pc", payload, method="POST", allowed=(200,))
            except NeteaseError as exc:
                try:
                    data = self._weapi("/api/cloudsearch/pc", payload, allowed=(200,))
                except NeteaseError as exc2:
                    raise exc2 from exc
            result = data.get("result")
            if not isinstance(result, dict):
                result = data
            songs = result.get("songs") if isinstance(result, dict) else None
            if not isinstance(songs, list):
                return []
            parsed = (self._parse_song(item) for item in songs[:limit_int])
            return [song for song in parsed if song is not None]

    @staticmethod
    def _extract_song_url(data: dict[str, Any]) -> str | None:
        items = data.get("data")
        if not isinstance(items, list) or not items:
            return None
        item = items[0]
        if not isinstance(item, dict):
            return None
        if item.get("freeTrialInfo") is not None:
            return None
        url = item.get("url")
        if not isinstance(url, str) or not url.strip():
            return None
        url = url.strip()
        if url.startswith("http://"):
            url = "https://" + url[len("http://"):]
        return url

    def get_song_url(self, song_id: str | int, level: str | None = None) -> str | None:
        sid = str(song_id or "").strip()
        if not sid:
            return None
        quality = str(level or "standard").strip() or "standard"
        payload = {
            "ids": f"[{sid}]",
            "level": quality,
            "encodeType": "mp3",
        }
        with self._lock:
            try:
                data = self._eapi(
                    "/api/song/enhance/player/url/v1",
                    payload,
                    allowed=(0, 200),
                )
            except NeteaseError:
                data = None
            if data is not None:
                url = self._extract_song_url(data)
                if url:
                    return url

            try:
                data = self._weapi(
                    "/api/song/enhance/player/url/v1",
                    payload,
                    allowed=(0, 200),
                )
            except NeteaseError:
                return None
            return self._extract_song_url(data)

    def report_play(
        self,
        song_id: str | int,
        duration_ms: float,
        seconds: int | None = None,
        ended: bool = False,
    ) -> bool:
        if not self._play_report_allowed():
            return False
        sid = str(song_id or "").strip()
        if not sid or not self._cookies.get("MUSIC_U"):
            return False

        from .ncbl import build_upload_payload

        with self._lock:
            level = str(self.store.config.play_quality or "standard")
            body, name, headers = build_upload_payload(
                self._cookies, self._device_id, sid, duration_ms, level, seconds, ended
            )
        for origin in ("https://clientlog3.music.163.com", SITE):
            url = origin + "/api/clientlog/encrypt/upload?multiupload=true"
            try:
                resp = requests.post(url, headers=headers, data=body, timeout=8, allow_redirects=False)
                if resp.status_code == 200:
                    data = resp.json()
                    if data.get("code") == 200 and name in ((data.get("data") or {}).get("successfiles") or []):
                        return True
            except Exception:
                continue
        return False

    def get_song_detail(self, song_ids: list[str | int]) -> list[SongInfo]:
        normalized: list[str] = []
        seen: set[str] = set()
        for raw_id in song_ids or []:
            sid = str(raw_id).strip()
            if sid and sid not in seen:
                seen.add(sid)
                normalized.append(sid)
        if not normalized:
            return []

        with self._lock:
            found: dict[str, SongInfo] = {}
            for start in range(0, len(normalized), 400):
                batch = normalized[start : start + 400]
                numeric: list[dict[str, int]] = []
                for sid in batch:
                    try:
                        numeric.append({"id": int(sid)})
                    except (TypeError, ValueError):
                        continue
                if not numeric:
                    continue
                c_value = json.dumps(numeric)
                ids_value = json.dumps([item["id"] for item in numeric])
                data: dict[str, Any] | None = None
                last_error: NeteaseError | None = None

                try:
                    data = self._web(
                        "/api/song/detail",
                        {"c": c_value},
                        method="POST",
                        allowed=(200,),
                    )
                except NeteaseError as exc:
                    last_error = exc
                    # 实测 /api/song/detail 的 POST c 参数会返回 400“参数错误”，
                    # 该端点使用 ids 参数可正常返回；保留 c 形式以兼容旧版接口。
                    if exc.code == 400:
                        try:
                            data = self._web(
                                "/api/song/detail",
                                {"ids": ids_value},
                                method="POST",
                                allowed=(200,),
                            )
                        except NeteaseError as ids_exc:
                            last_error = ids_exc

                if data is None:
                    try:
                        data = self._weapi(
                            "/api/song/detail",
                            {"c": c_value},
                            allowed=(200,),
                        )
                    except NeteaseError as exc2:
                        last_error = exc2

                if data is None:
                    try:
                        data = self._eapi(
                            "/api/v3/song/detail",
                            {"c": c_value},
                            allowed=(200,),
                        )
                    except NeteaseError as exc3:
                        last_error = exc3

                if data is None:
                    try:
                        data = self._weapi(
                            "/api/v3/song/detail",
                            {"c": c_value},
                            allowed=(200,),
                        )
                    except NeteaseError as exc4:
                        raise exc4 from last_error

                songs = data.get("songs")
                if not isinstance(songs, list):
                    nested = data.get("data")
                    songs = nested.get("songs") if isinstance(nested, dict) else None
                if not isinstance(songs, list):
                    continue
                for item in songs:
                    song = self._parse_song(item)
                    if song is not None:
                        found[song.sid] = song
            return [found[sid] for sid in normalized if sid in found]

    def _parse_playlist_tracks(self, playlist: dict[str, Any], limit: int) -> list[SongInfo]:
        raw_tracks = playlist.get("tracks")
        if not isinstance(raw_tracks, list):
            raw_tracks = []

        track_ids_raw = playlist.get("trackIds")
        track_ids: list[str] = []
        if isinstance(track_ids_raw, list):
            for entry in track_ids_raw:
                value = entry.get("id") if isinstance(entry, dict) else entry
                if value is not None and str(value).strip():
                    track_ids.append(str(value).strip())

        ordered_ids: list[str] = []
        if track_ids:
            ordered_ids = track_ids[:limit]
        else:
            for item in raw_tracks:
                if isinstance(item, dict) and item.get("id") is not None:
                    sid = str(item.get("id")).strip()
                    if sid:
                        ordered_ids.append(sid)
            ordered_ids = ordered_ids[:limit]

        tracks_map: dict[str, SongInfo] = {}
        for item in raw_tracks:
            song = self._parse_song(item)
            if song is not None:
                tracks_map[song.sid] = song

        missing = [sid for sid in ordered_ids if sid not in tracks_map]
        if missing:
            try:
                details = self.get_song_detail(missing)
            except NeteaseError:
                details = []
            for song in details:
                tracks_map[song.sid] = song

        result = [tracks_map[sid] for sid in ordered_ids if sid in tracks_map]
        if not result and not ordered_ids:
            parsed = (self._parse_song(item) for item in raw_tracks[:limit])
            result = [song for song in parsed if song is not None]
        return result

    def get_playlist_tracks(
        self,
        playlist_id: str | int,
        limit: int = 200,
    ) -> list[SongInfo]:
        pid = str(playlist_id or "").strip()
        limit_int = _as_int(limit)
        if limit_int is None:
            limit_int = 200
        if not pid or limit_int <= 0:
            return []

        with self._lock:
            last_error: NeteaseError | None = None
            detail_data: dict[str, Any] | None = None
            try:
                detail_data = self._web(
                    "/api/v6/playlist/detail",
                    {"id": pid, "n": 1000},
                    method="GET",
                    allowed=(200,),
                )
            except NeteaseError as exc:
                last_error = exc

            if detail_data is not None:
                playlist = detail_data.get("playlist")
                if not isinstance(playlist, dict):
                    if "tracks" in detail_data or "trackIds" in detail_data:
                        playlist = detail_data
                if isinstance(playlist, dict):
                    result = self._parse_playlist_tracks(playlist, limit_int)
                    if result:
                        return result
                    if not playlist.get("tracks") and not playlist.get("trackIds"):
                        return []

            try:
                fallback = self._weapi(
                    "/api/playlist/track/all",
                    {"id": pid, "limit": limit_int, "offset": 0},
                    allowed=(200,),
                )
            except NeteaseError as exc:
                if detail_data is not None:
                    return []
                raise exc from last_error

            songs = fallback.get("songs")
            if not isinstance(songs, list):
                playlist = fallback.get("playlist")
                songs = playlist.get("tracks") if isinstance(playlist, dict) else None
            if not isinstance(songs, list):
                return []
            parsed = (self._parse_song(item) for item in songs[:limit_int])
            return [song for song in parsed if song is not None]


    def get_lyric(self, song_id: str | int) -> str:
        """获取歌曲 LRC 歌词文本，失败返回空字符串。"""
        sid = str(song_id or "").strip()
        if not sid:
            return ""
        with self._lock:
            for method in ("_weapi", "_web"):
                func = getattr(self, method, None)
                if func is None:
                    continue
                try:
                    if method == "_web":
                        data = func("/api/song/lyric", {"id": sid, "lv": -1, "kv": -1}, method="GET", allowed=(200,))
                    else:
                        data = func("/api/song/lyric", {"id": sid, "lv": -1, "kv": -1}, allowed=(200,))
                    lrc = data.get("lrc") or {}
                    text = lrc.get("lyric")
                    if isinstance(text, str):
                        return text
                except Exception:
                    continue
        return ""


__all__ = ["NeteaseClient", "NeteaseError", "parse_json_response"]
