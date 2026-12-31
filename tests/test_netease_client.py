from __future__ import annotations

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
import requests

from app.config import ConfigStore
from app.models import SongInfo
from app.netease.client import NeteaseClient, NeteaseError
from app.netease.crypto import eapi_decrypt_payload


class FakeHeaders:
    def __init__(self, set_cookies: list[str] | None = None) -> None:
        self._set_cookies = list(set_cookies or [])

    def get_all(self, name: str) -> list[str]:
        if name.lower() == "set-cookie":
            return list(self._set_cookies)
        return []

    def get(self, name: str, default: Any = None) -> Any:
        if name.lower() == "set-cookie" and self._set_cookies:
            return ", ".join(self._set_cookies)
        return default


class FakeRawHeaders:
    def __init__(self, set_cookies: list[str]) -> None:
        self._set_cookies = list(set_cookies)

    def getlist(self, name: str) -> list[str]:
        if name.lower() == "set-cookie":
            return list(self._set_cookies)
        return []


class FakeRaw:
    def __init__(self, set_cookies: list[str]) -> None:
        self.headers = FakeRawHeaders(set_cookies)


class FakeResponse:
    def __init__(
        self,
        payload: dict[str, Any] | None = None,
        *,
        text: str | None = None,
        status_code: int = 200,
        set_cookies: list[str] | None = None,
        headers: Any = None,
        raw_only: bool = False,
    ) -> None:
        if text is None:
            text = json.dumps(payload, ensure_ascii=False) if payload is not None else ""
        self.text = text
        self.content = text.encode("utf-8")
        self.status_code = status_code
        self.cookies: dict[str, str] = {}
        self.headers = headers if headers is not None else FakeHeaders(set_cookies)
        self.raw = FakeRaw(set_cookies or []) if raw_only else None


class FakeSession:
    def __init__(
        self,
        responses: list[Any],
        *,
        delay: float = 0.0,
    ) -> None:
        self.responses = list(responses)
        self.calls: list[dict[str, Any]] = []
        self.cookies: dict[str, str] = {}
        self.delay = delay
        self.active = 0
        self.max_active = 0
        self._guard = threading.Lock()

    def request(self, method: str, url: str, **kwargs: Any) -> Any:
        with self._guard:
            self.active += 1
            self.max_active = max(self.max_active, self.active)
        try:
            if self.delay:
                time.sleep(self.delay)
            with self._guard:
                self.calls.append(
                    {"method": method, "url": url, "kwargs": kwargs}
                )
                if not self.responses:
                    raise AssertionError(f"未预期的网络请求: {method} {url}")
                response = self.responses.pop(0)
            if isinstance(response, BaseException):
                raise response
            if callable(response):
                return response(method, url, kwargs)
            return response
        finally:
            with self._guard:
                self.active -= 1


def make_client(
    tmp_path: Path,
    responses: list[Any],
    *,
    delay: float = 0.0,
) -> tuple[NeteaseClient, FakeSession]:
    store = ConfigStore(tmp_path / "data")
    client = NeteaseClient(store)
    fake = FakeSession(responses, delay=delay)
    client._session = fake
    client.session = fake
    client._timeout = 0.05
    return client, fake


def read_session(tmp_path: Path) -> dict[str, Any]:
    path = tmp_path / "data" / "netease_session.json"
    return json.loads(path.read_text(encoding="utf-8"))


def test_get_qr_key_eapi_payload_and_fallback(tmp_path: Path) -> None:
    client, fake = make_client(tmp_path, [FakeResponse({"code": 200, "unikey": "qr-key-1"})])
    assert client.get_qr_key() == "qr-key-1"
    assert len(fake.calls) == 1
    call = fake.calls[0]
    assert call["method"] == "POST"
    assert call["url"] == "https://interfacepc.music.163.com/eapi/login/qrcode/unikey"
    params = call["kwargs"]["data"]["params"]
    path, payload = eapi_decrypt_payload(params)
    assert path == "/api/login/qrcode/unikey"
    assert payload["type"] == 3
    assert payload["e_r"] is False
    header = payload["header"]
    assert header["os"] == "pc"
    assert header["appver"] == "3.1.17.204416"
    assert header["deviceId"] == client._device_id
    assert len(header["deviceId"]) == 52
    assert header["deviceId"] == header["deviceId"].upper()

    fallback_client, fallback_fake = make_client(
        tmp_path / "fallback",
        [
            FakeResponse({"code": 400, "message": "eapi failed"}),
            FakeResponse({"code": 200, "unikey": "qr-key-2"}),
        ],
    )
    assert fallback_client.get_qr_key() == "qr-key-2"
    assert len(fallback_fake.calls) == 2
    assert fallback_fake.calls[0]["url"].endswith("/eapi/login/qrcode/unikey")
    weapi_call = fallback_fake.calls[1]
    assert weapi_call["url"].startswith(
        "https://music.163.com/weapi/login/qrcode/unikey?csrf_token="
    )
    assert set(weapi_call["kwargs"]["data"]) == {"params", "encSecKey"}


