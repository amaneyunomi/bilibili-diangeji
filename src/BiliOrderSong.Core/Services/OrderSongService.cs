using System.Collections.Concurrent;
using System.Text.RegularExpressions;
using BiliOrderSong.Core.Bilibili;
using BiliOrderSong.Core.Config;
using BiliOrderSong.Core.Models;
using BiliOrderSong.Core.Netease;
using BiliOrderSong.Core.Obs;
using BiliOrderSong.Core.Playback;

namespace BiliOrderSong.Core.Services;

public sealed class OrderSongService : IOrderSongService
{
    public event Action<List<OrderItem>>? QueueChanged;
    public event Action<OrderItem?>? NowPlayingChanged;
    public event Action<string, string>? DanmakuStatusChanged;
    public event Action<DanmakuMessage>? DanmakuMessageReceived;
    public event Action<DanmakuMessage>? DanmakuFeedReceived;
    public event Action<Dictionary<string, object?>>? LoginStatusChanged;
    public event Action<Dictionary<string, object?>>? BiliLoginStatusChanged;
    public event Action<int>? VolumeChanged;
    public event Action<string, string>? NoticeEmitted;
    public event Action<string>? LogAppended;
    public event Action<string>? LyricLineChanged;
    public event Action<double, double>? PositionChanged;

    public ConfigStore Store { get; }
    public AppConfig Config => Store.Config;
    public OrderItem? CurrentItem { get; private set; }
    public string LyricLine { get; private set; } = "";
    public IAudioPlayer Player { get; }
    public INeteaseClient Netease { get; }
    public IBiliWebLoginClient BiliLogin { get; }
    public IBiliVideoClient BiliVideo { get; }

    private readonly OrderQueue _queue;
    private readonly object _stateLock = new();
    private IObsOverlayServer? _obs;
    private IBiliDanmakuSource? _danmaku;
    private readonly Func<string, IBiliDanmakuSource>? _webDanmakuFactory;
    private string _danmakuState = "disconnected";
    private string _danmakuDetail = "未连接";
    private bool _userDisconnectedDanmaku;
    private int _danmakuReconnecting;
    private Dictionary<string, string>? _account;
    private Dictionary<string, string>? _biliAccount;

    private List<SongInfo> _idleTracks = new();
    private int _idleIndex;
    private List<int> _idleShufflePool = new();
    private string _idleLastSongId = "";
    private bool _idleShuffleWasRandom;
    private List<(double Ts, string Text)> _lyricLines = new();

    private string? _loadingOrderId;
    private int _advanceSeq;
    private bool _advancing;
    private string _skipTriggeredFor = "";
    private bool _pauseRequested;
    private readonly Dictionary<string, double> _userLastSkip = new();
    private readonly ConcurrentDictionary<string, string> _biliRawArgs = new();
    private int _consecutiveFailures;
    private bool _closing;
    private Timer? _stateTimer;
    private readonly List<Dictionary<string, object?>> _notices = new();
    private readonly object _historyLock = new();

    public OrderSongService(ConfigStore? store = null,
        INeteaseClient? netease = null,
        IBiliWebLoginClient? biliLogin = null,
        IBiliVideoClient? biliVideo = null,
        IAudioPlayer? player = null,
        Func<string, IBiliDanmakuSource>? webDanmakuFactory = null)
    {
        Store = store ?? new ConfigStore();
        _queue = new OrderQueue(() => Config);
        Netease = netease ?? new NeteaseClient(Store);
        BiliLogin = biliLogin ?? new BiliWebLoginClient(Store);
        BiliVideo = biliVideo ?? new BiliVideoClient(BiliLogin);
        Player = player ?? new AudioPlayer();
        Player.SetVolume(Config.Volume);
        _webDanmakuFactory = webDanmakuFactory;

        Player.PlaybackFinished += OnPlayerFinished;
        Player.ErrorOccurred += OnPlayerError;
        Player.PositionChanged += OnPlayerPositionChanged;
    }

    public bool IsLoggedIn() { try { return Netease.IsLoggedIn(); } catch { return _account != null; } }
    public bool BiliIsLoggedIn() { try { return BiliLogin.IsLoggedIn(); } catch { return false; } }
    public bool DanmakuConnected() => _danmakuState == "connected";
    public (string State, string Detail) DanmakuState() => (_danmakuState, _danmakuDetail);

    public void Start()
    {
        _closing = false;
        Log("点歌服务启动");
        LoadIdlePlaylistAsync();
        Task.Run(() => { try { CheckLoginNow(); } catch { } });
        Task.Run(() => { try { CheckBiliLoginNow(); } catch { } });
        if (Config.ObsEnabled) RestartObs();
        if (!string.IsNullOrWhiteSpace(Config.BiliLiveRoomId))
            Task.Run(() => { try { if (!_closing) ConnectDanmaku(); } catch { } });
        _stateTimer = new Timer(_ =>
        {
            try { PushOverlayState(); } catch { }
            try { AutoReconnectDanmakuWatchdog(); } catch { }
        }, null, 3000, 3000);
        Task.Run(() =>
        {
            try
            {
                var dir = Path.GetDirectoryName(Environment.ProcessPath);
                if (!string.IsNullOrEmpty(dir))
                    Update.LegacyCleanup.CleanupLegacyPythonInternalIfNeeded(dir, Log);
            }
            catch { }
        });
    }

