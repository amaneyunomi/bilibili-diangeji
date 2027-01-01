using System.Diagnostics;
using System.IO.Compression;
using System.Text.Json;
using BiliOrderSong.Core.Models;

namespace BiliOrderSong.Core.Update;

public sealed class UpdaterService : IUpdaterService
{
    public string DefaultMirrorChoice => "自动选择";

    public IReadOnlyList<MirrorOption> MirrorOptions { get; } = new List<MirrorOption>
    {
        new() { Key = "自动选择", Label = "自动选择（直连优先，失败自动切换镜像）", Url = "", SupportsApi = false },
        new() { Key = "direct", Label = "GitHub 官方直连", Url = "", SupportsApi = true },
        new() { Key = "gh-proxy", Label = "gh-proxy.com（支持 API 与下载）", Url = "https://gh-proxy.com/", SupportsApi = true },
        new() { Key = "gh-proxy-org", Label = "gh-proxy.org（下载加速）", Url = "https://gh-proxy.org/", SupportsApi = false },
        new() { Key = "ghproxy-net", Label = "ghproxy.net（下载加速）", Url = "https://ghproxy.net/", SupportsApi = false },
        new() { Key = "ghproxy-monkeyray", Label = "ghproxy.monkeyray.net（下载加速）", Url = "https://ghproxy.monkeyray.net/", SupportsApi = false },
    };

    private static readonly HttpClient SharedHttp = CreateHttp();

    private static HttpClient CreateHttp()
    {
        var handler = new HttpClientHandler { AllowAutoRedirect = true, MaxAutomaticRedirections = 10 };
        var c = new HttpClient(handler) { Timeout = TimeSpan.FromSeconds(30) };
        c.DefaultRequestHeaders.TryAddWithoutValidation("User-Agent", "BiliOrderSong-Updater/" + AppVersion.Version);
        return c;
    }

    public string NormalizeMirrorChoice(string? choice)
    {
        var s = (choice ?? "").Trim();
        if (s.Length == 0 || s.Equals("auto", StringComparison.OrdinalIgnoreCase)) return DefaultMirrorChoice;
        foreach (var opt in MirrorOptions)
            if (s.Equals(opt.Key, StringComparison.OrdinalIgnoreCase) ||
                s.Equals(opt.Url, StringComparison.OrdinalIgnoreCase) ||
                s.Equals(opt.Label.Split('（')[0], StringComparison.OrdinalIgnoreCase))
                return opt.Key;
        return s;
    }

    public string DescribeMirrorChoice(string? choice)
    {
        var key = NormalizeMirrorChoice(choice);
        return MirrorOptions.FirstOrDefault(o => o.Key == key)?.Label ?? (choice ?? DefaultMirrorChoice);
    }

    private List<MirrorOption> CandidateMirrors(string mirror)
    {
        var c = NormalizeMirrorChoice(mirror);
        if (c == "direct") return MirrorOptions.Where(o => o.Key == "direct").ToList();
        if (c == DefaultMirrorChoice) return MirrorOptions.ToList();
        var selected = MirrorOptions.FirstOrDefault(o => o.Key == c || o.Url.TrimEnd('/') == c.TrimEnd('/'));
        if (selected == null) return MirrorOptions.ToList();
        var list = new List<MirrorOption> { selected };
        foreach (var o in MirrorOptions.Where(o => o.Url.Length > 0 && o.Key != selected.Key)) list.Add(o);
        list.Add(MirrorOptions.First(o => o.Key == "direct"));
        return list;
    }

    public List<string> DownloadUrlCandidates(string rawUrl, string mirror)
    {
        var direct = rawUrl.Trim();
        var urls = new List<string>();
        bool isGithub = direct.StartsWith("https://github.com/") || direct.StartsWith("http://github.com/");
        foreach (var opt in CandidateMirrors(mirror))
        {
            if (opt.Url.Length == 0) urls.Add(direct);
            else if (isGithub) urls.Add(opt.Url + direct);
        }
        if (!urls.Contains(direct)) urls.Insert(0, direct);
        return urls.Distinct().ToList();
    }