def test_get_qr_key_failure_raises_with_code(tmp_path: Path) -> None:
    client, fake = make_client(
        tmp_path,
        [
            FakeResponse({"code": 400, "message": "bad request"}),
            FakeResponse({"code": 401, "message": "unauthorized"}),
        ],
    )
    with pytest.raises(NeteaseError) as exc_info:
        client.get_qr_key()
    assert exc_info.value.code == 401
    assert len(fake.calls) == 2


def test_get_qr_url(tmp_path: Path) -> None:
    client = NeteaseClient(store=ConfigStore(tmp_path / "data"))
    assert client.get_qr_url("abc123") == "https://music.163.com/login?codekey=abc123"


def test_check_qr_login_statuses_801_802_800(tmp_path: Path) -> None:
    client, fake = make_client(
        tmp_path,
        [
            FakeResponse({"code": 801}),
            FakeResponse(
                {
                    "code": 802,
                    "nickname": "扫码用户",
                    "avatarUrl": "https://example.com/avatar.jpg",
                }
            ),
            FakeResponse({"code": 800}),
        ],
    )

    assert client.check_qr_login("key-801") == {"status": "waiting"}
    assert client.check_qr_login("key-802") == {
        "status": "scanned",
        "nickname": "扫码用户",
        "avatar": "https://example.com/avatar.jpg",
    }
    assert client.check_qr_login("key-800") == {"status": "expired"}
    assert len(fake.calls) == 3

    for call, expected_key in zip(fake.calls, ["key-801", "key-802", "key-800"]):
        path, payload = eapi_decrypt_payload(call["kwargs"]["data"]["params"])
        assert path == "/api/login/qrcode/client/login"
        assert payload["key"] == expected_key
        assert payload["type"] == 3


def test_check_qr_login_803_saves_set_cookie_and_persists(tmp_path: Path) -> None:
    payload = {
        "code": 803,
        "userId": "1234567890123456789",
        "nickname": "测试用户",
        "avatarUrl": "https://example.com/a.jpg",
    }
    set_cookies = [
        "MUSIC_U=music_u_value; Path=/; Max-Age=3600",
        "__csrf=csrf_value; Path=/",
        "NMTID=ntid_value; Path=/",
    ]
    client, fake = make_client(
        tmp_path,
        [FakeResponse(payload, set_cookies=set_cookies)],
    )

    result = client.check_qr_login("key-803")

    assert result["status"] == "success"
    assert result["user"] == {
        "user_id": "1234567890123456789",
        "nickname": "测试用户",
        "avatar_url": "https://example.com/a.jpg",
    }
    assert "MUSIC_U=music_u_value" in result["cookie"]
    assert "__csrf=csrf_value" in result["cookie"]
    assert "NMTID=ntid_value" in result["cookie"]
    assert len(fake.calls) == 1

    session = read_session(tmp_path)
    assert session["cookies"] == {
        "MUSIC_U": "music_u_value",
        "__csrf": "csrf_value",
        "NMTID": "ntid_value",
    }
    device_id = session["deviceId"]
    assert len(device_id) == 52
    assert device_id == device_id.upper()
    assert all(ch in "0123456789ABCDEF" for ch in device_id)

    reloaded = NeteaseClient(store=ConfigStore(tmp_path / "data"))
    assert reloaded.is_logged_in() is True
    assert reloaded._device_id == device_id
    assert "MUSIC_U=music_u_value" in reloaded._cookie_header()


def test_check_qr_login_803_merges_raw_set_cookie_and_json_cookie(tmp_path: Path) -> None:
    payload = {
        "code": 803,
        "profile": {
            "userId": "999",
            "nickname": "JSON用户",
            "avatarUrl": "https://example.com/json.jpg",
        },
        "cookie": "MUSIC_U=from_json; NMTID=nt_from_json; Path=/",
    }
    client, _fake = make_client(
        tmp_path,
        [
            FakeResponse(
                payload,
                set_cookies=["__csrf=from_header; Path=/"],
                raw_only=True,
            )
        ],
    )

    result = client.check_qr_login("key-json-cookie")

    assert result["status"] == "success"
    assert result["user"]["nickname"] == "JSON用户"
    assert "MUSIC_U=from_json" in result["cookie"]
    assert "__csrf=from_header" in result["cookie"]
    assert "NMTID=nt_from_json" in result["cookie"]
    assert read_session(tmp_path)["cookies"] == {
        "__csrf": "from_header",
        "MUSIC_U": "from_json",
        "NMTID": "nt_from_json",
    }


