from __future__ import annotations

import json

import pytest

from app.bilibili.video import (
    BiliVideoClient,
    BiliVideoError,
    av_to_bv,
    bv_to_av,
    extract_bvid,
    extract_p_index,
)
from app.bilibili.web_client import USER_AGENT_WEB


class FakeResponse:
    def __init__(self, payload, status_code: int = 200, bad_json: bool = False):
        self._payload = payload
        self.status_code = status_code
        self.bad_json = bad_json
        self.text = "非 JSON 响应" if bad_json else json.dumps(payload, ensure_ascii=False)

    def json(self):
        if self.bad_json:
            raise ValueError("not json")
        return self._payload


class FakeSession:
    def __init__(self, get_routes=None):
        self.headers = {}
        self.get_routes = dict(get_routes or {})
        self.gets: list[tuple[str, dict, dict]] = []

    def get(self, url, params=None, headers=None, timeout=None):
        self.gets.append((url, dict(params or {}), dict(headers or {})))
        for key, value in self.get_routes.items():
            if key in url:
                if callable(value):
                    return value(params or {})
                return value
        return FakeResponse({"code": -404, "message": "not found"})


class FakeLogin:
    def __init__(self, session, cookies=None):
        self.session = session
        self._cookies = dict(cookies or {})

    def get_cookies(self):
        return dict(self._cookies)


def _nav_payload():
    return {
        "code": 0,
        "data": {
            "wbi_img": {
                "img_url": "https://i0.hdslb.com/bfs/wbi/7cd084941338484aae1ad9425b84077c.png",
                "sub_url": "https://i0.hdslb.com/bfs/wbi/4932caff0ff746eab6042ad3e5f91fc8.png",
            }
        },
    }


def _view_payload():
    return {
        "code": 0,
        "data": {
            "bvid": "BV17x411w7KC",
            "aid": 170001,
            "title": "测试视频",
            "desc": "测试简介",
            "duration": 321,
            "pic": "http://i0.hdslb.com/bfs/archive/cover.jpg",
            "owner": {"name": "测试UP主", "mid": 12345},
            "pages": [
                {"cid": 111111, "page": 1, "part": "第一P", "duration": 120},
                {"cid": 222222, "page": 2, "part": "第二P", "duration": 201},
            ],
        },
    }


def _audio_payload():
    return {
        "code": 0,
        "data": {
            "dash": {
                "audio": [
                    {
                        "id": 30216,
                        "bandwidth": 64000,
                        "codecs": "mp4a.40.2",
                        "base_url": "//upos.example/low.m4s",
                        "backup_url": ["//backup.example/low.m4s"],
                    },
                    {
                        "id": 30280,
                        "bandwidth": 192000,
                        "codecs": "mp4a.40.2",
                        "baseUrl": "//upos.example/high.m4s",
                        "backupUrl": ["//backup.example/high.m4s"],
                    },
                ]
            }
        },
    }


def test_extract_bvid_supports_links_and_surrounding_text():
    assert extract_bvid("BV17x411w7KC") == "BV17x411w7KC"
    assert (
        extract_bvid("https://www.bilibili.com/video/BV17x411w7KC?p=2")
        == "BV17x411w7KC"
    )
    assert extract_bvid("https://b23.tv/BV17x411w7KC") == "BV17x411w7KC"
    assert extract_bvid(" 点播 BV17x411w7KC 谢谢 ") == "BV17x411w7KC"
    assert extract_bvid("点播BV17x411w7KC谢谢") == "BV17x411w7KC"
    assert extract_bvid("https://www.bilibili.com/video/av170001") is None
    assert extract_bvid("bv17x411w7kc") is None
    assert extract_bvid("xBV17x411w7KC") is None
    assert extract_bvid("") is None


def test_extract_p_index_variants():
    assert extract_p_index("BV17x411w7KC") == 1
    assert extract_p_index("BV17x411w7KC p=2") == 2
    assert (
        extract_p_index("https://www.bilibili.com/video/BV17x411w7KC?p=3&t=10")
        == 3
    )
    assert extract_p_index("https://www.bilibili.com/video/BV17x411w7KC?p=0") == 1
    assert extract_p_index("BV17x411w7KC p=abc") == 1
    assert extract_p_index("P=4") == 4