    public void Stop()
    {
        lock (_stateLock)
        {
            if (_closing) return;
            _closing = true;
            _advanceSeq++;
            _loadingOrderId = null;
            CurrentItem = null;
        }
        _stateTimer?.Dispose();
        DisconnectDanmaku();
        _obs?.Dispose();
        _obs = null;
        Player.Stop();
        Player.Dispose();
    }

    public void Dispose() => Stop();

    private void Log(string text) => LogAppended?.Invoke(text);

    public void EmitNotice(string text, string level = "info")
    {
        lock (_notices)
        {
            _notices.Add(new Dictionary<string, object?> { ["text"] = text, ["level"] = level, ["ts"] = NowTs() });
            while (_notices.Count > 20) _notices.RemoveAt(0);
        }
        NoticeEmitted?.Invoke(text, level);
        try { _obs?.BroadcastNotice(text, level); } catch { }
    }

    private static double NowTs() => DateTimeOffset.UtcNow.ToUnixTimeMilliseconds() / 1000.0;
    private static double MonoSec() => Environment.TickCount64 / 1000.0;

    public void ConnectDanmaku()
    {
        _userDisconnectedDanmaku = false;
        DisconnectDanmakuInternal();
        var cfg = Config;
        string room = (cfg.BiliLiveRoomId ?? "").Trim();
        if (room.Length == 0 && BiliIsLoggedIn())
        {
            try { room = BiliLogin.GetMyLiveRoomId(); } catch { }
            if (!string.IsNullOrWhiteSpace(room)) { cfg.BiliLiveRoomId = room; Store.Save(); }
        }
        if (room.Length == 0)
        {
            SetDanmakuStatus("error", "请填写直播间房间号");
            return;
        }
        try
        {
            IBiliDanmakuSource src;
            if (_webDanmakuFactory != null)
                src = _webDanmakuFactory(room);
            else
                src = new BiliWebDanmakuClient(room,
                    cookieProvider: () => BiliLogin.GetCookies(),
                    buvidProvider: () => BiliLogin.GetBuvid3(),
                    adminUids: cfg.AdminUids);
            src.MessageReceived += OnBiliMessage;
            src.StatusChanged += (st, detail) =>
            {
                if (st == "connected") SetDanmakuStatus("connected", string.IsNullOrEmpty(detail) ? $"已连接 {room}" : detail);
                else SetDanmakuStatus(st, detail);
            };
            src.LogEmitted += text => Log(text);
            lock (_stateLock) _danmaku = src;
            src.Start();
        }
        catch (Exception ex)
        {
            SetDanmakuStatus("error", ex.Message);
        }
    }

    public void DisconnectDanmaku()
    {
        _userDisconnectedDanmaku = true;
        DisconnectDanmakuInternal();
    }

    private void DisconnectDanmakuInternal()
    {
        IBiliDanmakuSource? old;
        lock (_stateLock) { old = _danmaku; _danmaku = null; }
        if (old != null)
        {
            try { old.Stop(); } catch { }
            try { old.Dispose(); } catch { }
        }
        SetDanmakuStatus("disconnected", "未连接");
    }

    private void AutoReconnectDanmakuWatchdog()
    {
        if (_closing || _userDisconnectedDanmaku || string.IsNullOrWhiteSpace(Config.BiliLiveRoomId)) return;
        bool shouldReconnect = false;
        IBiliDanmakuSource? current;
        lock (_stateLock) { current = _danmaku; }
        if (current == null) shouldReconnect = true;
        else if (current is BiliWebDanmakuClient w && !w.IsRunning && _danmakuState is "error" or "disconnected") shouldReconnect = true;
        if (!shouldReconnect || Interlocked.CompareExchange(ref _danmakuReconnecting, 1, 0) != 0) return;
        Task.Run(() =>
        {
            try
            {
                if (!_closing && !_userDisconnectedDanmaku) ConnectDanmaku();
            }
            catch { }
            finally { Interlocked.Exchange(ref _danmakuReconnecting, 0); }
        });
    }

    private void SetDanmakuStatus(string state, string detail)
    {
        bool changed = _danmakuState != state || _danmakuDetail != detail;
        _danmakuState = state;
        _danmakuDetail = detail;
        if (changed) DanmakuStatusChanged?.Invoke(state, detail);
    }

    private void OnBiliMessage(DanmakuMessage msg)
    {
        DanmakuFeedReceived?.Invoke(msg);
        try
        {
            var cfg = Config;
            var style = new Dictionary<string, object?>
            {
                ["font_size"] = cfg.DmFontSize,
                ["name_color"] = cfg.DmNameColor,
                ["text_color"] = cfg.DmTextColor,
                ["bg_color"] = cfg.DmBgColor,
                ["bg_opacity"] = cfg.DmBgOpacity,
                ["stroke"] = cfg.DmStroke,
                ["duration"] = cfg.DmDuration
            };
            _obs?.BroadcastDanmaku(msg, style);
        }
        catch { }
        HandleDanmakuMessage(msg);
    }

