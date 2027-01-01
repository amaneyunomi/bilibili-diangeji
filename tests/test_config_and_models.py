from __future__ import annotations

import json

from app.config import AppConfig, ConfigStore
from app.models import DanmakuMessage, OrderItem, SongInfo


def test_from_dict_empty_uses_defaults():
    assert AppConfig.from_dict({}) == AppConfig()
    assert AppConfig.from_dict(None) == AppConfig()

    cfg = AppConfig.from_dict({"unknown_field": 1, "volume": 42})
    assert cfg.volume == 42
    assert not hasattr(cfg, "unknown_field")


def test_from_dict_clamps_out_of_range_and_coerces_types():
    cfg = AppConfig.from_dict(
        {
            "volume": 500,
            "order_max_duration": -100,
            "over_limit_skip": -5,
            "user_max_order": 0,
            "global_max_order": -3,
            "obs_port": 0,
            "app_id": "123456",
            "admin_uids": [101, "102"],
        }
    )
    assert cfg.volume == 100
    assert cfg.order_max_duration == 0
    assert cfg.over_limit_skip == 0
    assert cfg.user_max_order == 1
    assert cfg.global_max_order == 1
    assert cfg.obs_port == 8000
    assert cfg.app_id == 123456
    assert cfg.admin_uids == ["101", "102"]

    cfg2 = AppConfig.from_dict(
        {
            "volume": -20,
            "order_max_duration": "420",
            "over_limit_skip": "60",
            "user_max_order": "2",
            "global_max_order": "8",
            "obs_port": "9100",
        }
    )
    assert cfg2.volume == 0
    assert cfg2.order_max_duration == 420
    assert cfg2.over_limit_skip == 60
    assert cfg2.user_max_order == 2
    assert cfg2.global_max_order == 8
    assert cfg2.obs_port == 9100

    cfg3 = AppConfig.from_dict({"volume": "55"})
    assert cfg3.volume == 55


def test_from_dict_handles_none_values():
    cfg = AppConfig.from_dict(
        {
            "user_max_order": None,
            "global_max_order": None,
            "order_max_duration": None,
            "over_limit_skip": None,
            "volume": None,
            "admin_uids": None,
            "user_blacklist": None,
            "song_blacklist": None,
        }
    )
    assert cfg.user_max_order == 1
    assert cfg.global_max_order == 1
    assert cfg.order_max_duration == 0
    assert cfg.over_limit_skip == 0
    assert cfg.volume == 0
    assert cfg.admin_uids == []
    assert cfg.user_blacklist == []
    assert cfg.song_blacklist == []


def test_from_dict_handles_malformed_blacklists():
    cfg = AppConfig.from_dict(
        {
            "user_blacklist": [
                {"uid": "u1", "uname": "甲"},
                "junk",
                123,
                None,
                ["bad"],
                {"uid": "u2", "uname": "乙"},
            ],
            "song_blacklist": [
                {"sid": "s1", "sname": "歌"},
                "junk",
                ["bad"],
                {"sid": "s2", "sname": "曲"},
            ],
        }
    )
    assert cfg.user_blacklist == [
        {"uid": "u1", "uname": "甲"},
        {"uid": "u2", "uname": "乙"},
    ]
    assert cfg.song_blacklist == [
        {"sid": "s1", "sname": "歌"},
        {"sid": "s2", "sname": "曲"},
    ]

    # 非列表值不会保留错误类型，而是被规整为列表
    cfg2 = AppConfig.from_dict(
        {
            "user_blacklist": "not-a-list",
            "song_blacklist": {"sid": "x", "sname": "y"},
        }
    )
    assert isinstance(cfg2.user_blacklist, list)
    assert cfg2.user_blacklist == []
    assert isinstance(cfg2.song_blacklist, list)
    assert cfg2.song_blacklist == []


def test_config_store_save_load_update_roundtrip(tmp_path):
    store = ConfigStore(data_dir=tmp_path)
    assert store.config_path == tmp_path / "config.json"
    assert store.config == AppConfig()

    updated = store.update(
        volume=35,
        command_order="来一首",
        command_skip="下一首",
        command_pause="停",
        command_resume="继续",
        admin_uids=["1", "2"],
        user_max_order=2,
        global_max_order=9,
        over_limit_skip=90,
        order_max_duration=420,
        idle_playlist_id="playlist-1",
        play_quality="lossless",
        user_blacklist=[{"uid": "bad", "uname": "坏"}],
        song_blacklist=[{"sid": "s1", "sname": "禁曲"}],
        obs_host="0.0.0.0",
        obs_port=9100,
        obs_enabled=False,
        overlay_max_items=5,
    )
    assert updated is store.config
    assert updated.volume == 35
    assert updated.command_order == "来一首"
    assert updated.obs_enabled is False
    assert store.config_path.exists()

    reloaded = ConfigStore(data_dir=tmp_path)
    assert reloaded.config.to_dict() == updated.to_dict()
    assert reloaded.config.volume == 35
    assert reloaded.config.command_order == "来一首"
    assert reloaded.config.user_blacklist == [{"uid": "bad", "uname": "坏"}]
    assert reloaded.config.song_blacklist == [{"sid": "s1", "sname": "禁曲"}]
    assert reloaded.config.admin_uids == ["1", "2"]
    assert reloaded.config.obs_port == 9100

    # save(cfg) 显式保存另一份配置
    saved = store.save(AppConfig(volume=77, command_order="点"))
    assert saved.volume == 77
    assert ConfigStore(data_dir=tmp_path).config.volume == 77
    assert ConfigStore(data_dir=tmp_path).config.command_order == "点"

    # update 的越界值先规范化再落盘
    store.update(volume=999)
    assert store.config.volume == 100
    raw = json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))
    assert raw["volume"] == 100
    assert not (tmp_path / "config.json.tmp").exists()

    # 内存改动后 load() 应从磁盘恢复
    store.config.volume = 1
    assert store.load().volume == 100


