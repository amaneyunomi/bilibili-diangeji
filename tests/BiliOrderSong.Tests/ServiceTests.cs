using System;
using System.IO;
using System.Collections.Generic;
using System.Linq;
using BiliOrderSong.Core.Bilibili;
using BiliOrderSong.Core.Config;
using BiliOrderSong.Core.Models;
using BiliOrderSong.Core.Netease;
using BiliOrderSong.Core.Playback;
using BiliOrderSong.Core.Services;
using Xunit;

namespace BiliOrderSong.Tests;

internal sealed class FakePlayer : IAudioPlayer
{
    public event Action<bool, bool>? StateChanged { add { } remove { } }
    public event Action<double, double>? PositionChanged { add { } remove { } }
    public event Action? PlaybackFinished;
    public event Action<string>? ErrorOccurred { add { } remove { } }
    public List<string> PlayedUrls = new();
    public List<string> Events = new();
    public int Vol = 80;
    public bool Playing;
    public bool IsPlaying() => Playing;
    public bool IsPaused() => !Playing;
    public double PositionSec() => 0;
    public double DurationSec() => 180;
    public int Volume() => Vol;
    public void PlayUrl(string url, double d = 0) { lock (Events) { Playing = true; PlayedUrls.Add(url); Events.Add("play:" + url); } }
    public void Pause() { Playing = false; lock (Events) Events.Add("pause"); }
    public void Resume() { Playing = true; lock (Events) Events.Add("resume"); }
    public void Stop() { Playing = false; lock (Events) Events.Add("stop"); }
    public void Seek(double s) { }
    public void SetVolume(int v) => Vol = v;
    public void Dispose() { }
    public void RaiseFinished() => PlaybackFinished?.Invoke();
}

internal sealed class FakeNetease : INeteaseClient
{
    public Dictionary<string, TaskCompletionSource<string?>> UrlSources = new();
    public List<string> DetailQueries = new();
    public string GetQrKey() => "k";
    public string GetQrUrl(string key) => "https://music.163.com/login?codekey=" + key;
    public QrStatusResult CheckQrLogin(string key) => new() { Status = "waiting" };
    public NeteaseAccount? GetAccount() => new() { UserId = "123", Nickname = "网易云测试号" };
    public bool IsLoggedIn() => true;
    public void Logout() { }
    public List<SongInfo> SearchSong(string keyword, int limit = 5) =>
        new() { new SongInfo { Sid = "song_" + keyword, Name = keyword, Artist = "歌手A", Duration = 180, Platform = "wy" } };
    public string? GetSongUrl(string songId, string? level = null)
    {
        if (UrlSources.TryGetValue(songId, out var tcs)) return tcs.Task.GetAwaiter().GetResult();
        return $"http://fake.audio/{songId}.mp3";
    }
    public bool ReportPlay(string songId, double d, int? s = null, bool e = false) => false;
    public List<SongInfo> GetSongDetail(IEnumerable<string> songIds)
    {
        foreach (var id in songIds)
        {
            DetailQueries.Add(id);
            if (id == "3675689365")
                return new List<SongInfo> { new() { Sid = "3675689365", Name = "网易云链接测试曲", Artist = "歌手B", Duration = 200, Platform = "wy" } };
        }
        return new List<SongInfo>();
    }
    public List<SongInfo> GetPlaylistTracks(string playlistId, int limit = 200) =>
        Enumerable.Range(1, 5).Select(i => new SongInfo { Sid = $"idle{i}", Name = $"空闲{i}", Artist = "歌手C", Duration = 120 }).ToList();
    public string GetLyric(string songId) => "[00:00.00]测试歌词";
}

internal sealed class FakeBiliLogin : IBiliWebLoginClient
{
    public Dictionary<string, string> GetQr() => new() { ["auth_code"] = "abc", ["url"] = "https://passport.bilibili.com/qr" };
    public Dictionary<string, object?> PollQr(string authCode) => new() { ["status"] = "waiting" };
    public Dictionary<string, string> GetCookies() => new();
    public bool IsLoggedIn() => false;
    public Dictionary<string, string>? GetAccount(bool force = false) => null;
    public void Logout() { }
    public string GetBuvid3() => "test-buvid";
    public string GetMyLiveRoomId() => "123456";
}

internal sealed class FakeBiliVideo : IBiliVideoClient
{
    public BiliVideoInfo Resolve(string text) => new() { Bvid = "BV17x411w7KC", Cid = 100, Title = "测试B站视频", OwnerName = "UP主", Duration = 90, P = 1 };
    public string DownloadAudioLocal(BiliVideoInfo info, string cacheDir, string cookieHeader)
    {
        Directory.CreateDirectory(cacheDir);
        string p = Path.Combine(cacheDir, info.Bvid + ".m4a");
        File.WriteAllBytes(p, new byte[2048]);
        return p;
    }
}

public class ServiceTests
{
    private static string TempDir()
    {
        var d = Path.Combine(Path.GetTempPath(), "bilidgj_svc_" + Guid.NewGuid().ToString("N")[..8]);
        Directory.CreateDirectory(d);
        return d;
    }

    private static (OrderSongService svc, FakePlayer player, FakeNetease netease, string dir) CreateSvc(bool withIdle = false)
    {
        var dir = TempDir();
        var store = new ConfigStore(dir);
        store.Config.ObsEnabled = false;
        store.Config.IdlePlaylistId = withIdle ? "611634913" : "";
        store.Config.OverLimitSkip = 0;
        store.Save();
        var p = new FakePlayer();
        var n = new FakeNetease();
        var svc = new OrderSongService(store, n, new FakeBiliLogin(), new FakeBiliVideo(), p);
        svc.Start();
        return (svc, p, n, dir);
    }