    public async Task<ReleaseInfo?> FetchLatestReleaseAsync(string mirror, CancellationToken ct = default)
    {
        var apiOpts = CandidateMirrors(mirror).Where(o => o.SupportsApi).ToList();
        if (apiOpts.Count == 0) apiOpts.Add(MirrorOptions.First(o => o.Key == "direct"));
        var apiBase = $"https://api.github.com/repos/{AppVersion.RepoOwner}/{AppVersion.RepoName}/releases";
        var errors = new List<string>();
        foreach (var opt in apiOpts)
        {
            var url = (opt.Url.Length == 0 ? apiBase : opt.Url.TrimEnd('/') + "/" + apiBase) + "/latest";
            try
            {
                using var resp = await SharedHttp.GetAsync(url, ct);
                if (resp.StatusCode == System.Net.HttpStatusCode.NotFound)
                {
                    var listUrl = (opt.Url.Length == 0 ? apiBase : opt.Url.TrimEnd('/') + "/" + apiBase);
                    using var lr = await SharedHttp.GetAsync(listUrl, ct);
                    if (lr.IsSuccessStatusCode)
                    {
                        var arr = await lr.Content.ReadAsStringAsync(ct);
                        using var listDoc = JsonDocument.Parse(arr);
                        foreach (var el in listDoc.RootElement.EnumerateArray())
                        {
                            var info = ParseReleaseElement(el);
                            if (info != null) { info.MirrorKey = NormalizeMirrorChoice(mirror); return info; }
                        }
                        return null;
                    }
                    continue;
                }
                if (!resp.IsSuccessStatusCode) { errors.Add($"{opt.Label}: HTTP {(int)resp.StatusCode}"); continue; }
                var body = await resp.Content.ReadAsStringAsync(ct);
                using var doc = JsonDocument.Parse(body);
                var rel = ParseReleaseElement(doc.RootElement);
                if (rel != null) { rel.MirrorKey = NormalizeMirrorChoice(mirror); return rel; }
                return null;
            }
            catch (Exception ex) { errors.Add($"{opt.Label}: {ex.Message}"); }
        }
        throw new Exception("所有更新源均连接失败：" + string.Join("；", errors.Take(3)));
    }

    private static ReleaseInfo? ParseReleaseElement(JsonElement el)
    {
        if (el.ValueKind != JsonValueKind.Object) return null;
        if (el.TryGetProperty("draft", out var d) && d.ValueKind == JsonValueKind.True) return null;
        var tag = el.TryGetProperty("tag_name", out var t) ? t.GetString() ?? "" : "";
        if (tag.Length == 0) return null;
        var info = new ReleaseInfo
        {
            Tag = tag,
            Name = el.TryGetProperty("name", out var n) ? n.GetString() ?? tag : tag,
            Notes = el.TryGetProperty("body", out var b) ? b.GetString() ?? "" : "",
            HtmlUrl = el.TryGetProperty("html_url", out var u) ? u.GetString() ?? "" : ""
        };
        if (el.TryGetProperty("assets", out var assets) && assets.ValueKind == JsonValueKind.Array)
        {
            foreach (var a in assets.EnumerateArray())
            {
                info.Assets.Add(new ReleaseAsset
                {
                    Name = a.TryGetProperty("name", out var an) ? an.GetString() ?? "" : "",
                    Url = a.TryGetProperty("browser_download_url", out var au) ? au.GetString() ?? "" : "",
                    Size = a.TryGetProperty("size", out var asz) && asz.ValueKind == JsonValueKind.Number ? asz.GetInt64() : 0
                });
            }
        }
        return info;
    }

