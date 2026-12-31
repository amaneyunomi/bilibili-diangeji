from app.core.queue import OrderQueue
from app.models import SongInfo


def song(sid="1", name="测试歌", duration=180):
    return SongInfo(sid=str(sid), name=name, artist="歌手A", duration=duration)


def test_queue_limits_and_duplicate(store):
    store.update(user_max_order=2, global_max_order=3, order_max_duration=300)
    q = OrderQueue(lambda: store.config)

    item, reason = q.add(song("1", "歌1"), "u1", "小明")
    assert item is not None and reason == ""
    item2, _ = q.add(song("2", "歌2"), "u1", "小明")
    assert item2 is not None

    # user limit reached
    item3, reason3 = q.add(song("3", "歌3"), "u1", "小明")
    assert item3 is None and "上限" in reason3 or "歇歇" in reason3

    # duplicate song blocked even for other user
    _, reason_dup = q.add(song("1", "歌1"), "u2", "小红")
    assert "已经" in reason_dup or "队列" in reason_dup

    q.add(song("4", "歌4"), "u2", "小红")
    # global limit = 3 now full (excluding idle)
    _, reason_full = q.add(song("5", "歌5"), "u3", "小刚")
    assert "满" in reason_full


def test_duration_and_blacklist(store):
    store.update(order_max_duration=200, user_blacklist=[{"uid": "bad", "uname": "坏"}], song_blacklist=[{"sid": "99", "sname": "违禁"}])
    q = OrderQueue(lambda: store.config)

    it, msg = q.add(song("10", "长歌", duration=201), "u1", "甲")
    assert it is None and "时长" in msg

    it, msg = q.add(song("11", "普通歌", duration=100), "bad", "坏用户")
    assert it is None and "黑名单" in msg

    it, msg = q.add(song("99", "违禁歌名", duration=100), "u1", "甲")
    assert it is None and "黑名单" in msg


def test_queue_operations_and_idle(store):
    q = OrderQueue(lambda: store.config)
    a, _ = q.add(song("1", "A"), "u1", "甲")
    b, _ = q.add(song("2", "B"), "u2", "乙")
    q.add(song("3", "C"), "0", "空闲歌单", is_idle=True)

    # idle item doesn't count as user's waiting song
    assert q.user_waiting_count("0") == 0
    assert len(q) == 3

    removed = q.remove_user_song("u1")
    assert removed and removed.order_id == a.order_id
    removed2 = q.remove_order(b.order_id)
    assert removed2 and removed2.order_id == b.order_id

    nxt = q.pop_next()
    assert nxt.is_idle
    assert q.pop_next() is None