def test_bv_and_av_conversion_known_vector_and_round_trip():
    assert bv_to_av("BV17x411w7KC") == 170001
    assert av_to_bv(170001) == "BV17x411w7KC"
    assert av_to_bv("170001") == "BV17x411w7KC"
    for aid in (1, 114514, 170001, 88888888):
        assert bv_to_av(av_to_bv(aid)) == aid


def test_get_video_info_parses_fields_and_selects_page():
    session = FakeSession({"web-interface/view": _view_payload()})
    login = FakeLogin(session, {"SESSDATA": "sess", "bili_jct": "csrf"})
    client = BiliVideoClient(bili_login=login)

    info = client.get_video_info("BV17x411w7KC", p=2)

    assert client.session is session
    assert info == {
        "bvid": "BV17x411w7KC",
        "aid": 170001,
        "title": "测试视频",
        "desc": "测试简介",
        "duration": 201,
        "pic": "https://i0.hdslb.com/bfs/archive/cover.jpg",
        "owner_name": "测试UP主",
        "owner_mid": 12345,
        "cid": 222222,
        "p": 2,
    }
    assert session.gets[0][1] == {"bvid": "BV17x411w7KC"}
    headers = session.gets[0][2]
    assert headers["User-Agent"] == USER_AGENT_WEB
    assert headers["Referer"] == "https://www.bilibili.com/"
    assert headers["Cookie"] == "SESSDATA=sess; bili_jct=csrf"


def test_get_video_info_single_page_uses_data_duration():
    payload = {
        "code": 0,
        "data": {
            "bvid": "BV17x411w7KC",
            "aid": 170001,
            "title": "单P视频",
            "desc": "",
            "duration": 180,
            "pic": "//i0.hdslb.com/cover.jpg",
            "owner": {"name": "UP", "mid": 1},
            "cid": 333333,
        },
    }
    client = BiliVideoClient(session=FakeSession({"web-interface/view": payload}))
    info = client.get_video_info("BV17x411w7KC")
    assert info["duration"] == 180
    assert info["cid"] == 333333
    assert info["p"] == 1
    assert info["pic"] == "https://i0.hdslb.com/cover.jpg"


def test_get_video_info_error_code_raises_video_error():
    session = FakeSession(
        {
            "web-interface/view": FakeResponse(
                {"code": 62002, "message": "稿件不可见"}
            )
        }
    )
    client = BiliVideoClient(session=session)
    with pytest.raises(BiliVideoError) as exc_info:
        client.get_video_info("BV17x411w7KC")
    assert str(exc_info.value) == "获取视频信息失败：稿件不可见（code=62002）"


def test_get_video_info_out_of_range_page_raises_video_error():
    session = FakeSession({"web-interface/view": _view_payload()})
    client = BiliVideoClient(session=session)
    with pytest.raises(BiliVideoError) as exc_info:
        client.get_video_info("BV17x411w7KC", p=3)
    assert str(exc_info.value) == "该视频只有 2 分 P"


def test_get_audio_url_selects_best_dash_track_and_normalizes_urls():
    session = FakeSession(
        {
            "/nav": _nav_payload(),
            "player/playurl": _audio_payload(),
        }
    )
    login = FakeLogin(session, {"SESSDATA": "sess"})
    client = BiliVideoClient(bili_login=login)

    result = client.get_audio_url("BV17x411w7KC", 222222, p=2)

    assert result == {
        "url": "https://upos.example/high.m4s",
        "backup_url": "https://backup.example/high.m4s",
        "id": 30280,
        "bandwidth": 192000,
    }
    play_calls = [call for call in session.gets if "player/playurl" in call[0]]
    assert len(play_calls) == 1
    params = play_calls[0][1]
    assert "w_rid" in params
    assert "wts" in params
    assert str(params["fnval"]) == "16"
    assert str(params["cid"]) == "222222"
    for _, _, headers in session.gets:
        assert headers["User-Agent"] == USER_AGENT_WEB
        assert headers["Referer"] == "https://www.bilibili.com/"
        assert headers["Cookie"] == "SESSDATA=sess"


