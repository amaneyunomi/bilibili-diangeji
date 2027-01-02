using System.Diagnostics;
using BiliOrderSong.Core.Config;
using BiliOrderSong.Core.Models;
using BiliOrderSong.Core.Netease;
using BiliOrderSong.Core.Services;
using Xunit;

namespace BiliOrderSong.Tests;

public class LiveOrderSimulationTests
{
    [Fact]
    public void SimulatedDanmaku_WithLoggedInAccount_OrdersByLinkIdAndKeyword()
    {
        var realDir = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ApplicationData), "BiliOrderSong");
        var realSession = Path.Combine(realDir, "netease_session.json");
        if (!File.Exists(realSession)) return;
        try { using var doc = System.Text.Json.JsonDocument.Parse(File.ReadAllText(realSession)); if (!doc.RootElement.GetRawText().Contains("MUSIC_U")) return; } catch { return; }
        byte[] beforeHash = File.ReadAllBytes(realSession);

        var dir = Path.Combine(Path.GetTempPath(), "bilidgj_live_sim_" + Guid.NewGuid().ToString("N")[..8]);
        Directory.CreateDirectory(dir);
        File.Copy(realSession, Path.Combine(dir, "netease_session.json"));

        var store = new ConfigStore(dir);
        store.Config.ObsEnabled = false;
        store.Config.ObsPort = 18765;
        store.Config.IdlePlaylistId = "611634913";
        store.Config.IdlePlayRandom = true;
        store.Config.NeteaseScrobble = false;
        store.Config.Volume = 5;
        store.Save();

        var notices = new List<string>();
        var netease = new NeteaseClient(store);
        Assert.True(netease.IsLoggedIn());
        var account = netease.GetAccount();
        Assert.NotNull(account);

        var svc = new OrderSongService(store, netease);
        svc.NoticeEmitted += (t, l) => { lock (notices) notices.Add($"[{l}] {t}"); };
        svc.LogAppended += t => { lock (notices) notices.Add("[log] " + t); };
        svc.Start();
        try
        {
            Assert.True(SpinWait.SpinUntil(() => svc.CurrentItem != null && svc.CurrentItem.IsIdle, 20000), "空闲歌单未开始播放: " + string.Join(" | ", notices));

            svc.HandleDanmakuMessage(new DanmakuMessage { Uid = "u1", Uname = "测试员", Msg = "https://music.163.com/song?id=3675689365" });
            Thread.Sleep(800);

            svc.HandleDanmakuMessage(new DanmakuMessage { Uid = "u1", Uname = "测试员", Msg = "点歌 https://music.163.com/song?id=3675689365" });
            Assert.True(SpinWait.SpinUntil(() => svc.CurrentItem != null && !svc.CurrentItem.IsIdle && svc.CurrentItem.Song.Sid == "3675689365", 25000), "链接点歌未播放: " + string.Join(" | ", notices));
            Assert.True(SpinWait.SpinUntil(() => svc.Player.IsPlaying(), 35000), "音频未播放: " + string.Join(" | ", notices));
            Thread.Sleep(1500);
            Assert.Equal(5, svc.Player.Volume());

            svc.HandleDanmakuMessage(new DanmakuMessage { Uid = "u1", Uname = "测试员", Msg = "切歌" });
            Thread.Sleep(1500);

            svc.HandleDanmakuMessage(new DanmakuMessage { Uid = "u1", Uname = "测试员", Msg = "点歌 海阔天空" });
            Assert.True(SpinWait.SpinUntil(() => svc.CurrentItem != null && !svc.CurrentItem.IsIdle && svc.CurrentItem.Song.Name.Contains("海阔天空"), 20000), "歌名点歌未播放: " + string.Join(" | ", notices));
            Thread.Sleep(1500);

            Console.WriteLine("ACCOUNT=" + account.Nickname);
            foreach (var n in notices) Console.WriteLine("NOTICE " + n);
        }
        finally
        {
            svc.Stop();
            try { Directory.Delete(dir, true); } catch { }
        }
        Assert.Equal(beforeHash, File.ReadAllBytes(realSession));
    }
}
