from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Any

import requests

from app.config import default_data_dir

APP_KEY = "dfca71928277209b"
APP_SEC = "b5475a8825547a4fc26c7d518eaaa02e"
USER_AGENT_TV = (
    "Mozilla/5.0 BiliDroid/2.0.1 (bbcallen@gmail.com) os/android model/android_hd "
    "mobi_app/android_hd build/2001100 channel/master innerVer/2001100 osVer/15 network/2"
)
USER_AGENT_WEB = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)
TRACE_ID = "11111111111111111111111111111111:1111111111111111:0:0"

AUTH_CODE_URL = "https://passport.bilibili.com/x/passport-tv-login/qrcode/auth_code"
POLL_URL = "https://passport.bilibili.com/x/passport-tv-login/qrcode/poll"
NAV_URL = "https://api.bilibili.com/x/web-interface/nav"
SPI_URL = "https://api.bilibili.com/x/frontend/finger/spi"
ROOM_OLD_URL = "https://api.live.bilibili.com/room/v1/Room/getRoomInfoOld"

MIXIN_KEY_ENC_TAB = [
    46, 47, 18, 2, 53, 8, 23, 32, 15, 50, 10, 31, 58, 3, 45, 35,
    27, 43, 5, 49, 33, 9, 42, 19, 29, 28, 14, 39, 12, 38, 41, 13,
    37, 48, 7, 16, 24, 55, 40, 61, 26, 17, 44, 1, 52, 34, 22, 25,
    54, 21, 56, 59, 6, 63, 57, 62, 11, 36, 20, 9, 2,
]


def generate_buvid() -> str:
    """按 PiliPlus LoginUtils.generateBuvid 生成 37 位 XY 开头设备标识。"""
    md5_str = hashlib.md5(secrets.token_bytes(16)).hexdigest().upper()
    return f"XY{md5_str[2]}{md5_str[12]}{md5_str[22]}{md5_str}"


def app_sign(
    params: dict[str, Any],
    ts: int | None = None,
    appkey: str = APP_KEY,
    appsec: str = APP_SEC,
) -> dict[str, str]:
    """B 站 App 参数签名（与 PiliPlus AppSign.appSign 一致）。"""
    out: dict[str, str] = {str(k): str(v) for k, v in params.items()}
    out["appkey"] = appkey
    out["ts"] = str(int(ts if ts is not None else time.time()))
    items = sorted(out.items(), key=lambda kv: kv[0])
    query = urllib.parse.urlencode(items, quote_via=urllib.parse.quote, safe="")
    out["sign"] = hashlib.md5((query + appsec).encode("utf-8")).hexdigest()
    return out


def wbi_sign(
    params: dict[str, Any],
    img_key: str,
    sub_key: str,
    wts: int | None = None,
) -> dict[str, Any]:
    """网页 WBI 接口签名。"""
    raw = "".join((img_key + sub_key)[i] for i in MIXIN_KEY_ENC_TAB if i < len(img_key + sub_key))
    mixin_key = raw[:32]
    signed: dict[str, str] = {}
    for key, value in params.items():
        cleaned = re.sub(r"[!'()*]", "", str(value))
        signed[str(key)] = cleaned
    signed["wts"] = str(int(wts if wts is not None else time.time()))
    items = sorted(signed.items(), key=lambda kv: kv[0])
    query = urllib.parse.urlencode(items)
    signed["w_rid"] = hashlib.md5((query + mixin_key).encode("utf-8")).hexdigest()
    return signed


def _safe_json(response: Any) -> dict[str, Any]:
    try:
        data = response.json()
    except Exception as exc:
        snippet = str(getattr(response, "text", "") or "")[:120]
        raise RuntimeError(f"B 站接口返回非 JSON 响应（HTTP {getattr(response, 'status_code', '?')}）：{snippet}") from exc
    if not isinstance(data, dict):
        raise RuntimeError("B 站接口返回格式异常")
    return data


