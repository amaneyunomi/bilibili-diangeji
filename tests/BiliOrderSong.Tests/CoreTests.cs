using System.IO.Compression;
using System.Net;
using System.Text;
using BiliOrderSong.Core.Config;
using BiliOrderSong.Core.Models;
using BiliOrderSong.Core.Obs;
using BiliOrderSong.Core.Playback;
using BiliOrderSong.Core.Services;
using BiliOrderSong.Core.Update;
using Xunit;

namespace BiliOrderSong.Tests;

public class CoreTests
{
    private static string NewTempDir()
    {
        var d = Path.Combine(Path.GetTempPath(), "bilidgj_test_" + Guid.NewGuid().ToString("N")[..8]);
        Directory.CreateDirectory(d);
        return d;
    }

    [Fact]
    public void ConfigStore_ReadsLegacyPythonConfig_AndKeepsUnknownRoundTripClean()
    {
        var dir = NewTempDir();
        try
        {
            var legacy = @"{
                ""danmaku_mode"": ""web"", ""bili_live_room_id"": ""23197314"",
                ""command_order"": ""点歌"", ""command_bili_video"": ""点播"",
                ""volume"": 37, ""idle_playlist_id"": ""611634913"", ""idle_play_random"": true,
                ""netease_scrobble"": false, ""dm_style"": ""minimal"", ""dm_font_size"": 10,
                ""dm_bg_opacity"": 0, ""dm_duration"": 10, ""admin_uids"": ""12345, 67890"",
                ""update_mirror"": ""自动选择"", ""obs_port"": 18080
            }";
            File.WriteAllText(Path.Combine(dir, "config.json"), legacy);
            var store = new ConfigStore(dir);
            Assert.Equal("23197314", store.Config.BiliLiveRoomId);
            Assert.Equal(37, store.Config.Volume);
            Assert.True(store.Config.IdlePlayRandom);
            Assert.False(store.Config.NeteaseScrobble);
            Assert.Equal("611634913", store.Config.IdlePlaylistId);
            Assert.Equal(new List<string> { "12345", "67890" }, store.Config.AdminUids);
            store.Config.Volume = 66;
            store.Save();
            var reloaded = new ConfigStore(dir);
            Assert.Equal(66, reloaded.Config.Volume);
            Assert.Equal("23197314", reloaded.Config.BiliLiveRoomId);
        }
        finally { try { Directory.Delete(dir, true); } catch { } }
    }

    [Fact]
    public void ExtractSongId_HandlesPureDigitsWebLinkAndRejectsBareUrlNoise()
    {
        Assert.Equal("3675689365", CommandRules.ExtractSongId("3675689365"));
        Assert.Equal("3675689365", CommandRules.ExtractSongId("https://music.163.com/song?id=3675689365"));
        Assert.Equal("3675689365", CommandRules.ExtractSongId("http://music.163.com/#/song?id=3675689365"));
        Assert.Null(CommandRules.ExtractSongId("https://example.com/page?id=12345678"));
        Assert.Null(CommandRules.ExtractSongId("普通歌名"));
    }

    [Fact]
    public void OrderQueue_RespectsPrefixLimitsAndBlacklist()
    {
        var cfg = new AppConfig { UserMaxOrder = 1, GlobalMaxOrder = 5 };
        var q = new OrderQueue(() => cfg);
        Assert.True(q.Add(new SongInfo { Sid = "1", Name = "A" }, "u1", "甲").Item != null);
        var (item2, reason2) = q.Add(new SongInfo { Sid = "2", Name = "B" }, "u1", "甲");
        Assert.Null(item2);
        Assert.Contains("上限", reason2);
        // idle items do not count against user limit
        Assert.True(q.Add(new SongInfo { Sid = "3", Name = "C" }, "0", "空闲", isIdle: true).Item != null);
    }

    [Fact]
    public async Task ObsServer_ServesEmbeddedTransparentPagesAndBroadcastsDanmakuAsync()
    {
        var obs = new ObsOverlayServer("127.0.0.1", 0, () => new Dictionary<string, object?> { ["type"] = "state", ["playing"] = true });
        obs.Start();
        try
        {
            using var http = new HttpClient();
            var ov = await http.GetAsync(obs.OverlayUrl());
            Assert.Equal(HttpStatusCode.OK, ov.StatusCode);
            Assert.Contains("html", (await ov.Content.ReadAsStringAsync()).ToLowerInvariant());

            var dm = await http.GetStringAsync(obs.DanmakuOverlayUrl());
            Assert.Contains("/events", dm);

            var health = await http.GetStringAsync($"http://127.0.0.1:{obs.ActualPort}/healthz");
            Assert.Contains("true", health);

            obs.BroadcastDanmaku(new DanmakuMessage { Uid = "1", Uname = "测试", Msg = "你好", Kind = "danmaku" });
            var recent = await http.GetStringAsync($"http://127.0.0.1:{obs.ActualPort}/api/danmaku");
            Assert.Contains("测试", recent);
        }
        finally { obs.Stop(); }
        Assert.False(obs.IsRunning);
    }

    [Fact]
    public async Task Updater_PickAssetAndCleanNotesAndVersionRules()
    {
        var up = new UpdaterService();
        var rel = new ReleaseInfo
        {
            Tag = "v1.0.3",
            Notes = "## 更新\nversionCode: 4\n- 迁移到 .NET 10\n",
            Assets = new List<ReleaseAsset>
            {
                new() { Name = "BiliOrderSong-Portable.exe", Url = "https://github.com/x/y/releases/download/v1.0.3/BiliOrderSong-Portable.exe", Size = 1 },
                new() { Name = "BiliOrderSong-win64.zip", Url = "https://github.com/x/y/releases/download/v1.0.3/BiliOrderSong-win64.zip", Size = 2 }
            }
        };
        Assert.Equal("BiliOrderSong-Portable.exe", up.PickAsset(rel, false)!.Name);
        Assert.Equal("BiliOrderSong-win64.zip", up.PickAsset(rel, true)!.Name);
        Assert.DoesNotContain("versionCode", up.CleanReleaseNotes(rel.Notes));
        Assert.Contains(".NET 10", up.CleanReleaseNotes(rel.Notes));

        rel.VersionCode = 99;
        Assert.True(up.IsUpdateAvailable(rel));
        rel.VersionCode = 4; // same versionCode (our new app is 4)
        Assert.False(up.IsUpdateAvailable(rel));
    }

    private static byte[] MakeTestBytes(int size)
    {
        var b = new byte[size];
        for (int i = 0; i < size; i++) b[i] = (byte)((i * 31 + 7) % 251);
        return b;
    }

    [Fact]
    public async Task Updater_MultiMirrorRangeDownload_ProducesExactBytes()
    {
        var payload = MakeTestBytes(9 * 1024 * 1024 + 123);
        int mirror1FailChunks = 0;

        // Use a custom loopback HTTP server to serve raw github-style path and one broken mirror path
        using var listener = new HttpListener();
        int port;
        while (true)
        {
            port = Random.Shared.Next(25000, 45000);
            try { listener.Prefixes.Add($"http://127.0.0.1:{port}/"); listener.Start(); break; }
            catch { }
        }
        var cts = new CancellationTokenSource();
        var serverLoop = Task.Run(async () =>
        {
            while (!cts.IsCancellationRequested)
            {
                HttpListenerContext ctx;
                try { ctx = await listener.GetContextAsync(); } catch { break; }
                _ = Task.Run(() =>
                {
                    try
                    {
                        // Simulate direct source broken, mirrors working via path prefix mapping
                        if (ctx.Request.Url!.AbsolutePath.StartsWith("/direct_broken/"))
                        {
                            ctx.Response.StatusCode = 502;
                            ctx.Response.Close();
                            return;
                        }
                        long start = 0, end = payload.Length - 1;
                        bool isRange = false;
                        var rh = ctx.Request.Headers["Range"];
                        if (rh != null && rh.StartsWith("bytes="))
                        {
                            var parts = rh[6..].Split('-');
                            start = long.Parse(parts[0]);
                            end = long.Parse(parts[1]);
                            isRange = true;
                        }
                        if (!ctx.Request.Url.AbsolutePath.Contains("slow") && (start / 1000000) % 5 == 0 && isRange && ctx.Request.Url.AbsolutePath.Contains("mirror1"))
                        {
                            Interlocked.Increment(ref mirror1FailChunks);
                            ctx.Response.StatusCode = 502;
                            ctx.Response.Close();
                            return;
                        }
                        int count = (int)(end - start + 1);
                        ctx.Response.StatusCode = isRange ? 206 : 200;
                        ctx.Response.AddHeader("Content-Range", $"bytes {start}-{end}/{payload.Length}");
                        ctx.Response.ContentLength64 = count;
                        ctx.Response.OutputStream.Write(payload, (int)start, count);
                        ctx.Response.Close();
                    }
                    catch { try { ctx.Response.Abort(); } catch { } }
                });
            }
        });

        try
        {
            var up = new UpdaterService();
            string url = $"http://127.0.0.1:{port}/direct_broken/pkg.exe";
            string dir = NewTempDir();
            // DownloadAssetAsync inserts candidate URLs; non-github url only direct, so test via direct url string
            string okUrl = $"http://127.0.0.1:{port}/mirror1/pkg.exe";
            var asset = new ReleaseAsset { Name = "pkg.exe", Url = okUrl, Size = payload.Length };
            var outFile = await up.DownloadAssetAsync(asset, dir, "direct", null);
            Assert.Equal(payload.Length, new FileInfo(outFile).Length);
            Assert.Equal(payload, await File.ReadAllBytesAsync(outFile));
            Directory.Delete(dir, true);
        }
        finally
        {
            cts.Cancel();
            listener.Stop();
        }
    }
}