    public string CleanReleaseNotes(string? notes)
    {
        var s = System.Text.RegularExpressions.Regex.Replace(notes ?? "",
            @"(?im)^\s*version[_\-]?code\s*[:=]\s*[""']?\d+[""']?[^\S\n]*(?:\r?\n|$)", "");
        return System.Text.RegularExpressions.Regex.Replace(s, @"\n{3,}", "\n\n").Trim();
    }

    public bool IsUpdateAvailable(ReleaseInfo? release)
    {
        if (release == null) return false;
        int? code = release.VersionCode;
        if (code == null)
        {
            var vAsset = release.Assets.FirstOrDefault(a =>
            {
                var n = a.Name.ToLowerInvariant();
                return n is "version.json" or "update.json" || n.EndsWith("-version.json");
            });
            if (vAsset != null) code = TryFetchRemoteVersionCode(vAsset);
            if (code == null)
            {
                var m = System.Text.RegularExpressions.Regex.Match(release.Tag, @"version[_\-]?code\s*[:=]\s*(\d+)", System.Text.RegularExpressions.RegexOptions.IgnoreCase);
                if (m.Success) code = int.Parse(m.Groups[1].Value);
            }
        }
        if (code.HasValue) return code.Value > AppVersion.VersionCode;
        return ParseVer(release.Tag) > ParseVer(AppVersion.Version);
    }

    private int? TryFetchRemoteVersionCode(ReleaseAsset asset)
    {
        foreach (var u in DownloadUrlCandidates(asset.Url, DefaultMirrorChoice))
        {
            try
            {
                using var cts = new CancellationTokenSource(TimeSpan.FromSeconds(6));
                using var r = SharedHttp.GetAsync(u, cts.Token).GetAwaiter().GetResult();
                if (!r.IsSuccessStatusCode) continue;
                using var doc = JsonDocument.Parse(r.Content.ReadAsStringAsync().GetAwaiter().GetResult());
                if (doc.RootElement.TryGetProperty("versionCode", out var vc) && vc.TryGetInt32(out var n)) return n;
            }
            catch { }
        }
        return null;
    }

    private static Version ParseVer(string tag)
    {
        var parts = System.Text.RegularExpressions.Regex.Matches(tag.TrimStart('v', 'V'), @"\d+")
            .Select(m => int.TryParse(m.Value, out var v) ? v : 0).Take(4).ToList();
        while (parts.Count < 3) parts.Add(0);
        return new Version(parts[0], parts[1], parts[2]);
    }

    public ReleaseAsset? PickAsset(ReleaseInfo? release, bool preferZip)
    {
        if (release == null) return null;
        var ext = preferZip ? ".zip" : ".exe";
        var files = release.Assets.Where(a =>
            !string.IsNullOrWhiteSpace(a.Name) &&
            !a.Name.ToLowerInvariant().StartsWith("uninstall") &&
            a.Name.ToLowerInvariant().EndsWith(ext)).ToList();
        if (files.Count == 0) return null;
        int Score(ReleaseAsset a)
        {
            var n = a.Name.ToLowerInvariant();
            int v = 0;
            if (n.Contains("win")) v += 4;
            if (preferZip)
            {
                if (n.Contains("win64") || n.Contains("folder") || n.Contains("full")) v += 3;
                if (n.Contains("portable")) v -= 2;
            }
            else
            {
                if (n.Contains("portable")) v += 8;
                if (n.Contains("win64") || n.Contains("setup")) v -= 4;
            }
            return v * 1000 - a.Name.Length;
        }
        return files.OrderByDescending(Score).First();
    }