def test_check_qr_login_803_fetches_account_when_user_missing(tmp_path: Path) -> None:
    client, fake = make_client(
        tmp_path,
        [
            FakeResponse(
                {"code": 803},
                set_cookies=["MUSIC_U=music_u; Path=/"],
            ),
            FakeResponse(
                {
                    "code": 200,
                    "profile": {
                        "userId": "456",
                        "nickname": "账号用户",
                        "avatarUrl": "https://example.com/account.jpg",
                    },
                }
            ),
        ],
    )

    result = client.check_qr_login("key-account")

    assert result["status"] == "success"
    assert result["user"] == {
        "user_id": "456",
        "nickname": "账号用户",
        "avatar_url": "https://example.com/account.jpg",
    }
    assert len(fake.calls) == 2
    assert fake.calls[1]["url"].endswith("/api/nuser/account/get")


def test_qr_success_cache_repeats_without_request_and_new_key_works(tmp_path: Path) -> None:
    client, fake = make_client(
        tmp_path,
        [
            FakeResponse(
                {
                    "code": 803,
                    "userId": "1",
                    "nickname": "缓存用户",
                    "avatarUrl": "https://example.com/1.jpg",
                },
                set_cookies=["MUSIC_U=music_u; Path=/"],
            ),
            FakeResponse({"code": 801}),
        ],
    )

    first = client.check_qr_login("same-key")
    second = client.check_qr_login("same-key")
    assert first == second
    assert len(fake.calls) == 1

    new_result = client.check_qr_login("new-key")
    assert new_result == {"status": "waiting"}
    assert len(fake.calls) == 2


def test_account_cookie_merge_logout_and_no_profile(tmp_path: Path) -> None:
    client, fake = make_client(
        tmp_path,
        [
            FakeResponse(
                {
                    "code": 200,
                    "profile": {
                        "userId": "789",
                        "nickname": "账号",
                        "avatarUrl": "https://example.com/u.jpg",
                    },
                },
                set_cookies=["__csrf=account_csrf; Path=/"],
            )
        ],
    )

    account = client.get_account()
    assert account == {
        "user_id": "789",
        "nickname": "账号",
        "avatar_url": "https://example.com/u.jpg",
    }
    assert read_session(tmp_path)["cookies"]["__csrf"] == "account_csrf"
    assert client.is_logged_in() is True
    assert len(fake.calls) == 1
    assert fake.calls[0]["method"] == "GET"
    assert fake.calls[0]["url"].endswith("/api/nuser/account/get")

    device_id = read_session(tmp_path)["deviceId"]
    client.logout()
    assert client.is_logged_in() is False
    session = read_session(tmp_path)
    assert session["cookies"] == {}
    assert session["deviceId"] == device_id

    no_profile_client, _ = make_client(
        tmp_path / "no_profile",
        [FakeResponse({"code": 200, "profile": None})],
    )
    assert no_profile_client.get_account() is None
    assert no_profile_client.is_logged_in() is False


def test_search_song_parses_fields_and_long_ids(tmp_path: Path) -> None:
    raw_text = (
        '{"code":200,"result":{"songs":['
        '{"id":1234567890123456789,"name":"七里香",'
        '"ar":[{"name":"周杰伦"},{"name":"方文山"}],'
        '"al":{"name":"七里香","picUrl":"https://example.com/cover.jpg"},'
        '"dt":299000},'
        '{"id":222,"name":"晴天","artists":[{"name":"周杰伦"}],'
        '"album":{"name":"叶惠美"},"duration":269000}'
        "]}}"
    )
    client, fake = make_client(tmp_path, [FakeResponse(text=raw_text)])

    songs = client.search_song("周杰伦", limit=5)

    assert len(songs) == 2
    assert all(isinstance(song, SongInfo) for song in songs)
    first = songs[0]
    assert first.sid == "1234567890123456789"
    assert first.name == "七里香"
    assert first.artist == "周杰伦 / 方文山"
    assert first.album == "七里香"
    assert first.cover_url == "https://example.com/cover.jpg"
    assert first.duration == pytest.approx(299.0)
    assert first.platform == "wy"
    assert songs[1].sid == "222"
    assert songs[1].artist == "周杰伦"
    assert songs[1].album == "叶惠美"
    assert songs[1].duration == pytest.approx(269.0)

    assert len(fake.calls) == 1
    call = fake.calls[0]
    assert call["method"] == "POST"
    assert call["url"] == "https://music.163.com/api/cloudsearch/pc"
    assert call["kwargs"]["data"] == {
        "s": "周杰伦",
        "type": 1,
        "limit": 5,
        "offset": 0,
        "total": True,
    }