def test_get_audio_url_falls_back_to_legacy_durl_when_dash_empty():
    def playurl(params):
        if str(params.get("fnval")) == "0":
            return FakeResponse(
                {
                    "code": 0,
                    "data": {
                        "durl": [
                            {
                                "url": "//legacy.example/audio.mp3",
                                "backup_url": ["//backup.example/audio.mp3"],
                            }
                        ]
                    },
                }
            )
        return FakeResponse({"code": 0, "data": {"dash": {"audio": []}}})

    session = FakeSession(
        {
            "/nav": _nav_payload(),
            "player/playurl": playurl,
        }
    )
    client = BiliVideoClient(session=session)

    result = client.get_audio_url("BV17x411w7KC", 111111)

    play_calls = [call for call in session.gets if "player/playurl" in call[0]]
    assert len(play_calls) == 2
    assert str(play_calls[0][1]["fnval"]) == "16"
    assert "w_rid" in play_calls[0][1]
    assert play_calls[1][1]["fnval"] == 0
    assert "w_rid" not in play_calls[1][1]
    assert result == {
        "url": "https://legacy.example/audio.mp3",
        "backup_url": "https://backup.example/audio.mp3",
        "id": 0,
        "bandwidth": 0,
    }


def test_get_audio_url_retries_without_wbi_on_risk_control():
    def playurl(params):
        if "w_rid" in params:
            return FakeResponse({"code": -352, "message": "风控校验失败"})
        return FakeResponse(_audio_payload())

    session = FakeSession(
        {
            "/nav": _nav_payload(),
            "player/playurl": playurl,
        }
    )
    client = BiliVideoClient(session=session)

    result = client.get_audio_url("BV17x411w7KC", 111111)

    play_calls = [call for call in session.gets if "player/playurl" in call[0]]
    assert len(play_calls) == 2
    assert "w_rid" in play_calls[0][1]
    assert "w_rid" not in play_calls[1][1]
    assert result["url"] == "https://upos.example/high.m4s"


def test_get_audio_url_without_wbi_when_nav_fails():
    session = FakeSession(
        {
            "/nav": FakeResponse({}, bad_json=True),
            "player/playurl": _audio_payload(),
        }
    )
    client = BiliVideoClient(session=session)

    result = client.get_audio_url("BV17x411w7KC", 111111)

    play_calls = [call for call in session.gets if "player/playurl" in call[0]]
    assert len(play_calls) == 1
    assert "w_rid" not in play_calls[0][1]
    assert play_calls[0][1]["fnval"] == 16
    assert result["url"] == "https://upos.example/high.m4s"


def test_resolve_returns_complete_fields_for_selected_page():
    session = FakeSession(
        {
            "web-interface/view": _view_payload(),
            "/nav": _nav_payload(),
            "player/playurl": _audio_payload(),
        }
    )
    login = FakeLogin(session, {"SESSDATA": "sess"})
    client = BiliVideoClient(bili_login=login)

    result = client.resolve("BV17x411w7KC p=2")

    assert result == {
        "bvid": "BV17x411w7KC",
        "cid": 222222,
        "p": 2,
        "title": "测试视频",
        "artist": "测试UP主",
        "duration": 201,
        "cover_url": "https://i0.hdslb.com/bfs/archive/cover.jpg",
        "url": "https://upos.example/high.m4s",
        "backup_url": "https://backup.example/high.m4s",
        "aid": 170001,
    }
    view_calls = [call for call in session.gets if "web-interface/view" in call[0]]
    assert view_calls[0][1] == {"bvid": "BV17x411w7KC"}
    play_calls = [call for call in session.gets if "player/playurl" in call[0]]
    assert str(play_calls[0][1]["cid"]) == "222222"


def test_resolve_accepts_av_fallback_and_rejects_invalid_text():
    session = FakeSession(
        {
            "web-interface/view": _view_payload(),
            "/nav": _nav_payload(),
            "player/playurl": _audio_payload(),
        }
    )
    client = BiliVideoClient(session=session)

    result = client.resolve("点播 av170001")
    assert result["bvid"] == "BV17x411w7KC"
    assert result["cid"] == 111111
    assert result["p"] == 1

    with pytest.raises(BiliVideoError) as exc_info:
        client.resolve("没有视频编号")
    assert (
        str(exc_info.value)
        == "请发送有效的 B 站视频 BV 号，例如：点播 BV1xx411c7mD"
    )


def test_non_json_response_raises_video_error():
    session = FakeSession(
        {"web-interface/view": FakeResponse({}, status_code=502, bad_json=True)}
    )
    client = BiliVideoClient(session=session)
    with pytest.raises(BiliVideoError) as exc_info:
        client.get_video_info("BV17x411w7KC")
    assert "非 JSON 响应" in str(exc_info.value)