    public async Task<string> DownloadAssetAsync(ReleaseAsset asset, string destDir, string mirror,
        Action<long, long, double>? progressWithSpeed, CancellationToken ct = default)
    {
        Directory.CreateDirectory(destDir);
        var safeName = System.Text.RegularExpressions.Regex.Replace(asset.Name, @"[\\/:*?""<>|]", "_");
        var target = Path.Combine(destDir, safeName);
        var urls = DownloadUrlCandidates(asset.Url, mirror);

        var probes = await Task.WhenAll(urls.Select(u => ProbeAsync(u, ct)));
        var ranged = probes.Where(p => p.SupportsRange && p.SpeedBps > 0)
            .OrderByDescending(p => p.SpeedBps).Select(p => p.Url).ToList();
        var totalSize = asset.Size > 0 ? asset.Size : probes.FirstOrDefault(p => p.ContentLength > 0)?.ContentLength ?? 0;

        if (totalSize >= 8 * 1024 * 1024 && ranged.Count > 0)
        {
            try
            {
                await DownloadParallelAsync(ranged, target, totalSize, progressWithSpeed, ct);
                return target;
            }
            catch (OperationCanceledException) { throw; }
            catch { try { if (File.Exists(target)) File.Delete(target); } catch { } }
        }

        var ordered = new List<string>();
        foreach (var p in probes.OrderByDescending(p => Math.Max(0, p.SpeedBps)))
            if (!ordered.Contains(p.Url)) ordered.Add(p.Url);
        foreach (var u in urls) if (!ordered.Contains(u)) ordered.Add(u);

        foreach (var u in ordered)
        {
            ct.ThrowIfCancellationRequested();
            try
            {
                using var resp = await SharedHttp.GetAsync(u, HttpCompletionOption.ResponseHeadersRead, ct);
                resp.EnsureSuccessStatusCode();
                var total = resp.Content.Headers.ContentLength ?? (totalSize > 0 ? totalSize : 0);
                var sw = Stopwatch.StartNew();
                await using (var fs = File.Create(target))
                await using (var input = await resp.Content.ReadAsStreamAsync(ct))
                {
                    var buf = new byte[256 * 1024];
                    long recv = 0;
                    int n;
                    while ((n = await input.ReadAsync(buf, ct)) > 0)
                    {
                        await fs.WriteAsync(buf.AsMemory(0, n), ct);
                        recv += n;
                        if (recv % (512 * 1024) < 256 * 1024)
                            progressWithSpeed?.Invoke(recv, total, recv / Math.Max(0.05, sw.Elapsed.TotalSeconds));
                    }
                    progressWithSpeed?.Invoke(recv, total, recv / Math.Max(0.05, sw.Elapsed.TotalSeconds));
                }
                if (asset.Size > 0 && new FileInfo(target).Length != asset.Size)
                {
                    File.Delete(target);
                    continue;
                }
                return target;
            }
            catch (OperationCanceledException) { throw; }
            catch { try { if (File.Exists(target)) File.Delete(target); } catch { } }
        }
        throw new Exception("所有更新源下载均失败");
    }

    private sealed record ProbeResult(string Url, bool SupportsRange, double SpeedBps, long ContentLength);

    private static async Task<ProbeResult> ProbeAsync(string url, CancellationToken ct)
    {
        try
        {
            using var cts = CancellationTokenSource.CreateLinkedTokenSource(ct);
            cts.CancelAfter(TimeSpan.FromSeconds(7));
            var req = new HttpRequestMessage(HttpMethod.Get, url);
            req.Headers.TryAddWithoutValidation("Range", "bytes=0-65535");
            var sw = Stopwatch.StartNew();
            using var resp = await SharedHttp.SendAsync(req, HttpCompletionOption.ResponseHeadersRead, cts.Token);
            if (resp.StatusCode != System.Net.HttpStatusCode.PartialContent && resp.StatusCode != System.Net.HttpStatusCode.OK)
                return new ProbeResult(url, false, 0, 0);
            long crLen = 0;
            var cr = resp.Content.Headers.ContentRange;
            bool ranged = resp.StatusCode == System.Net.HttpStatusCode.PartialContent && cr != null;
            if (cr?.Length != null) crLen = cr.Length.Value;
            await using var s = await resp.Content.ReadAsStreamAsync(cts.Token);
            var buf = new byte[16384];
            long got = 0;
            while (got < 65536)
            {
                int n = await s.ReadAsync(buf.AsMemory(0, (int)Math.Min(buf.Length, 65536 - got)), cts.Token);
                if (n == 0) break;
                got += n;
            }
            sw.Stop();
            return new ProbeResult(url, ranged, got / Math.Max(0.001, sw.Elapsed.TotalSeconds), crLen > 0 ? crLen : (resp.Content.Headers.ContentLength ?? 0));
        }
        catch { return new ProbeResult(url, false, 0, 0); }
    }

