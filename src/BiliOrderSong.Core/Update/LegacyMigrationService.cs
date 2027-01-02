using System.Diagnostics;
using System.IO.Compression;
using System.Reflection;
using System.Text;
using System.Text.Json;
using BiliOrderSong.Core.Models;

namespace BiliOrderSong.Core.Update;

public sealed class LegacyMigrationService
{
    private readonly IUpdaterService _updater;

    public LegacyMigrationService(IUpdaterService? updater = null)
    {
        _updater = updater ?? new UpdaterService();
    }

    public IUpdaterService Updater => _updater;

    public string? DetectInstallDir(string? hintDir = null, string? exeDir = null)
    {
        foreach (var dir in CandidateDirs(hintDir, exeDir))
        {
            if (string.IsNullOrWhiteSpace(dir) || !Directory.Exists(dir)) continue;
            if (File.Exists(Path.Combine(dir, "BiliOrderSong.exe"))) return Path.GetFullPath(dir);
            if (File.Exists(Path.Combine(dir, "BiliOrderSong-Portable.exe"))) return Path.GetFullPath(dir);
        }
        foreach (var dir in CandidateDirs(hintDir, exeDir))
        {
            if (string.IsNullOrWhiteSpace(dir) || !Directory.Exists(dir)) continue;
            try
            {
                foreach (var sub in Directory.EnumerateDirectories(dir, "BiliOrderSong*").Take(10))
                {
                    if (File.Exists(Path.Combine(sub, "BiliOrderSong.exe")) ||
                        File.Exists(Path.Combine(sub, "BiliOrderSong-Portable.exe")))
                        return Path.GetFullPath(sub);
                }
            }
            catch { }
        }
        return null;
    }