class BiliWebLoginClient:
    """B 站 TV 扫码登录客户端（参考 PiliPlus）与 Cookie / WBI 辅助接口。"""

    def __init__(
        self,
        store: Any | None = None,
        session: Any | None = None,
        data_dir: str | Path | None = None,
        timeout: float = 10.0,
    ) -> None:
        if data_dir is not None:
            base = Path(data_dir)
        elif store is not None and getattr(store, "data_dir", None) is not None:
            base = Path(store.data_dir)
        else:
            base = default_data_dir()
        base.mkdir(parents=True, exist_ok=True)
        self._data_dir = base
        self._session_path = base / "bili_session.json"
        self.timeout = timeout
        self.session = session or requests.Session()
        if hasattr(self.session, "headers"):
            self.session.headers.update(
                {"User-Agent": USER_AGENT_WEB, "Referer": "https://www.bilibili.com/"}
            )
        self._lock = threading.RLock()
        self._buvid = generate_buvid()
        self._user: dict[str, Any] | None = None
        self._restore()

    def _tv_headers(self) -> dict[str, str]:
        with self._lock:
            buvid = self._buvid
        return {
            "buvid": buvid,
            "env": "prod",
            "app-key": "android_hd",
            "user-agent": USER_AGENT_TV,
            "x-bili-trace-id": TRACE_ID,
            "x-bili-aurora-eid": "",
            "x-bili-aurora-zone": "",
            "content-type": "application/x-www-form-urlencoded; charset=utf-8",
        }

    def _web_headers(self, referer: str = "https://www.bilibili.com/") -> dict[str, str]:
        return {
            "User-Agent": USER_AGENT_WEB,
            "Referer": referer,
            "Cookie": self._cookie_header(),
        }

    def _cookie_header(self) -> str:
        cookies = self.get_cookies()
        return "; ".join(f"{k}={v}" for k, v in cookies.items())

    def _restore(self) -> None:
        with self._lock:
            if not self._session_path.exists():
                return
            try:
                payload = json.loads(self._session_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                return
            buvid = payload.get("buvid")
            if buvid:
                self._buvid = str(buvid)
            cookies = payload.get("cookies") or {}
            if isinstance(cookies, dict):
                for name, value in cookies.items():
                    self._set_cookie(str(name), str(value))
            user = payload.get("user")
            if isinstance(user, dict) and user.get("user_id"):
                self._user = dict(user)

    def _set_cookie(self, name: str, value: str) -> None:
        try:
            self.session.cookies.set(name, value, domain=".bilibili.com", path="/")
        except Exception:
            try:
                self.session.cookies.set(name, value)
            except Exception:
                pass

    def _save_locked(self) -> None:
        with self._lock:
            tmp = self._session_path.with_suffix(".json.tmp")
            data = {
                "cookies": self.get_cookies(),
                "user": self._user,
                "buvid": self._buvid,
            }
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, self._session_path)

    # ------------------------------------------------------------------ 扫码登录
    def get_qr(self) -> dict[str, str]:
        signed = app_sign(
            {"local_id": "0", "platform": "android", "mobi_app": "android_hd"}
        )
        response = self.session.post(
            AUTH_CODE_URL,
            params=signed,
            headers=self._tv_headers(),
            timeout=self.timeout,
        )
        payload = _safe_json(response)
        if payload.get("code") != 0:
            msg = payload.get("message") or payload.get("msg") or "未知错误"
            raise RuntimeError(f"获取 B 站二维码失败：{msg}（code={payload.get('code')}）")
        data = payload.get("data") or {}
        auth_code = str(data.get("auth_code") or "")
        url = str(data.get("url") or "")
        if not auth_code or not url:
            raise RuntimeError("B 站二维码接口未返回有效 auth_code 或 url")
        return {"auth_code": auth_code, "url": url}

    def poll_qr(self, auth_code: str) -> dict[str, Any]:
        signed = app_sign({"auth_code": str(auth_code), "local_id": "0"})
        response = self.session.post(
            POLL_URL,
            params=signed,
            headers=self._tv_headers(),
            timeout=self.timeout,
        )
        payload = _safe_json(response)
        code = payload.get("code")
        msg = str(payload.get("message") or payload.get("msg") or "")

        if code == 0:
            data = payload.get("data") or {}
            cookie_info = data.get("cookie_info") or {}
            raw_cookies = cookie_info.get("cookies") or []
            extracted: dict[str, str] = {}
            for item in raw_cookies:
                if isinstance(item, dict) and item.get("name"):
                    extracted[str(item["name"])] = str(item.get("value") or "")
            with self._lock:
                for name, value in extracted.items():
                    self._set_cookie(name, value)
            user = self.get_account(force=True)
            if not user:
                uid = extracted.get("DedeUserID") or self.get_cookies().get("DedeUserID") or ""
                user = {
                    "user_id": str(uid),
                    "nickname": "B站用户",
                    "avatar_url": "",
                }
            with self._lock:
                self._user = dict(user)
                self._save_locked()
            return {"status": "success", "user": user}

        if code in (86039, 86101):
            return {"status": "waiting", "message": msg or "二维码尚未验证"}
        if code == 86090:
            return {"status": "scanned", "message": msg or "已扫码，待确认"}
        if code == 86038:
            return {"status": "expired", "message": msg or "二维码已过期"}
        return {"status": "error", "message": f"{msg or '未知错误'} (code={code})"}

    # ------------------------------------------------------------------ 账号与 Cookie
    def get_cookies(self) -> dict[str, str]:
        with self._lock:
            result: dict[str, str] = {}
            jar = self.session.cookies
            if hasattr(jar, "get_dict"):
                try:
                    result.update(jar.get_dict())
                except Exception:
                    pass
            try:
                for cookie in jar:
                    name = getattr(cookie, "name", None)
                    value = getattr(cookie, "value", None)
                    if name is not None and value is not None:
                        result[str(name)] = str(value)
            except TypeError:
                if isinstance(jar, dict):
                    result.update({str(k): str(v) for k, v in jar.items()})
            return result

    def is_logged_in(self) -> bool:
        return bool(self.get_cookies().get("SESSDATA"))

    def _fallback_user(self) -> dict[str, Any] | None:
        uid = str(self.get_cookies().get("DedeUserID") or "")
        if not uid:
            return None
        return {"user_id": uid, "nickname": "B站用户", "avatar_url": ""}

    def get_account(self, force: bool = False) -> dict[str, Any] | None:
        if not self.is_logged_in():
            return None
        with self._lock:
            if self._user and not force:
                return dict(self._user)

        try:
            response = self.session.get(
                NAV_URL,
                headers=self._web_headers("https://www.bilibili.com/"),
                timeout=self.timeout,
            )
            payload = _safe_json(response)
        except Exception:
            with self._lock:
                if self._user:
                    return dict(self._user)
            return self._fallback_user()

        data = payload.get("data") or {}
        if payload.get("code") == 0 and data.get("isLogin"):
            user = {
                "user_id": str(data.get("mid") or ""),
                "nickname": str(data.get("uname") or ""),
                "avatar_url": str(data.get("face") or ""),
            }
            with self._lock:
                self._user = dict(user)
                self._save_locked()
            return user

        return None

    def logout(self) -> None:
        with self._lock:
            try:
                self.session.cookies.clear()
            except Exception:
                pass
            self._user = None
            try:
                self._session_path.unlink(missing_ok=True)
            except OSError:
                pass
            self._buvid = generate_buvid()

    def get_buvid3(self) -> str:
        cookies = self.get_cookies()
        if cookies.get("buvid3"):
            return cookies["buvid3"]
        try:
            response = self.session.get(
                SPI_URL,
                headers=self._web_headers("https://www.bilibili.com/"),
                timeout=self.timeout,
            )
            payload = _safe_json(response)
            data = payload.get("data") or {}
            b3 = str(data.get("b_3") or "")
            b4 = str(data.get("b_4") or "")
            if b3:
                with self._lock:
                    self._set_cookie("buvid3", b3)
                    if b4:
                        self._set_cookie("buvid4", b4)
                    self._save_locked()
                return b3
        except Exception:
            pass
        return ""

    def get_my_live_room_id(self) -> str:
        mid = self.get_cookies().get("DedeUserID") or ""
        user = self.get_account()
        if user and user.get("user_id"):
            mid = str(user["user_id"])
        if not mid:
            return ""
        try:
            response = self.session.get(
                ROOM_OLD_URL,
                params={"mid": mid},
                headers=self._web_headers("https://live.bilibili.com/"),
                timeout=self.timeout,
            )
            payload = _safe_json(response)
            if payload.get("code") == 0:
                data = payload.get("data") or {}
                rid = data.get("roomid") or data.get("room_id")
                if data.get("roomStatus") == 1 and rid:
                    return str(rid)
        except Exception:
            pass
        return ""