    private static async Task DownloadParallelAsync(List<string> urls, string target, long totalSize,
        Action<long, long, double>? progress, CancellationToken ct)
    {
        int numChunks = Math.Clamp((int)Math.Ceiling(totalSize / (2.0 * 1024 * 1024)), 16, 32);
        long chunkSize = (totalSize + numChunks - 1) / numChunks;
        numChunks = (int)((totalSize + chunkSize - 1) / chunkSize);
        var parts = Enumerable.Range(0, numChunks).Select(i => target + $".part{i}").ToArray();
        foreach (var p in parts) if (File.Exists(p)) File.Delete(p);

        var done = new bool[numChunks];
        var attempts = new int[numChunks];
        var sw = Stopwatch.StartNew();
        using var sem = new SemaphoreSlim(16);

        async Task<bool> FetchChunkAsync(int idx)
        {
            long start = idx * chunkSize;
            long end = Math.Min(totalSize, (idx + 1) * chunkSize) - 1;
            long want = end - start + 1;
            string url = urls[(idx + attempts[idx]) % urls.Count];
            using var cts = CancellationTokenSource.CreateLinkedTokenSource(ct);
            cts.CancelAfter(TimeSpan.FromSeconds(60));
            try
            {
                var req = new HttpRequestMessage(HttpMethod.Get, url);
                req.Headers.TryAddWithoutValidation("Range", $"bytes={start}-{end}");
                using var resp = await SharedHttp.SendAsync(req, HttpCompletionOption.ResponseHeadersRead, cts.Token);
                if (resp.StatusCode != System.Net.HttpStatusCode.PartialContent) return false;
                await using (var fs = File.Create(parts[idx]))
                await using (var s = await resp.Content.ReadAsStreamAsync(cts.Token))
                {
                    var buf = new byte[65536];
                    long got = 0;
                    int n;
                    while ((n = await s.ReadAsync(buf.AsMemory(0, buf.Length), cts.Token)) > 0)
                    {
                        await fs.WriteAsync(buf.AsMemory(0, n), cts.Token);
                        got += n;
                    }
                    if (got != want) return false;
                }
                return true;
            }
            catch { return false; }
        }

        while (true)
        {
            ct.ThrowIfCancellationRequested();
            var pending = Enumerable.Range(0, numChunks).Where(i => !done[i]).ToList();
            if (pending.Count == 0) break;
            var tasks = pending.Select(async i =>
            {
                await sem.WaitAsync(ct);
                try { return (i, ok: await FetchChunkAsync(i)); }
                finally { sem.Release(); }
            }).ToArray();
            var results = await Task.WhenAll(tasks);
            bool anySuccess = false;
            foreach (var (i, ok) in results)
            {
                if (ok && !done[i]) { done[i] = true; anySuccess = true; }
                else if (!ok)
                {
                    attempts[i]++;
                    if (attempts[i] >= 8) throw new Exception($"分片 {i} 多次下载失败");
                }
            }
            long doneBytes = Enumerable.Range(0, numChunks).Where(i => done[i]).Sum(i => (long)Math.Min(totalSize, (i + 1) * chunkSize) - (i * chunkSize));
            progress?.Invoke(doneBytes, totalSize, doneBytes / Math.Max(0.1, sw.Elapsed.TotalSeconds));
            if (!anySuccess) await Task.Delay(300, ct);
        }

        using (var outFs = File.Create(target))
        {
            foreach (var p in parts)
            {
                await using var inFs = File.OpenRead(p);
                await inFs.CopyToAsync(outFs, 262144, ct);
            }
        }
        foreach (var p in parts) { try { File.Delete(p); } catch { } }
        if (new FileInfo(target).Length != totalSize) throw new Exception("合并文件大小不一致");
        progress?.Invoke(totalSize, totalSize, totalSize / Math.Max(0.1, sw.Elapsed.TotalSeconds));
    }