    private string BiliUid()
    {
        try
        {
            var acc = BiliLogin.GetAccount();
            if (acc != null && acc.TryGetValue("mid", out var mid)) return mid;
            if (acc != null && acc.TryGetValue("user_id", out var uid)) return uid;
        }
        catch { }
        return "";
    }

    public void HandleDanmakuMessage(DanmakuMessage msg)
    {
        if (_closing) return;
        var cfg = Config;
        var bu = BiliUid();
        msg.IsAdmin = msg.IsAdmin || cfg.AdminUids.Contains(msg.Uid) ||
            (bu.Length > 0 && bu != "0" && msg.Uid == bu);
        DanmakuMessageReceived?.Invoke(msg);

        var text = (msg.Msg ?? "").Trim();
        if (text.Length == 0) return;
        var orderCmd = cfg.CommandOrder.Trim();
        var videoCmd = cfg.CommandBiliVideo.Trim();

        if (videoCmd.Length > 0 && text.StartsWith(videoCmd))
        {
            var arg = text[videoCmd.Length..].Trim();
            if (arg.Length == 0)
                EmitNotice($"「{msg.Uname}」请发送：{videoCmd} BV号（如 {videoCmd} BV17x411w7KC）", "info");
            else
                SubmitBiliVideoOrder(arg, msg.Uid, msg.Uname, msg.IsAdmin);
            return;
        }
        if (orderCmd.Length > 0 && text.StartsWith(orderCmd))
        {
            var keyword = StripPlatformPrefix(text[orderCmd.Length..].Trim());
            if (keyword.Length == 0)
                EmitNotice($"「{msg.Uname}」请发送：{orderCmd} 歌名", "info");
            else
                SubmitOrder(keyword, msg.Uid, msg.Uname, msg.IsAdmin);
            return;
        }
        if (text == cfg.CommandSkip.Trim()) { HandleUserSkip(msg); return; }
        if (text == cfg.CommandPause.Trim()) { HandleUserPause(msg, true); return; }
        if (text == cfg.CommandResume.Trim()) { HandleUserPause(msg, false); return; }
    }

    public static string StripPlatformPrefix(string keyword)
    {
        foreach (var prefix in new[] { "wy", "网易云音乐", "网易云", "网易", "云音乐" })
            if (keyword.ToLowerInvariant().StartsWith(prefix))
            { keyword = keyword[prefix.Length..].Trim(); break; }
        if (keyword.ToLowerInvariant().StartsWith("qq")) keyword = keyword[2..].Trim();
        return keyword.Trim();
    }

    private void HandleUserSkip(DanmakuMessage msg)
    {
        var cur = CurrentItem;
        bool allowed = msg.IsAdmin ||
            (cur != null && !cur.IsIdle && cur.Uid == msg.Uid) ||
            cur == null || cur.IsIdle;
        if (!allowed)
        {
            EmitNotice($"「{msg.Uname}」只能切自己点的歌，或联系主播/房管切歌", "warn");
            return;
        }
        var now = MonoSec();
        if (!msg.IsAdmin)
        {
            if (_userLastSkip.TryGetValue(msg.Uid, out var last) && now - last < 4.0) return;
            _userLastSkip[msg.Uid] = now;
        }
        var who = msg.IsAdmin ? "管理员" : msg.Uname;
        EmitNotice($"「{who}」发送切歌，切换下一首", "info");
        SkipCurrent();
    }

    private void HandleUserPause(DanmakuMessage msg, bool pause)
    {
        var cur = CurrentItem;
        bool allowed = msg.IsAdmin || (cur != null && !cur.IsIdle && cur.Uid == msg.Uid);
        if (!allowed)
        {
            EmitNotice($"「{msg.Uname}」无权限暂停/播放他人点歌", "warn");
            return;
        }
        if (pause) Pause(); else Resume();
    }

    public void ManualOrder(string keyword, string uid = "manual", string uname = "主播手动点歌")
    {
        var text = (keyword ?? "").Trim();
        if (text.Length == 0) return;
        var orderCmd = Config.CommandOrder.Trim();
        if (orderCmd.Length == 0) orderCmd = "点歌";
        var videoCmd = Config.CommandBiliVideo.Trim();
        if (videoCmd.Length > 0 && text.StartsWith(videoCmd))
        {
            var arg = text[videoCmd.Length..].Trim();
            if (arg.Length > 0) SubmitBiliVideoOrder(arg, uid, uname, true);
            else EmitNotice($"请发送：{videoCmd} BV号", "info");
            return;
        }
        if (text.StartsWith(orderCmd))
        {
            var kw = StripPlatformPrefix(text[orderCmd.Length..].Trim());
            if (kw.Length > 0) SubmitOrder(kw, uid, uname, true);
            else EmitNotice($"请发送：{orderCmd} 歌名 / 歌曲ID / 歌曲链接", "info");
            return;
        }
        EmitNotice($"点歌请求必须带前缀：网易云请发「{orderCmd} 歌名/ID/链接」，B站视频音频请发「{videoCmd} BV号」", "info");
    }