    private static IEnumerable<string> CandidateDirs(string? hintDir, string? exeDir)
    {
        if (!string.IsNullOrWhiteSpace(hintDir)) yield return hintDir;
        if (!string.IsNullOrWhiteSpace(exeDir))
        {
            yield return exeDir;
            var parent = Path.GetDirectoryName(exeDir);
            if (parent != null) yield return parent;
        }
        var desktop = Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory);
        if (!string.IsNullOrWhiteSpace(desktop))
        {
            yield return desktop;
            yield return Path.Combine(desktop, "BiliOrderSong");
        }
        var downloads = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.UserProfile), "Downloads");
        yield return downloads;
        yield return Path.Combine(downloads, "BiliOrderSong");
    }

    public async Task<ReleaseInfo> FetchLatestAsync(string mirror, CancellationToken ct = default)
    {
        return await _updater.FetchLatestReleaseAsync(mirror, ct)
            ?? throw new Exception("未找到可用的最新 Release。");
    }

    public ReleaseAsset? PickPackage(ReleaseInfo release)
    {
        return _updater.PickAsset(release, preferZip: true)
               ?? _updater.PickAsset(release, preferZip: false);
    }

    public async Task<string> DownloadPackageAsync(ReleaseInfo release, string destDir, string mirror,
        Action<long, long, double>? progress, CancellationToken ct = default)
    {
        var asset = PickPackage(release) ?? throw new Exception("Release 中未找到可用的安装包（zip/exe）。");
        return await _updater.DownloadAssetAsync(asset, destDir, mirror, progress, ct);
    }

    public string ApplyUpdate(string downloadedFile, string targetDir, ReleaseInfo? release = null,
        Action<string>? log = null, bool restart = true)
    {
        targetDir = Path.GetFullPath(targetDir);
        Directory.CreateDirectory(targetDir);
        downloadedFile = Path.GetFullPath(downloadedFile);

        log?.Invoke("正在关闭正在运行的点歌程序...");
        StopRunningProcesses();

        var workDir = Path.Combine(Path.GetTempPath(), "BiliOrderSongMigration_" + Guid.NewGuid().ToString("N")[..8]);
        Directory.CreateDirectory(workDir);
        try
        {
            string mainExe;
            if (downloadedFile.EndsWith(".zip", StringComparison.OrdinalIgnoreCase))
            {
                log?.Invoke("正在解压更新包...");
                var unpack = Path.Combine(workDir, "unpacked");
                ExtractZipSafe(downloadedFile, unpack);

                var foundExe = Directory.EnumerateFiles(unpack, "BiliOrderSong.exe", SearchOption.AllDirectories).FirstOrDefault();
                if (foundExe == null) throw new Exception("更新压缩包内未找到 BiliOrderSong.exe。");
                var innerRoot = Path.GetDirectoryName(foundExe)!;

                var oldPortable = Path.Combine(targetDir, "BiliOrderSong-Portable.exe");
                if (File.Exists(oldPortable) && !File.Exists(Path.Combine(innerRoot, "BiliOrderSong-Portable.exe")))
                {
                    var backup = Path.Combine(targetDir, "legacy_backup");
                    Directory.CreateDirectory(backup);
                    try { File.Move(oldPortable, Path.Combine(backup, "BiliOrderSong-Portable.exe"), true); } catch { }
                    log?.Invoke("旧便携版已备份至 legacy_backup 目录，避免误点旧程序。");
                }

                log?.Invoke("正在合并新架构文件到安装目录...");
                MergeDirectory(innerRoot, targetDir);
                mainExe = "BiliOrderSong.exe";
            }
            else
            {
                mainExe = "BiliOrderSong-Portable.exe";
                var targetExe = Path.Combine(targetDir, mainExe);
                var bak = targetExe + ".bak_migration";
                try { if (File.Exists(targetExe)) File.Move(targetExe, bak, true); } catch { }
                try
                {
                    File.Copy(downloadedFile, targetExe, true);
                    try { File.Delete(bak); } catch { }
                }
                catch
                {
                    if (File.Exists(bak)) File.Move(bak, targetExe, true);
                    throw;
                }
            }

            if (mainExe == "BiliOrderSong.exe")
            {
                LegacyCleanup.CleanupLegacyPythonInternalIfNeeded(targetDir, log);
                RemoveResidualLegacyPython(targetDir, log);
            }

            if (release != null)
            {
                int? code = release.VersionCode;
                if (code == null)
                {
                    var vAsset = release.Assets.FirstOrDefault(a => a.Name.Equals("version.json", StringComparison.OrdinalIgnoreCase));
                    if (vAsset != null)
                    {
                        try
                        {
                            using var http = new System.Net.Http.HttpClient { Timeout = TimeSpan.FromSeconds(10) };
                            http.DefaultRequestHeaders.UserAgent.ParseAdd("BiliOrderSongUpdater");
                            var txt = http.GetStringAsync(vAsset.Url).GetAwaiter().GetResult();
                            using var vd = JsonDocument.Parse(txt);
                            if (vd.RootElement.TryGetProperty("versionCode", out var vc) && vc.TryGetInt32(out var n)) code = n;
                        }
                        catch { }
                    }
                }
                var verName = release.Tag.TrimStart('v', 'V');
                var json = JsonSerializer.Serialize(new { versionName = verName, versionCode = code ?? 0 });
                File.WriteAllText(Path.Combine(targetDir, "version.json"), json, new UTF8Encoding(false));
            }

            var mergedExe = Path.Combine(targetDir, mainExe);
            if (!File.Exists(mergedExe)) throw new Exception("合并后未找到主程序：" + mergedExe);
            RepairShortcuts(targetDir, mergedExe, log);

            log?.Invoke("升级完成，配置与登录状态保持不变。");
            if (restart)
            {
                Process.Start(new ProcessStartInfo
                {
                    FileName = mergedExe,
                    WorkingDirectory = targetDir,
                    UseShellExecute = false
                });
            }
            return mergedExe;
        }
        finally
        {
            try { Directory.Delete(workDir, true); } catch { }
        }
    }

    public static void ExtractZipSafe(string zipPath, string destDir)
    {
        Directory.CreateDirectory(destDir);
        var fullDest = Path.GetFullPath(destDir);
        using var archive = ZipFile.OpenRead(zipPath);
        foreach (var entry in archive.Entries)
        {
            var rel = entry.FullName.Replace('/', Path.DirectorySeparatorChar);
            var target = Path.GetFullPath(Path.Combine(fullDest, rel));
            if (!target.StartsWith(fullDest + Path.DirectorySeparatorChar, StringComparison.OrdinalIgnoreCase) &&
                !target.Equals(fullDest, StringComparison.OrdinalIgnoreCase))
                throw new Exception("压缩包包含非法路径：" + entry.FullName);
            if (string.IsNullOrEmpty(entry.Name))
            {
                Directory.CreateDirectory(target);
                continue;
            }
            Directory.CreateDirectory(Path.GetDirectoryName(target)!);
            entry.ExtractToFile(target, true);
        }
    }

    private static void MergeDirectory(string srcDir, string destDir)
    {
        foreach (var srcFile in Directory.EnumerateFiles(srcDir, "*", SearchOption.AllDirectories))
        {
            var rel = Path.GetRelativePath(srcDir, srcFile);
            var dest = Path.Combine(destDir, rel);
            Directory.CreateDirectory(Path.GetDirectoryName(dest)!);
            for (int attempt = 0; attempt < 25; attempt++)
            {
                try
                {
                    if (File.Exists(dest))
                    {
                        try { File.Delete(dest); }
                        catch
                        {
                            var old = dest + ".old_" + Guid.NewGuid().ToString("N")[..6];
                            File.Move(dest, old, true);
                        }
                    }
                    File.Copy(srcFile, dest, true);
                    break;
                }
                catch when (attempt < 24)
                {
                    Thread.Sleep(500);
                }
            }
        }
    }

    private static void RemoveResidualLegacyPython(string targetDir, Action<string>? log)
    {
        try
        {
            var internalDir = Path.Combine(targetDir, "_internal");
            if (!Directory.Exists(internalDir)) return;
            if (!File.Exists(Path.Combine(targetDir, "BiliOrderSong.Core.dll"))) return;
            bool isPy = Directory.EnumerateFiles(internalDir, "python3*.dll").Any() ||
                        Directory.Exists(Path.Combine(internalDir, "PySide6"));
            if (isPy)
            {
                Directory.Delete(internalDir, true);
                log?.Invoke("已清理旧 Python 架构运行库目录 _internal。");
            }
        }
        catch (Exception ex)
        {
            log?.Invoke("清理 _internal 跳过：" + ex.Message);
        }
    }

    private static void StopRunningProcesses()
    {
        foreach (var name in new[] { "BiliOrderSong", "BiliOrderSong-Portable" })
        {
            Process[] procs;
            try { procs = Process.GetProcessesByName(name); } catch { continue; }
            foreach (var p in procs)
            {
                try
                {
                    if (p.Id == Environment.ProcessId) continue;
                    p.CloseMainWindow();
                }
                catch { }
            }
        }
        Thread.Sleep(1500);
        foreach (var name in new[] { "BiliOrderSong", "BiliOrderSong-Portable" })
        {
            Process[] procs;
            try { procs = Process.GetProcessesByName(name); } catch { continue; }
            foreach (var p in procs)
            {
                try
                {
                    if (p.Id == Environment.ProcessId) continue;
                    if (!p.HasExited) { p.Kill(true); p.WaitForExit(5000); }
                }
                catch { }
            }
        }
    }

    private static void RepairShortcuts(string targetDir, string mergedExe, Action<string>? log)
    {
        if (!OperatingSystem.IsWindows()) return;
        try
        {
            var type = Type.GetTypeFromProgID("WScript.Shell");
            if (type == null) return;
            var shell = Activator.CreateInstance(type)!;
            var desktop = Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory);
            var dirs = new[] { desktop, targetDir, Path.GetDirectoryName(targetDir) }
                .Where(d => !string.IsNullOrEmpty(d) && Directory.Exists(d)).Distinct().ToList();

            foreach (var dir in dirs)
            {
                foreach (var lnk in Directory.EnumerateFiles(dir!, "*.lnk"))
                {
                    try
                    {
                        dynamic sc = type.InvokeMember("CreateShortcut", BindingFlags.InvokeMethod, null, shell, new object[] { lnk })!;
                        string tp = sc.TargetPath;
                        var fn = Path.GetFileName(tp);
                        if (fn.Equals("BiliOrderSong-Portable.exe", StringComparison.OrdinalIgnoreCase) ||
                            fn.Equals("BiliOrderSong.exe", StringComparison.OrdinalIgnoreCase))
                        {
                            if (!tp.Equals(mergedExe, StringComparison.OrdinalIgnoreCase))
                            {
                                sc.TargetPath = mergedExe;
                                sc.WorkingDirectory = targetDir;
                                sc.IconLocation = mergedExe + ",0";
                                sc.Save();
                                log?.Invoke("已更新快捷方式：" + Path.GetFileName(lnk));
                            }
                        }
                    }
                    catch { }
                }
            }

            if (!string.IsNullOrEmpty(desktop) && Directory.Exists(desktop))
            {
                var newLnk = Path.Combine(desktop, "B站弹幕点歌助手.lnk");
                if (!File.Exists(newLnk))
                {
                    dynamic sc = type.InvokeMember("CreateShortcut", BindingFlags.InvokeMethod, null, shell, new object[] { newLnk })!;
                    sc.TargetPath = mergedExe;
                    sc.WorkingDirectory = targetDir;
                    sc.IconLocation = mergedExe + ",0";
                    sc.Save();
                }
            }
        }
        catch { }
    }
}