    private static void WaitUntil(Func<bool> cond, int timeoutMs = 5000)
    {
        var sw = System.Diagnostics.Stopwatch.StartNew();
        while (!cond() && sw.ElapsedMilliseconds < timeoutMs) Thread.Sleep(50);
        Assert.True(cond(), "等待超时");
    }

    [Fact]
    public void ManualOrder_RequiresPrefix_ExtractsSongIdFromFullLink()
    {
        var (svc, p, n, dir) = CreateSvc();
        try
        {
            string? lastNotice = null;
            svc.NoticeEmitted += (text, lvl) => lastNotice = text;
            svc.ManualOrder("3675689365");
            Assert.Contains("前缀", lastNotice ?? "");

            svc.ManualOrder("点歌 https://music.163.com/song?id=3675689365");
            WaitUntil(() => svc.CurrentItem != null);
            Assert.Equal("3675689365", svc.CurrentItem!.Song.Sid);
            Assert.Contains(n.DetailQueries, q => q == "3675689365");
            Assert.False(svc.CurrentItem.IsIdle);
            svc.Stop();
        }
        finally { try { Directory.Delete(dir, true); } catch { } }
    }

    [Fact]
    public void DanmakuOrder_MustStartWithOrderCommand_PlainTextIgnored()
    {
        var (svc, p, n, dir) = CreateSvc();
        try
        {
            svc.HandleDanmakuMessage(new DanmakuMessage { Uid = "100", Uname = "观众", Msg = "晴天" });
            Thread.Sleep(200);
            Assert.Null(svc.CurrentItem);

            svc.HandleDanmakuMessage(new DanmakuMessage { Uid = "100", Uname = "观众", Msg = "点歌 3675689365" });
            WaitUntil(() => svc.CurrentItem != null);
            Assert.Equal("3675689365", svc.CurrentItem!.Song.Sid);
            Assert.Equal("100", svc.CurrentItem.Uid);
            svc.Stop();
        }
        finally { try { Directory.Delete(dir, true); } catch { } }
    }

    [Fact]
    public void SkipDuringBiliVideoOrder_QueuedUserSongPlaysNext_BeforeIdlePlaylist()
    {
        var (svc, p, n, dir) = CreateSvc(withIdle: true);
        try
        {
            WaitUntil(() => svc.CurrentItem != null && svc.CurrentItem.IsIdle);
            svc.SubmitBiliVideoOrder("BV17x411w7KC", "u10", "用户十");
            WaitUntil(() => svc.CurrentItem != null && svc.CurrentItem.Song.Platform == "bili");
            svc.SubmitOrder("测试曲二", "u12", "用户十二");
            Thread.Sleep(300);

            svc.SkipCurrent();
            WaitUntil(() => svc.CurrentItem != null && !svc.CurrentItem.IsIdle);
            Assert.Equal("song_测试曲二", svc.CurrentItem!.Song.Sid);
            svc.Stop();
        }
        finally { try { Directory.Delete(dir, true); } catch { } }
    }

    [Fact]
    public void SlowStaleStreamResolution_NeverInterruptsNewerTrack()
    {
        var (svc, p, n, dir) = CreateSvc();
        try
        {
            var tcsSlow = new TaskCompletionSource<string?>(TaskCreationOptions.RunContinuationsAsynchronously);
            n.UrlSources["song_慢歌"] = tcsSlow;
            svc.ManualOrder("点歌 慢歌");
            WaitUntil(() => svc.CurrentItem != null && svc.CurrentItem.Song.Sid == "song_慢歌");

            svc.ManualOrder("点歌 https://music.163.com/song?id=3675689365");
            WaitUntil(() => n.DetailQueries.Contains("3675689365"));
            svc.SkipCurrent();
            WaitUntil(() => svc.CurrentItem != null && svc.CurrentItem.Song.Sid == "3675689365");
            tcsSlow.TrySetResult("http://stale-old.mp3");
            Thread.Sleep(600);

            Assert.DoesNotContain("http://stale-old.mp3", p.PlayedUrls);
            Assert.NotNull(svc.CurrentItem);
            Assert.False(svc.CurrentItem!.IsIdle);
            svc.Stop();
        }
        finally { try { Directory.Delete(dir, true); } catch { } }
    }

    [Fact]
    public void IdleShufflePool_PlaysEveryTrackOnceBeforeRepeating()
    {
        var (svc, p, n, dir) = CreateSvc(withIdle: true);
        try
        {
            WaitUntil(() => svc.CurrentItem != null && svc.CurrentItem.IsIdle);
            svc.Config.IdlePlayRandom = true;
            var seen = new HashSet<string> { svc.CurrentItem!.Song.Sid };
            for (int i = 0; i < 4; i++)
            {
                var prev = svc.CurrentItem!.OrderId;
                svc.SkipCurrent();
                WaitUntil(() => svc.CurrentItem != null && svc.CurrentItem.OrderId != prev);
                Assert.True(svc.CurrentItem!.IsIdle);
                seen.Add(svc.CurrentItem.Song.Sid);
            }
            Assert.Equal(5, seen.Count);
            svc.Stop();
        }
        finally { try { Directory.Delete(dir, true); } catch { } }
    }
}