    public void SubmitBiliVideoOrder(string rawArg, string uid, string uname, bool isAdmin = false)
    {
        rawArg = (rawArg ?? "").Trim();
        if (rawArg.Length == 0) return;
        Task.Run(() =>
        {
            try
            {
                var info = BiliVideo.Resolve(rawArg);
                if (string.IsNullOrWhiteSpace(info.Bvid))
                {
                    EmitNotice($"「{uname}」未能识别 B 站视频 BV 号", "warn");
                    return;
                }
                string sid = info.P <= 1 ? info.Bvid : $"{info.Bvid}_p{info.P}";
                string name = info.P <= 1 ? info.Title : $"{info.Title} [P{info.P}]";
                var song = new SongInfo
                {
                    Sid = sid, Name = name, Artist = info.Artist, Duration = info.Duration,
                    Album = $"B站视频 {info.Bvid}" + (info.P > 1 ? $" P{info.P}" : ""),
                    CoverUrl = info.CoverUrl, Platform = "bili"
                };
                _biliRawArgs[sid] = rawArg;
                bool ok; string reason;
                if (uid == "manual") { var chk = CheckManualQueueAdd(song); ok = chk.Ok; reason = chk.Reason; }
                else (ok, reason) = _queue.CheckAdd(song, uid, uname, false);
                if (!ok) { EmitNotice($"「{uname}」{reason}", "warn"); return; }
                var (item, r2) = _queue.Add(song, uid, uname, false);
                if (item == null) { EmitNotice($"「{uname}」{r2}", "warn"); return; }
                RecordHistory(item);
                _consecutiveFailures = 0;
                EmitNotice($"「{uname}」点播视频《{name}》（UP: {info.Artist}）成功", "success");
                QueueChanged?.Invoke(_queue.Snapshot());
                lock (_stateLock)
                {
                    if (CurrentItem == null || CurrentItem.IsIdle) AdvanceQueueLocked(forceAdvanceFromLoading: true);
                }
            }
            catch (Exception ex)
            {
                EmitNotice($"「{uname}」B站视频点播失败：{ex.Message}", "warn");
            }
        });
    }

    public void SubmitOrder(string keyword, string uid, string uname, bool isAdmin = false)
    {
        Task.Run(() =>
        {
            try
            {
                var targetSid = CommandRules.ExtractSongId(keyword);
                List<SongInfo> songs;
                if (targetSid != null)
                {
                    try { songs = Netease.GetSongDetail(new[] { targetSid }) ?? new List<SongInfo>(); }
                    catch { songs = new List<SongInfo>(); }
                    if (songs.Count == 0) EmitNotice($"「{uname}」未找到歌曲 ID：{targetSid}", "warn");
                }
                else
                {
                    songs = Netease.SearchSong(keyword, 5) ?? new List<SongInfo>();
                    songs = RankCandidates(keyword, songs);
                }
                if (songs.Count == 0)
                {
                    EmitNotice($"「{uname}」没有找到与「{keyword}」相关的歌曲", "warn");
                    return;
                }
                var chosen = targetSid != null
                    ? songs.First()
                    : songs.FirstOrDefault(s => _queue.CheckAdd(s, uid, uname, false).Ok) ?? songs.First();

                bool ok; string reason;
                if (uid == "manual") { var c = CheckManualQueueAdd(chosen); ok = c.Ok; reason = c.Reason; }
                else (ok, reason) = _queue.CheckAdd(chosen, uid, uname, false);
                if (!ok) { EmitNotice($"「{uname}」{reason}", "warn"); return; }
                var (item, r2) = _queue.Add(chosen, uid, uname, false);
                if (item == null) { EmitNotice($"「{uname}」{r2}", "warn"); return; }
                RecordHistory(item);
                _consecutiveFailures = 0;
                EmitNotice($"「{uname}」点歌成功：《{chosen.Name}》- {chosen.Artist}", "success");
                QueueChanged?.Invoke(_queue.Snapshot());
                lock (_stateLock)
                {
                    if (CurrentItem == null || CurrentItem.IsIdle) AdvanceQueueLocked(forceAdvanceFromLoading: true);
                }
            }
            catch (Exception ex)
            {
                EmitNotice($"「{uname}」点歌失败：{ex.Message}", "warn");
            }
        });
    }

    private (bool Ok, string Reason) CheckManualQueueAdd(SongInfo song)
    {
        if (_queue.IsSongBlacklisted(song)) return (false, $"《{song.Name}》在歌曲黑名单中");
        if (Config.GlobalMaxOrder > 0 && _queue.Count >= Config.GlobalMaxOrder) return (false, "点歌队列已满");
        var curSid = CurrentItem?.Song.Sid;
        if (_queue.Snapshot().Any(it => it.Song.Sid == song.Sid) || curSid == song.Sid)
            return (false, $"《{song.Name}》已在队列中");
        if (Config.OrderMaxDuration > 0 && song.Duration > Config.OrderMaxDuration) return (false, "时长超出限制");
        return (true, "");
    }

    private static List<SongInfo> RankCandidates(string keyword, List<SongInfo> songs)
    {
        var kw = keyword.Trim().ToLowerInvariant();
        return songs.Select((s, i) => (s, i, score: Score(s, kw)))
            .OrderByDescending(x => x.score).ThenBy(x => x.i).Select(x => x.s).ToList();
    }