def test_config_store_load_corrupt_json_falls_back_to_defaults(tmp_path):
    store = ConfigStore(data_dir=tmp_path)
    store.update(volume=44)
    assert store.config_path.exists()

    store.config_path.write_text("{not valid json", encoding="utf-8")
    reloaded = store.load()
    assert reloaded == AppConfig()
    assert store.config == AppConfig()

    # 构造新实例时同样容错
    fresh = ConfigStore(data_dir=tmp_path)
    assert fresh.config == AppConfig()


def test_config_store_read_write_json(tmp_path):
    store = ConfigStore(data_dir=tmp_path)
    assert store.read_json("missing.json") is None
    assert store.read_json("missing.json", default={"a": 1}) == {"a": 1}

    payload = {"用户": ["小明", "小红"], "count": 2, "nested": {"ok": True}}
    store.write_json("data.json", payload)
    assert (tmp_path / "data.json").exists()
    assert store.read_json("data.json") == payload
    assert not (tmp_path / "data.json.tmp").exists()

    raw_text = (tmp_path / "data.json").read_text(encoding="utf-8")
    assert "小明" in raw_text

    store.write_json("data.json", [1, 2, 3])
    assert store.read_json("data.json") == [1, 2, 3]

    (tmp_path / "broken.json").write_text("[1, 2,", encoding="utf-8")
    assert store.read_json("broken.json", default="fallback") == "fallback"


def test_song_info_and_order_item_roundtrip():
    song = SongInfo(
        sid="sid1",
        name="晴天",
        artist="周杰伦",
        duration=269.5,
        album="叶惠美",
        cover_url="https://img/1.jpg",
        platform="wy",
    )
    item = OrderItem(
        song=song,
        uid="1001",
        uname="小明",
        order_id="abc123",
        created_at=1700000000.5,
    )

    data = item.to_dict()
    assert data == {
        "order_id": "abc123",
        "uid": "1001",
        "uname": "小明",
        "is_idle": False,
        "created_at": 1700000000.5,
        "song": {
            "sid": "sid1",
            "name": "晴天",
            "artist": "周杰伦",
            "duration": 269.5,
            "album": "叶惠美",
            "cover_url": "https://img/1.jpg",
            "platform": "wy",
        },
    }

    restored = OrderItem.from_dict(data)
    assert restored == item
    assert restored.song == song
    assert restored.to_dict() == data
    assert restored.is_idle is False


def test_order_item_idle_and_defaults():
    idle = OrderItem(
        song=SongInfo(sid="s2", name="纯音乐", artist="某人", duration=100),
        uid="0",
        uname="空闲歌单",
    )
    assert idle.is_idle
    data = idle.to_dict()
    assert data["is_idle"] is True

    restored = OrderItem.from_dict(data)
    assert restored.is_idle
    assert restored == idle
    assert restored.to_dict() == data

    partial = OrderItem.from_dict(
        {"song": {"sid": 456, "name": "歌", "artist": "手", "duration": "95.5"}}
    )
    assert partial.song.sid == "456"
    assert partial.song.duration == 95.5
    assert partial.song.platform == "wy"
    assert partial.uid == "0"
    assert partial.is_idle
    assert partial.order_id
    assert partial.created_at > 0

    empty = OrderItem.from_dict({})
    assert empty.song == SongInfo(sid="", name="", artist="", duration=0.0)
    assert empty.is_idle


def test_song_info_to_dict_handles_none_duration():
    song = SongInfo(sid="s1", name="歌", artist="手", duration=None)
    assert song.to_dict()["duration"] == 0.0
    assert SongInfo.from_dict(song.to_dict()).duration == 0.0


def test_danmaku_message_to_dict():
    msg = DanmakuMessage(
        uid=123,
        uname="小明",
        msg="点歌晴天",
        is_admin=True,
        timestamp=1700000000.0,
    )
    data = msg.to_dict()
    for key, value in {
        "uid": "123",
        "uname": "小明",
        "msg": "点歌晴天",
        "is_admin": True,
        "timestamp": 1700000000.0,
        "kind": "danmaku",
        "price": 0.0,
    }.items():
        assert data[key] == value