def test_search_song_falls_back_to_weapi(tmp_path: Path) -> None:
    client, fake = make_client(
        tmp_path,
        [
            FakeResponse({"code": 500, "message": "web failed"}),
            FakeResponse(
                {
                    "code": 200,
                    "result": {
                        "songs": [
                            {
                                "id": 42,
                                "name": "回退歌曲",
                                "ar": [{"name": "歌手"}],
                                "al": {"name": "专辑"},
                                "dt": 1000,
                            }
                        ]
                    },
                }
            ),
        ],
    )

    songs = client.search_song("回退")

    assert len(songs) == 1
    assert songs[0].sid == "42"
    assert len(fake.calls) == 2
    weapi_call = fake.calls[1]
    assert weapi_call["url"].startswith(
        "https://music.163.com/weapi/cloudsearch/pc?csrf_token="
    )
    assert set(weapi_call["kwargs"]["data"]) == {"params", "encSecKey"}


def test_get_song_url_valid_and_free_trial_filtered(tmp_path: Path) -> None:
    client, fake = make_client(
        tmp_path,
        [
            FakeResponse(
                {
                    "code": 200,
                    "data": [
                        {
                            "url": "https://example.com/song.mp3",
                            "freeTrialInfo": None,
                        }
                    ],
                }
            )
        ],
    )
    assert client.get_song_url(123, level="higher") == "https://example.com/song.mp3"
    assert len(fake.calls) == 1
    path, payload = eapi_decrypt_payload(fake.calls[0]["kwargs"]["data"]["params"])
    assert path == "/api/song/enhance/player/url/v1"
    assert payload["ids"] == "[123]"
    assert payload["level"] == "higher"
    assert payload["encodeType"] == "mp3"

    trial_client, trial_fake = make_client(
        tmp_path / "trial",
        [
            FakeResponse(
                {
                    "code": 200,
                    "data": [
                        {
                            "url": "https://example.com/trial.mp3",
                            "freeTrialInfo": {"start": 0, "end": 30},
                        }
                    ],
                }
            ),
            FakeResponse(
                {
                    "code": 200,
                    "data": [
                        {
                            "url": "https://example.com/trial.mp3",
                            "freeTrialInfo": {"start": 0, "end": 30},
                        }
                    ],
                }
            ),
        ],
    )
    assert trial_client.get_song_url(999) is None
    assert len(trial_fake.calls) == 2
    assert trial_fake.calls[0]["url"].endswith("/eapi/song/enhance/player/url/v1")
    assert trial_fake.calls[1]["url"].startswith(
        "https://music.163.com/weapi/song/enhance/player/url/v1?csrf_token="
    )


def test_get_song_url_eapi_error_falls_back_to_weapi(tmp_path: Path) -> None:
    client, fake = make_client(
        tmp_path,
        [
            FakeResponse({"code": 400, "message": "eapi failed"}),
            FakeResponse(
                {
                    "code": 200,
                    "data": [
                        {
                            "url": "https://example.com/fallback.mp3",
                            "freeTrialInfo": None,
                        }
                    ],
                }
            ),
        ],
    )
    assert client.get_song_url("321") == "https://example.com/fallback.mp3"
    assert len(fake.calls) == 2


def test_get_playlist_tracks_completes_missing_tracks(tmp_path: Path) -> None:
    detail_text = (
        '{"code":200,"playlist":{"id":123,"trackCount":3,'
        '"trackIds":[{"id":111},{"id":2222222222222222222},{"id":333}],'
        '"tracks":[{"id":111,"name":"A","ar":[{"name":"歌手A"}],'
        '"al":{"name":"专辑A","picUrl":"https://example.com/a.jpg"},"dt":180000}]}}'
    )
    song_detail_text = (
        '{"code":200,"songs":['
        '{"id":2222222222222222222,"name":"B","ar":[{"name":"歌手B"}],'
        '"al":{"name":"专辑B","picUrl":"https://example.com/b.jpg"},"dt":200500},'
        '{"id":333,"name":"C","artists":[{"name":"歌手C"}],'
        '"album":{"name":"专辑C"},"duration":210000}'
        "]}"
    )
    client, fake = make_client(
        tmp_path,
        [
            FakeResponse(text=detail_text),
            FakeResponse(text=song_detail_text),
        ],
    )

    tracks = client.get_playlist_tracks(123, limit=200)

    assert [track.sid for track in tracks] == [
        "111",
        "2222222222222222222",
        "333",
    ]
    assert [track.name for track in tracks] == ["A", "B", "C"]
    assert tracks[0].duration == pytest.approx(180.0)
    assert tracks[1].duration == pytest.approx(200.5)
    assert tracks[2].duration == pytest.approx(210.0)
    assert tracks[1].cover_url == "https://example.com/b.jpg"

    assert len(fake.calls) == 2
    detail_call, song_call = fake.calls
    assert detail_call["method"] == "GET"
    assert detail_call["url"] == "https://music.163.com/api/v6/playlist/detail"
    assert detail_call["kwargs"]["params"] == {"id": "123", "n": 1000}
    assert song_call["method"] == "POST"
    assert song_call["url"] == "https://music.163.com/api/song/detail"
    requested = json.loads(song_call["kwargs"]["data"]["c"])
    assert requested == [
        {"id": 2222222222222222222},
        {"id": 333},
    ]