    private static double Score(SongInfo s, string kw)
    {
        double sc = 0;
        var name = s.Name.ToLowerInvariant();
        var artist = s.Artist.ToLowerInvariant();
        if (name == kw) sc += 100;
        else if (name.Contains(kw)) sc += 50;
        foreach (var token in kw.Split(new[] { ' ', '-', '—' }, StringSplitOptions.RemoveEmptyEntries))
            if (name.Contains(token) || artist.Contains(token)) sc += 15;
        return sc;
    }

    public void SkipCurrent()
    {
        lock (_stateLock)
        {
            _skipTriggeredFor = CurrentItem?.OrderId ?? "";
            _loadingOrderId = null;
            _advancing = false;
            _pauseRequested = false;
            Player.Stop();
            AdvanceQueueLocked(forceAdvanceFromLoading: true);
        }
    }

    public void Pause()
    {
        _pauseRequested = true;
        Player.Pause();
        PushOverlayState();
    }

    public void Resume()
    {
        _pauseRequested = false;
        Player.Resume();
        PushOverlayState();
    }

    public void PauseOrResume()
    {
        if (_pauseRequested || Player.IsPaused()) Resume(); else Pause();
    }

    public int GetVolume() => Math.Clamp(Config.Volume, 0, 100);
    public int SetVolume(int volume)
    {
        int v = Math.Clamp(volume, 0, 100);
        Player.SetVolume(v);
        Config.Volume = v;
        try { Store.Save(); } catch { }
        VolumeChanged?.Invoke(v);
        return v;
    }

    public void RemoveQueueItem(string orderId)
    {
        if (CurrentItem?.OrderId == orderId) { SkipCurrent(); return; }
        var removed = _queue.RemoveOrder(orderId);
        if (removed != null)
        {
            Log($"移除点歌：《{removed.Song.Name}》（{removed.Uname}）");
            QueueChanged?.Invoke(_queue.Snapshot());
        }
    }

    public void ClearQueue()
    {
        _queue.Clear();
        QueueChanged?.Invoke(_queue.Snapshot());
        EmitNotice("已清空点歌队列", "info");
    }

    private void OnPlayerFinished()
    {
        if (_closing) return;
        lock (_stateLock)
        {
            if (_loadingOrderId != null) return;
            AdvanceQueueLocked(forceAdvanceFromLoading: true);
        }
    }

    private void OnPlayerError(string message)
    {
        if (_closing) return;
        string targetId;
        lock (_stateLock)
        {
            if (_loadingOrderId != null) return;
            targetId = CurrentItem?.OrderId ?? "";
        }
        Log($"播放错误: {message}");
        var name = CurrentItem?.Song.Name ?? "当前歌曲";
        EmitNotice($"《{name}》播放出错，切换下一首", "warn");
        Task.Delay(1200).ContinueWith(_ =>
        {
            if (_closing) return;
            lock (_stateLock)
            {
                if (CurrentItem?.OrderId != targetId || _loadingOrderId != null) return;
                Player.Stop();
                AdvanceQueueLocked(forceAdvanceFromLoading: true);
            }
        });
    }

    private void OnPlayerPositionChanged(double pos, double dur)
    {
        if (_closing) return;
        PositionChanged?.Invoke(pos, dur);
        if (_lyricLines.Count > 0)
        {
            string curText = "";
            foreach (var (ts, text) in _lyricLines)
            {
                if (ts <= pos + 0.15) curText = text; else break;
            }
            if (curText != LyricLine) { LyricLine = curText; LyricLineChanged?.Invoke(curText); }
        }
        int limit = Config.OverLimitSkip;
        var cur = CurrentItem;
        if (limit > 0 && cur != null && !cur.IsIdle && pos >= limit && _skipTriggeredFor != cur.OrderId)
        {
            _skipTriggeredFor = cur.OrderId;
            Log($"《{cur.Song.Name}》超过限播时长 {limit}s，自动切歌");
            SkipCurrent();
        }
    }

    private void AdvanceQueueLocked(bool forceAdvanceFromLoading = false)
    {
        if (_closing || _advancing) return;
        _advancing = true;
        try
        {
            Player.Stop();
            int seq = ++_advanceSeq;
            var item = _queue.PopNext() ?? NextIdleItem();
            CurrentItem = item;
            _lyricLines = new List<(double, string)>();
            if (LyricLine.Length > 0) { LyricLine = ""; LyricLineChanged?.Invoke(""); }
            _loadingOrderId = item?.OrderId;
            NowPlayingChanged?.Invoke(item);
            QueueChanged?.Invoke(_queue.Snapshot());
            PushOverlayState();

            if (item == null) { _loadingOrderId = null; return; }

            var target = item;
            string expectedOrderId = target.OrderId;
            if (target.Song.Platform != "bili") LoadLyricAsync(target.Song.Sid, seq);

            Task.Run(() =>
            {
                string? url;
                if (target.Song.Platform == "bili")
                    url = FetchBiliAudioLocal(target.Song);
                else
                {
                    try { url = Netease.GetSongUrl(target.Song.Sid, Config.PlayQuality ?? "standard"); }
                    catch (Exception ex) { Log($"获取播放地址异常 (sid={target.Song.Sid}): {ex.Message}"); url = null; }
                }
                OnStreamResolved(expectedOrderId, seq, url);
            });
        }
        finally { _advancing = false; }
    }