    public bool StartApplyUpdateAndExit(string downloadedPath)
    {
        var currentExe = Environment.ProcessPath ?? throw new Exception("无法定位当前 exe");
        if (!currentExe.EndsWith(".exe", StringComparison.OrdinalIgnoreCase)) return false;
        var restartExe = ResolveRestartTarget(currentExe, downloadedPath);
        var work = Path.Combine(Path.GetTempPath(), "BiliOrderSongUpdate_" + Guid.NewGuid().ToString("N")[..8]);
        Directory.CreateDirectory(work);
        string? unpackRoot = null;
        if (downloadedPath.EndsWith(".zip", StringComparison.OrdinalIgnoreCase))
        {
            unpackRoot = Path.Combine(work, "unpacked");
            Directory.CreateDirectory(unpackRoot);
            ZipFile.ExtractToDirectory(downloadedPath, unpackRoot, true);
        }

        var runner = Path.Combine(work, "BiliOrderSongUpdater.exe");
        File.Copy(currentExe, runner, true);
        var psi = new ProcessStartInfo
        {
            FileName = runner,
            UseShellExecute = false,
            WorkingDirectory = work,
            Arguments = $"--apply-update --pid {Environment.ProcessId} --source \"{(unpackRoot ?? downloadedPath)}\" --target \"{currentExe}\" --restart-target \"{restartExe}\" --cleanup-dir \"{work}\""
        };
        Process.Start(psi);
        return true;
    }

    public static bool IsPortableMode(string? exePath = null)
    {
        var exe = exePath ?? Environment.ProcessPath;
        if (string.IsNullOrEmpty(exe)) return true;
        var dir = Path.GetDirectoryName(Path.GetFullPath(exe));
        if (dir == null) return true;
        var name = Path.GetFileNameWithoutExtension(exe);
        if (name.Contains("Portable", StringComparison.OrdinalIgnoreCase)) return true;
        return !File.Exists(Path.Combine(dir, "BiliOrderSong.Core.dll")) &&
               !Directory.Exists(Path.Combine(dir, "_internal"));
    }

    private static string ResolveRestartTarget(string currentExe, string source)
    {
        var targetDir = Path.GetDirectoryName(currentExe)!;
        if (Directory.Exists(source))
        {
            var sameName = Directory.EnumerateFiles(source, Path.GetFileName(currentExe), SearchOption.AllDirectories).FirstOrDefault();
            if (sameName != null) return Path.Combine(targetDir, Path.GetFileName(currentExe));
            var anyExe = Directory.EnumerateFiles(source, "BiliOrderSong.exe", SearchOption.AllDirectories).FirstOrDefault();
            if (anyExe != null) return Path.Combine(targetDir, "BiliOrderSong.exe");
        }
        return currentExe;
    }