def test_get_playlist_tracks_falls_back_to_track_all(tmp_path: Path) -> None:
    client, fake = make_client(
        tmp_path,
        [
            FakeResponse({"code": 500, "message": "detail failed"}),
            FakeResponse(
                {
                    "code": 200,
                    "songs": [
                        {
                            "id": 7,
                            "name": "歌单回退",
                            "ar": [{"name": "歌手"}],
                            "al": {"name": "专辑"},
                            "dt": 5000,
                        }
                    ],
                }
            ),
        ],
    )

    tracks = client.get_playlist_tracks("456", limit=10)

    assert len(tracks) == 1
    assert tracks[0].sid == "7"
    assert len(fake.calls) == 2
    fallback_call = fake.calls[1]
    assert fallback_call["url"].startswith(
        "https://music.163.com/weapi/playlist/track/all?csrf_token="
    )
    assert set(fallback_call["kwargs"]["data"]) == {"params", "encSecKey"}


def test_get_song_detail_falls_back_to_weapi(tmp_path: Path) -> None:
    client, fake = make_client(
        tmp_path,
        [
            FakeResponse({"code": 500, "message": "web failed"}),
            FakeResponse(
                {
                    "code": 200,
                    "songs": [
                        {
                            "id": 11,
                            "name": "详情回退",
                            "ar": [{"name": "歌手"}],
                            "al": {"name": "专辑"},
                            "dt": 10000,
                        }
                    ],
                }
            ),
        ],
    )

    songs = client.get_song_detail([11])

    assert len(songs) == 1
    assert songs[0].sid == "11"
    assert len(fake.calls) == 2
    assert fake.calls[1]["url"].startswith(
        "https://music.163.com/weapi/song/detail?csrf_token="
    )


def test_get_song_detail_uses_ids_when_c_param_returns_400(tmp_path: Path) -> None:
    client, fake = make_client(
        tmp_path,
        [
            FakeResponse({"code": 400, "message": "参数错误"}),
            FakeResponse(
                {
                    "code": 200,
                    "songs": [
                        {
                            "id": 11,
                            "name": "参数兼容",
                            "ar": [{"name": "歌手"}],
                            "al": {"name": "专辑"},
                            "dt": 10000,
                        }
                    ],
                }
            ),
        ],
    )

    songs = client.get_song_detail([11])

    assert len(songs) == 1
    assert songs[0].sid == "11"
    assert len(fake.calls) == 2
    retry_call = fake.calls[1]
    assert retry_call["url"] == "https://music.163.com/api/song/detail"
    assert retry_call["kwargs"]["data"] == {"ids": "[11]"}


def test_network_error_is_wrapped_as_netease_error(tmp_path: Path) -> None:
    client, _fake = make_client(
        tmp_path,
        [requests.ConnectionError("offline"), requests.ConnectionError("offline")],
    )
    with pytest.raises(NeteaseError) as exc_info:
        client.get_qr_key()
    assert exc_info.value.code is None
    assert "网络请求失败" in str(exc_info.value)


def test_requests_are_serialized_by_rlock(tmp_path: Path) -> None:
    responses = [
        FakeResponse({"code": 200, "unikey": f"key-{index}"}) for index in range(4)
    ]
    client, fake = make_client(tmp_path, responses, delay=0.01)

    with ThreadPoolExecutor(max_workers=4) as executor:
        keys = list(executor.map(lambda _: client.get_qr_key(), range(4)))

    assert sorted(keys) == [f"key-{index}" for index in range(4)]
    assert fake.max_active == 1
    assert len(fake.calls) == 4