    private void OnStreamResolved(string expectedOrderId, int seq, string? url)
    {
        lock (_stateLock)
        {
            if (_closing) return;
            if (seq != _advanceSeq) return;
            if (CurrentItem?.OrderId != expectedOrderId) return;
            if (string.IsNullOrEmpty(url))
            {
                _loadingOrderId = null;
                _consecutiveFailures++;
                var label = CurrentItem.Song.Platform == "bili" ? "音频获取失败" : "暂无可用版权或需会员";
                EmitNotice($"《{CurrentItem.Song.Name}》{label}，自动跳过", "warn");
                int delay = _consecutiveFailures >= 5 ? 4000 : 300;
                if (_consecutiveFailures >= 5) _consecutiveFailures = 0;
                Task.Delay(delay).ContinueWith(_ =>
                {
                    lock (_stateLock)
                    {
                        if (CurrentItem?.OrderId == expectedOrderId && _loadingOrderId == null)
                            AdvanceQueueLocked(forceAdvanceFromLoading: true);
                    }
                });
                return;
            }

            _loadingOrderId = null;
            _consecutiveFailures = 0;
            _skipTriggeredFor = "";
            Player.SetVolume(Config.Volume);
            Player.PlayUrl(url!, CurrentItem.Song.Duration);
            if (_pauseRequested) Player.Pause();
            Log($"正在播放：《{CurrentItem.Song.Name}》 - {CurrentItem.Song.Artist}");
            PushOverlayState();
        }
    }

    private string? FetchBiliAudioLocal(SongInfo song)
    {
        try
        {
            string raw = _biliRawArgs.TryGetValue(song.Sid, out var r) ? r : song.Sid;
            var info = BiliVideo.Resolve(raw);
            var cookies = new Dictionary<string, string>();
            try { cookies = BiliLogin.GetCookies() ?? new Dictionary<string, string>(); } catch { }
            string cookieHeader = string.Join("; ", cookies.Select(kv => $"{kv.Key}={kv.Value}"));
            string cacheDir = Path.Combine(Store.DataDir, "bili_audio_cache");
            return BiliVideo.DownloadAudioLocal(info, cacheDir, cookieHeader);
        }
        catch (Exception ex)
        {
            Log($"解析/下载 B 站视频音频失败 ({song.Sid}): {ex.Message}");
            return null;
        }
    }

    private OrderItem? NextIdleItem()
    {
        if (_idleTracks.Count == 0) return null;
        SongInfo song;
        bool randomMode = Config.IdlePlayRandom;
        if (randomMode && !_idleShuffleWasRandom)
        {
            _idleShufflePool = Enumerable.Range(0, _idleTracks.Count).OrderBy(_ => Random.Shared.Next()).ToList();
            if (CurrentItem != null && CurrentItem.IsIdle)
            {
                int curIdx = _idleTracks.FindIndex(s => s.Sid == CurrentItem.Song.Sid);
                if (curIdx >= 0) _idleShufflePool.Remove(curIdx);
            }
            _idleLastSongId = "";
        }
        else if (!randomMode && _idleShuffleWasRandom && _idleLastSongId.Length > 0)
        {
            int curIdx = _idleTracks.FindIndex(s => s.Sid == _idleLastSongId);
            if (curIdx >= 0) _idleIndex = (curIdx + 1) % _idleTracks.Count;
        }
        _idleShuffleWasRandom = randomMode;
        if (randomMode) song = PickRandomIdleSong();
        else
        {
            song = _idleTracks[_idleIndex % _idleTracks.Count];
            _idleIndex = (_idleIndex + 1) % _idleTracks.Count;
        }
        return new OrderItem { Song = song.Clone(), Uid = "0", Uname = "空闲歌单" };
    }

    private SongInfo PickRandomIdleSong()
    {
        int total = _idleTracks.Count;
        _idleShufflePool = _idleShufflePool.Where(i => i >= 0 && i < total).ToList();
        if (_idleShufflePool.Count == 0)
        {
            _idleShufflePool = Enumerable.Range(0, total).OrderBy(_ => Random.Shared.Next()).ToList();
            if (total > 1 && _idleTracks[_idleShufflePool[^1]].Sid == _idleLastSongId)
            {
                int swap = Random.Shared.Next(total - 1);
                (_idleShufflePool[^1], _idleShufflePool[swap]) = (_idleShufflePool[swap], _idleShufflePool[^1]);
            }
        }
        int idx = _idleShufflePool[^1];
        _idleShufflePool.RemoveAt(_idleShufflePool.Count - 1);
        _idleIndex = idx;
        var song = _idleTracks[idx];
        _idleLastSongId = song.Sid;
        return song.Clone();
    }

    public void RefreshIdlePlaylist() => LoadIdlePlaylistAsync();

