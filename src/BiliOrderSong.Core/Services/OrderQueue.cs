using BiliOrderSong.Core.Config;
using BiliOrderSong.Core.Models;

namespace BiliOrderSong.Core.Services;

public sealed class OrderQueue
{
    private readonly Func<AppConfig> _configProvider;
    private readonly object _lock = new();
    private readonly List<OrderItem> _items = new();

    public OrderQueue(Func<AppConfig> configProvider) => _configProvider = configProvider;
    private AppConfig Config => _configProvider();

    public List<OrderItem> Snapshot() { lock (_lock) return new List<OrderItem>(_items); }
    public List<Dictionary<string, object?>> ToList() => Snapshot().Select(it => (Dictionary<string, object?>)OrderToDict(it)).ToList();
    public int Count { get { lock (_lock) return _items.Count; } }
    public OrderItem? Peek() { lock (_lock) return _items.Count > 0 ? _items[0] : null; }

    public static Dictionary<string, object?> OrderToDict(OrderItem it) => new()
    {
        ["order_id"] = it.OrderId,
        ["uid"] = it.Uid,
        ["uname"] = it.Uname,
        ["is_idle"] = it.IsIdle,
        ["created_at"] = it.CreatedAt,
        ["song"] = SongToDict(it.Song)
    };

    public static Dictionary<string, object?> SongToDict(SongInfo s) => new()
    {
        ["sid"] = s.Sid, ["name"] = s.Name, ["artist"] = s.Artist, ["duration"] = s.Duration,
        ["album"] = s.Album, ["cover_url"] = NormalizeCoverUrl(s.CoverUrl), ["platform"] = s.Platform
    };

    public static string NormalizeCoverUrl(string? url)
    {
        url = (url ?? "").Trim();
        if (url.StartsWith("http://", StringComparison.OrdinalIgnoreCase) &&
            (url.Contains("music.126.net", StringComparison.OrdinalIgnoreCase) ||
             url.Contains("music.163.com", StringComparison.OrdinalIgnoreCase)))
            return "https://" + url[7..];
        return url;
    }

    public int UserWaitingCount(string uid, string excludeOrderId = "")
    {
        lock (_lock) return _items.Count(it => it.Uid == uid && !it.IsIdle && it.OrderId != excludeOrderId);
    }

    public bool IsUserBlacklisted(string uid) => Config.UserBlacklist.Any(b => b.TryGetValue("uid", out var u) && u == uid);

    public bool IsSongBlacklisted(SongInfo song)
    {
        foreach (var entry in Config.SongBlacklist)
        {
            var sid = entry.TryGetValue("sid", out var s) ? s?.Trim() ?? "" : "";
            var name = entry.TryGetValue("sname", out var n) ? n?.Trim() ?? "" : "";
            if (sid.Length > 0 && sid == song.Sid) return true;
            if (name.Length > 0 && song.Name.Contains(name)) return true;
        }
        return false;
    }

    public (bool Ok, string Reason) CheckAdd(SongInfo song, string uid, string uname, bool isIdle = false)
    {
        uid = isIdle ? "0" : uid;
        var cfg = Config;
        lock (_lock)
        {
            if (!isIdle)
            {
                if (IsUserBlacklisted(uid)) return (false, "你已被加入黑名单，无法点歌");
                if (cfg.UserMaxOrder > 0 && UserWaitingCount(uid) >= cfg.UserMaxOrder)
                    return (false, $"你已点了 {UserWaitingCount(uid)} 首歌啦，先歇歇吧 (上限 {cfg.UserMaxOrder})");
            }
            if (cfg.GlobalMaxOrder > 0 && _items.Count >= cfg.GlobalMaxOrder)
                return (false, $"点歌队列已满 (上限 {cfg.GlobalMaxOrder})，请稍后再点");
            if (!isIdle && IsSongBlacklisted(song))
                return (false, $"《{song.Name}》在歌曲黑名单中，无法点播");
            if (_items.Any(it => it.Song.Sid == song.Sid && !it.IsIdle))
                return (false, $"《{song.Name}》已经在点歌列表里啦");
            if (!isIdle && cfg.OrderMaxDuration > 0 && song.Duration > cfg.OrderMaxDuration)
                return (false, $"《{song.Name}》时长超限 ({song.Duration:F0}s > {cfg.OrderMaxDuration}s，上限约 {cfg.OrderMaxDuration / 60.0:F1} 分钟)");
            return (true, "");
        }
    }

    public (OrderItem? Item, string Reason) Add(SongInfo song, string uid, string uname, bool isIdle = false)
    {
        var (ok, reason) = CheckAdd(song, uid, uname, isIdle);
        if (!ok) return (null, reason);
        var item = new OrderItem { Song = song, Uid = isIdle ? "0" : uid, Uname = uname };
        lock (_lock) _items.Add(item);
        return (item, "");
    }

    public OrderItem AddFront(SongInfo song, string uid, string uname)
    {
        var item = new OrderItem { Song = song, Uid = uid, Uname = uname };
        lock (_lock) _items.Insert(0, item);
        return item;
    }

    public OrderItem? PopNext() { lock (_lock) { if (_items.Count == 0) return null; var it = _items[0]; _items.RemoveAt(0); return it; } }

    public OrderItem? RemoveOrder(string orderId)
    {
        lock (_lock)
        {
            var idx = _items.FindIndex(it => it.OrderId == orderId);
            if (idx < 0) return null;
            var it = _items[idx]; _items.RemoveAt(idx); return it;
        }
    }

    public OrderItem? RemoveUserSong(string uid, string keyword = "")
    {
        lock (_lock)
        {
            var idx = _items.FindIndex(it => it.Uid == uid && !it.IsIdle &&
                (string.IsNullOrEmpty(keyword) || it.Song.Name.ToLowerInvariant().Contains(keyword.ToLowerInvariant())));
            if (idx < 0) return null;
            var it = _items[idx]; _items.RemoveAt(idx); return it;
        }
    }

    public List<OrderItem> Clear() { lock (_lock) { var copy = new List<OrderItem>(_items); _items.Clear(); return copy; } }
}