    public static int RunApplyUpdateFromCli(string[] args)
    {
        string? pidStr = null, source = null, target = null, cleanup = null, restartTarget = null;
        for (int i = 0; i < args.Length; i++)
        {
            if (i + 1 < args.Length)
            {
                switch (args[i])
                {
                    case "--pid": pidStr = args[i + 1]; break;
                    case "--source": source = args[i + 1]; break;
                    case "--target": target = args[i + 1]; break;
                    case "--restart-target": restartTarget = args[i + 1]; break;
                    case "--cleanup-dir": cleanup = args[i + 1]; break;
                }
            }
        }
        if (source == null || target == null) return 1;
        int pid = int.TryParse(pidStr, out var p) ? p : 0;
        var logFile = Path.Combine(cleanup ?? Path.GetTempPath(), "update.log");
        try
        {
            var deadline = DateTime.UtcNow.AddSeconds(90);
            while (DateTime.UtcNow < deadline && pid > 0)
            {
                try { var proc = Process.GetProcessById(pid); if (proc.HasExited) break; } catch { break; }
                Thread.Sleep(500);
            }
            Thread.Sleep(1200);

            var targetDir = Path.GetDirectoryName(Path.GetFullPath(target))!;
            Directory.CreateDirectory(targetDir);
            var srcDirInfo = new DirectoryInfo(source);
            if (srcDirInfo.Exists)
            {
                var targetName = Path.GetFileName(target);
                var foundExe = Directory.EnumerateFiles(source, targetName, SearchOption.AllDirectories).FirstOrDefault();
                var rootDir = foundExe != null ? new DirectoryInfo(foundExe).Parent!.FullName : source;
                MergeDirectory(rootDir, targetDir);
                CleanupLegacyPythonInternal(targetDir);
            }
            else if (File.Exists(source))
            {
                var bak = target + ".bak_update";
                try { if (File.Exists(target)) File.Move(target, bak, true); } catch { }
                File.Copy(source, target, true);
                CleanupLegacyPythonInternal(targetDir);
            }
            if (string.IsNullOrEmpty(restartTarget)) restartTarget = ResolveRestartTarget(target, source);
            File.AppendAllText(logFile, "replace succeeded\n");
        }
        catch (Exception ex)
        {
            try { File.AppendAllText(logFile, "replace FAILED: " + ex.Message + "\n"); } catch { }
            return 2;
        }

        try
        {
            if (!string.IsNullOrEmpty(restartTarget) && !restartTarget.Equals(target, StringComparison.OrdinalIgnoreCase))
                target = restartTarget;
            Process.Start(new ProcessStartInfo
            {
                FileName = target,
                WorkingDirectory = Path.GetDirectoryName(target)!,
                UseShellExecute = false
            });
        }
        catch { return 3; }

        if (cleanup != null)
        {
            Process.Start(new ProcessStartInfo
            {
                FileName = "cmd.exe",
                Arguments = $"/d /c ping 127.0.0.1 -n 4 >nul & rd /s /q \"{cleanup}\"",
                UseShellExecute = false,
                CreateNoWindow = true,
                WindowStyle = ProcessWindowStyle.Hidden
            });
        }
        return 0;
    }

    private static void CleanupLegacyPythonInternal(string targetDir)
    {
        LegacyCleanup.CleanupLegacyPythonInternalIfNeeded(targetDir);
    }

    private static void MergeDirectory(string srcDir, string destDir)
    {
        foreach (var srcFile in Directory.EnumerateFiles(srcDir, "*", SearchOption.AllDirectories))
        {
            var rel = Path.GetRelativePath(srcDir, srcFile);
            var dest = Path.Combine(destDir, rel);
            Directory.CreateDirectory(Path.GetDirectoryName(dest)!);
            for (int attempt = 0; attempt < 20; attempt++)
            {
                try
                {
                    if (File.Exists(dest))
                    {
                        try { File.Delete(dest); }
                        catch
                        {
                            var bak = dest + ".old_" + Guid.NewGuid().ToString("N")[..6];
                            File.Move(dest, bak, true);
                        }
                    }
                    File.Copy(srcFile, dest, true);
                    break;
                }
                catch
                {
                    if (attempt == 19) throw;
                    Thread.Sleep(500);
                }
            }
        }
    }
}