    private void LoadIdlePlaylistAsync()
    {
        var pid = (Config.IdlePlaylistId ?? "").Trim();
        if (pid.Length == 0)
        {
            lock (_stateLock) { _idleTracks = new(); _idleShufflePool = new(); _idleIndex = 0; _idleLastSongId = ""; }
            return;
        }
        Task.Run(() =>
        {
            try
            {
                var tracks = Netease.GetPlaylistTracks(pid, 200) ?? new List<SongInfo>();
                lock (_stateLock)
                {
                    _idleTracks = tracks;
                    _idleIndex = 0;
                    _idleShufflePool = new List<int>();
                    _idleLastSongId = "";
                }
                Log($"空闲歌单加载成功，共 {tracks.Count} 首（{(Config.IdlePlayRandom ? "随机播放" : "顺序循环")}）");
                lock (_stateLock)
                {
                    if (!_pauseRequested && CurrentItem == null && _queue.Count == 0 && _loadingOrderId == null)
                        AdvanceQueueLocked(forceAdvanceFromLoading: true);
                }
            }
            catch (Exception ex)
            {
                Log($"空闲歌单加载失败: {ex.Message}");
            }
        });
    }

    private void LoadLyricAsync(string songId, int seq)
    {
        Task.Run(() =>
        {
            try
            {
                var lrc = Netease.GetLyric(songId) ?? "";
                var lines = new List<(double, string)>();
                foreach (Match m in Regex.Matches(lrc, @"\[(\d+):(\d+(?:\.\d+)?)\](.*)"))
                {
                    double ts = double.Parse(m.Groups[1].Value) * 60 + double.Parse(m.Groups[2].Value, System.Globalization.CultureInfo.InvariantCulture);
                    var text = m.Groups[3].Value.Trim();
                    if (text.Length > 0) lines.Add((ts, text));
                }
                lock (_stateLock) { if (seq == _advanceSeq) _lyricLines = lines; }
            }
            catch { }
        });
    }

    public Dictionary<string, string>? CheckLoginNow()
    {
        try
        {
            var acc = Netease.GetAccount();
            if (acc != null)
            {
                _account = new Dictionary<string, string> { ["user_id"] = acc.UserId, ["nickname"] = acc.Nickname, ["avatar_url"] = acc.AvatarUrl };
                LoginStatusChanged?.Invoke(new Dictionary<string, object?> { ["logged_in"] = true, ["user_id"] = acc.UserId, ["nickname"] = acc.Nickname, ["avatar_url"] = acc.AvatarUrl });
                return _account;
            }
        }
        catch { }
        _account = null;
        LoginStatusChanged?.Invoke(new Dictionary<string, object?> { ["logged_in"] = false });
        return null;
    }

    public Dictionary<string, string>? CheckBiliLoginNow()
    {
        try
        {
            var acc = BiliLogin.GetAccount();
            if (acc != null)
            {
                _biliAccount = acc;
                var payload = new Dictionary<string, object?> { ["logged_in"] = true };
                foreach (var kv in acc) payload[kv.Key] = kv.Value;
                BiliLoginStatusChanged?.Invoke(payload);
                return acc;
            }
        }
        catch { }
        _biliAccount = null;
        BiliLoginStatusChanged?.Invoke(new Dictionary<string, object?> { ["logged_in"] = false });
        return null;
    }

    public Dictionary<string, string>? GetBiliCookies() => BiliLogin.GetCookies();

    public (List<Dictionary<string, object?>> Users, List<Dictionary<string, object?>> Songs) GetHistory()
    {
        var users = Store.ReadJson<List<Dictionary<string, object?>>>("history_users.json", new()) ?? new();
        var songs = Store.ReadJson<List<Dictionary<string, object?>>>("history_songs.json", new()) ?? new();
        return (users, songs);
    }

    private void RecordHistory(OrderItem item)
    {
        lock (_historyLock)
        {
            var (users, songs) = GetHistory();
            double now = NowTs();
            var u = users.FirstOrDefault(x => ValStr(x.GetValueOrDefault("uid")) == item.Uid);
            if (u != null)
            {
                u["uname"] = item.Uname;
                u["count"] = ValDouble(u.GetValueOrDefault("count", 0)) + 1;
                u["last_ts"] = now;
            }
            else users.Insert(0, new Dictionary<string, object?> { ["uid"] = item.Uid, ["uname"] = item.Uname, ["count"] = 1, ["last_ts"] = now });

            var s = songs.FirstOrDefault(x => ValStr(x.GetValueOrDefault("sid")) == item.Song.Sid);
            if (s != null) { s["count"] = ValDouble(s.GetValueOrDefault("count", 0)) + 1; s["last_ts"] = now; }
            else songs.Insert(0, new Dictionary<string, object?> { ["sid"] = item.Song.Sid, ["sname"] = item.Song.Name, ["sartist"] = item.Song.Artist, ["count"] = 1, ["last_ts"] = now });

            users = users.OrderByDescending(x => ValDouble(x.GetValueOrDefault("last_ts", 0.0))).Take(500).ToList();
            songs = songs.OrderByDescending(x => ValDouble(x.GetValueOrDefault("last_ts", 0.0))).Take(500).ToList();
            Store.WriteJson("history_users.json", users);
            Store.WriteJson("history_songs.json", songs);
        }
    }

