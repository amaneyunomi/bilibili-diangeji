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
              Assert.Contains("payload.item || payload.danmaku || payload.data", dm);
              Assert.Contains("loadHistory(true)", dm);

            var health = await http.GetStringAsync($"http://127.0.0.1:{obs.ActualPort}/healthz");
            Assert.Contains("true", health);

              using var sseRequest = new HttpRequestMessage(HttpMethod.Get, $"http://127.0.0.1:{obs.ActualPort}/events");
              using var sseResponse = await http.SendAsync(sseRequest, HttpCompletionOption.ResponseHeadersRead);
              using var sseStream = await sseResponse.Content.ReadAsStreamAsync();
              var sseBuffer = new byte[65536];
              var sseText = "";
              using var sseCts = new CancellationTokenSource(TimeSpan.FromSeconds(5));
              obs.BroadcastDanmaku(new DanmakuMessage { Uid = "2", Uname = "实时用户", Msg = "实时弹幕", Kind = "danmaku" });
              while (!sseText.Contains("\"type\":\"danmaku\"") && !sseCts.IsCancellationRequested)
              {
                  var read = await sseStream.ReadAsync(sseBuffer, sseCts.Token);
                  if (read == 0) break;
                  sseText += System.Text.Encoding.UTF8.GetString(sseBuffer, 0, read);
              }
              Assert.Contains("\"item\"", sseText);
              Assert.Contains("实时弹幕", sseText);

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

    [Fact]
    public void Updater_AutoMirror_PrefersMirrorsOverDirect()
    {
        var up = new UpdaterService();
        Assert.Equal("自动选择", up.DefaultMirrorChoice);
        Assert.StartsWith("自动选择（镜像加速优先", up.DescribeMirrorChoice("自动"));
        var urls = up.DownloadUrlCandidates("https://github.com/amaneyunomi/bilibili-diangeji/releases/download/v1/a.zip", "自动选择");
        Assert.True(urls.Count >= 5);
        Assert.StartsWith("https://gh-", urls[0]);
        Assert.Equal("https://github.com/amaneyunomi/bilibili-diangeji/releases/download/v1/a.zip", urls[^1]);
        var directOnly = up.DownloadUrlCandidates("https://github.com/x/y/releases/download/v1/a.zip", "direct");
        Assert.Single(directOnly);
    }

    [Fact]
    public async Task Updater_ApplyUpdateEndToEnd_FolderInstall_ReplacesAndRestarts()
    {
        if (!OperatingSystem.IsWindows()) return;
        var root = NewTempDir();
        var installDir = Path.Combine(root, "install");
        Directory.CreateDirectory(installDir);
        string binDir = AppContext.BaseDirectory;
        foreach (var file in Directory.EnumerateFiles(binDir, "*", SearchOption.TopDirectoryOnly))
            File.Copy(file, Path.Combine(installDir, Path.GetFileName(file)), true);

        string targetExe = Path.Combine(installDir, "BiliOrderSong.exe");
        var zipPath = Path.Combine(root, "update.zip");
        string markerContent = "updated-marker-" + Guid.NewGuid().ToString("N");
        File.WriteAllText(targetExe, "old-exe-placeholder");
        File.WriteAllText(Path.Combine(installDir, "BiliOrderSong.dll"), "old-dll-placeholder");
        using (var fs = new FileStream(zipPath, FileMode.Create))
        using (var archive = new ZipArchive(fs, ZipArchiveMode.Create))
        {
            var e1 = archive.CreateEntry("BiliOrderSong.exe");
            using (var s = e1.Open())
            using (var src = new FileStream(Path.Combine(Environment.SystemDirectory, "whoami.exe"), FileMode.Open, FileAccess.Read))
                await src.CopyToAsync(s);
            var eDll = archive.CreateEntry("BiliOrderSong.dll");
            using (var w = new StreamWriter(eDll.Open())) await w.WriteAsync("new-dll-content");
            var e2 = archive.CreateEntry("update_marker.txt");
            using (var w = new StreamWriter(e2.Open())) await w.WriteAsync(markerContent);
        }

        var unpackDir = Path.Combine(root, "unpacked");
        LegacyMigrationService.ExtractZipSafe(zipPath, unpackDir);
        File.WriteAllText(Path.Combine(installDir, "stale_user_config.json"), "{\"keep\":true}");

        var applyTask = Task.Run(() => UpdaterService.RunApplyUpdateFromCli(new[]
        {
            "--apply-update",
            "--pid", "0",
            "--source", unpackDir,
            "--target", targetExe,
            "--restart-target", targetExe
        }));

        var finished = await Task.WhenAny(applyTask, Task.Delay(TimeSpan.FromSeconds(25)));
        Assert.Same(applyTask, finished);
        Assert.Equal(0, await applyTask);
        Assert.True(File.Exists(Path.Combine(installDir, "update_marker.txt")));
        Assert.Equal(markerContent, File.ReadAllText(Path.Combine(installDir, "update_marker.txt")));
        Assert.Equal(new FileInfo(Path.Combine(Environment.SystemDirectory, "whoami.exe")).Length, new FileInfo(targetExe).Length);
        Assert.Equal("new-dll-content", File.ReadAllText(Path.Combine(installDir, "BiliOrderSong.dll")));
        Assert.True(File.Exists(Path.Combine(installDir, "stale_user_config.json")));
        for (int i = 0; i < 15; i++)
        {
            try { Directory.Delete(root, true); break; }
            catch (IOException) { await Task.Delay(300); }
            catch (UnauthorizedAccessException) { await Task.Delay(300); }
        }
    }

    [Fact]
    public void FolderModeExe_CopyToIsolatedDir_CanRunApplyUpdateCli()
    {
        if (!OperatingSystem.IsWindows()) return;
        var dir = new DirectoryInfo(AppContext.BaseDirectory);
        while (dir != null && !File.Exists(Path.Combine(dir.FullName, "BiliOrderSong.slnx")))
            dir = dir.Parent;
        Assert.NotNull(dir);
        string root = Path.Combine(dir!.FullName, "out", "publish", "folder");
        string sourceExe = Path.Combine(root, "BiliOrderSong.exe");
        if (!File.Exists(sourceExe)) return;

        string isolated = Path.Combine(Path.GetTempPath(), "bos_cli_copy_" + Guid.NewGuid().ToString("N")[..8]);
        Directory.CreateDirectory(isolated);
        foreach (var f in Directory.EnumerateFiles(root, "*", SearchOption.AllDirectories))
        {
            var rel = Path.GetRelativePath(root, f);
            var dst = Path.Combine(isolated, rel);
            Directory.CreateDirectory(Path.GetDirectoryName(dst)!);
            File.Copy(f, dst, true);
        }
        File.Copy(Path.Combine(isolated, "BiliOrderSong.exe"), Path.Combine(isolated, "BiliOrderSongRunnerTest.exe"), true);
        var psi = new System.Diagnostics.ProcessStartInfo
        {
            FileName = Path.Combine(isolated, "BiliOrderSongRunnerTest.exe"),
            WorkingDirectory = isolated,
            UseShellExecute = false,
            RedirectStandardError = true,
            RedirectStandardOutput = true
        };
        psi.ArgumentList.Add("--apply-update");
        psi.ArgumentList.Add("--pid");
        psi.ArgumentList.Add("0");
        psi.ArgumentList.Add("--source");
        psi.ArgumentList.Add(Path.Combine(isolated, "nonexistent_source_xyz"));
        psi.ArgumentList.Add("--target");
        psi.ArgumentList.Add(Path.Combine(isolated, "dummy_target.exe"));
        psi.ArgumentList.Add("--no-restart");
        foreach (var key in psi.Environment.Keys.Where(k => k.StartsWith("DOTNET_", StringComparison.OrdinalIgnoreCase) ||
                     k.StartsWith("COMPlus_", StringComparison.OrdinalIgnoreCase)).ToList())
            psi.Environment.Remove(key);
        using var proc = System.Diagnostics.Process.Start(psi)!;
        bool exited = proc.WaitForExit(20000);
        Assert.True(exited, "isolated folder-mode copy should exit promptly");
        string stderr = proc.StandardError.ReadToEnd();
        Assert.True(proc.ExitCode is 0 or 2, $"unexpected exit code (runtime crash?): {proc.ExitCode}\nstderr: {stderr}");
        Directory.Delete(isolated, true);
    }
}