    private static string ValStr(object? v) => v is System.Text.Json.JsonElement el ? el.ToString() : (Convert.ToString(v) ?? "");
    private static double ValDouble(object? v)
    {
        if (v is System.Text.Json.JsonElement el)
            return el.ValueKind == System.Text.Json.JsonValueKind.Number && el.TryGetDouble(out var d) ? d
                : double.TryParse(el.ToString(), out var pd) ? pd : 0;
        try { return Convert.ToDouble(v); } catch { return 0; }
    }

    public void AddUserBlacklist(string uid, string uname = "")
    {
        uid = (uid ?? "").Trim();
        if (uid.Length == 0) return;
        if (!Config.UserBlacklist.Any(b => b.GetValueOrDefault("uid") == uid))
            Config.UserBlacklist.Add(new Dictionary<string, string> { ["uid"] = uid, ["uname"] = uname });
        Store.Save();
    }

    public void RemoveUserBlacklist(string uid)
    {
        Config.UserBlacklist.RemoveAll(b => b.GetValueOrDefault("uid") == uid);
        Store.Save();
    }

    public void AddSongBlacklist(string sid, string name = "")
    {
        sid = (sid ?? "").Trim();
        if (sid.Length == 0) return;
        if (!Config.SongBlacklist.Any(b => b.GetValueOrDefault("sid") == sid))
            Config.SongBlacklist.Add(new Dictionary<string, string> { ["sid"] = sid, ["sname"] = name });
        Store.Save();
    }

    public void RemoveSongBlacklist(string sid)
    {
        Config.SongBlacklist.RemoveAll(b => b.GetValueOrDefault("sid") == sid);
        Store.Save();
    }

    public string ObsOverlayUrl()
    {
        if (_obs == null || !_obs.IsRunning) RestartObs();
        return _obs?.OverlayUrl() ?? $"http://{Config.ObsHost}:{Config.ObsPort}/overlay";
    }

    public string OverlayUrl() { var u = ObsOverlayUrl(); PushOverlayState(); return u; }

    public string DanmakuOverlayUrl()
    {
        var baseUrl = ObsOverlayUrl();
        if (baseUrl.EndsWith("/overlay")) baseUrl = baseUrl[..^"/overlay".Length] + "/danmaku";
        var cfg = Config;
        var nameC = NormColor(cfg.DmNameColor, "#ffe600");
        var textC = NormColor(cfg.DmTextColor, "#ffffff");
        var bgC = NormColor(cfg.DmBgColor, "#000000");
        string alpha = (cfg.DmBgOpacity / 100.0).ToString("0.##", System.Globalization.CultureInfo.InvariantCulture);
        return $"{baseUrl}?style=minimal&font={cfg.DmFontSize * 4 / 3}&namecolor={nameC}&textcolor={textC}&bgcolor={bgC}&bgalpha={alpha}&stroke={(cfg.DmStroke ? 1 : 0)}&duration={cfg.DmDuration}";
    }

    private static string NormColor(string? c, string fallback)
    {
        c = (c ?? "").Trim().TrimStart('#');
        return (c.Length is 3 or 6) ? c.ToLowerInvariant() : fallback.TrimStart('#');
    }

    public void RestartObs()
    {
        try
        {
            _obs?.Dispose();
            _obs = new ObsOverlayServer(Config.ObsHost, Config.ObsPort, OverlayState);
            _obs.Start();
            PushOverlayState();
            Log($"OBS 叠加层已启动: {_obs.OverlayUrl()}");
        }
        catch (Exception ex)
        {
            Log($"OBS 叠加层启动失败: {ex.Message}");
            EmitNotice($"OBS 服务启动失败: {ex.Message}", "error");
        }
    }

    public Dictionary<string, object?> OverlayState()
    {
        var cur = CurrentItem;
        List<Dictionary<string, object?>> notices;
        lock (_notices) notices = _notices.Skip(Math.Max(0, _notices.Count - 6)).ToList();
        Dictionary<string, object?>? curDict = null;
        if (cur != null)
        {
            curDict = OrderQueue.SongToDict(cur.Song);
            curDict["uname"] = cur.Uname;
            curDict["is_idle"] = cur.IsIdle;
        }
        return new Dictionary<string, object?>
        {
            ["type"] = "state",
            ["playing"] = Player.IsPlaying(),
            ["paused"] = Player.IsPaused(),
            ["position_sec"] = Math.Round(Player.PositionSec(), 2),
            ["duration_sec"] = Math.Round(Player.DurationSec() > 0 ? Player.DurationSec() : (cur?.Song.Duration ?? 0), 2),
            ["current"] = curDict,
            ["queue"] = _queue.ToList(),
            ["notices"] = notices,
            ["lyric_line"] = LyricLine,
            ["login"] = new Dictionary<string, object?> { ["logged_in"] = IsLoggedIn(), ["nickname"] = _account?.GetValueOrDefault("nickname") ?? "" },
            ["danmaku"] = new Dictionary<string, object?> { ["connected"] = DanmakuConnected(), ["detail"] = _danmakuDetail },
            ["settings"] = new Dictionary<string, object?> { ["theme_color"] = "#ec4141", ["title"] = "弹幕点歌台", ["max_items"] = Config.OverlayMaxItems, ["show_login"] = false }
        };
    }

    private void PushOverlayState()
    {
        if (_closing || _obs == null) return;
        try { _obs.BroadcastState(OverlayState()); } catch { }
    }
}
