using System.IO.Compression;
using BiliOrderSong.Core.Update;
using BiliOrderSong.Core.Services;
using Xunit;

namespace BiliOrderSong.Tests;

public class MigrationTests
{
    private static string TempDir()
    {
        var d = Path.Combine(Path.GetTempPath(), "bos_mig_test_" + Guid.NewGuid().ToString("N")[..8]);
        Directory.CreateDirectory(d);
        return d;
    }

    [Fact]
    public void ApplyUpdate_MigratesLegacyPythonLayout_CleansInternalAndBacksUpPortable()
    {
        var root = TempDir();
        var target = Path.Combine(root, "旧版安装 目录");
        Directory.CreateDirectory(Path.Combine(target, "_internal"));
        File.WriteAllBytes(Path.Combine(target, "_internal", "python312.dll"), new byte[] { 1, 2, 3 });
        File.WriteAllBytes(Path.Combine(target, "BiliOrderSong-Portable.exe"), new byte[] { 1, 1, 1 });

        var srcDir = Path.Combine(root, "src");
        Directory.CreateDirectory(srcDir);
        File.WriteAllBytes(Path.Combine(srcDir, "BiliOrderSong.exe"), new byte[] { 9, 9, 9 });
        File.WriteAllBytes(Path.Combine(srcDir, "BiliOrderSong.Core.dll"), new byte[] { 8, 8 });
        File.WriteAllText(Path.Combine(srcDir, "快速使用说明.txt"), "说明");

        var zipPath = Path.Combine(root, "pkg.zip");
        using (var zip = ZipFile.Open(zipPath, ZipArchiveMode.Create))
        {
            zip.CreateEntryFromFile(Path.Combine(srcDir, "BiliOrderSong.exe"), "BiliOrderSong.exe");
            zip.CreateEntryFromFile(Path.Combine(srcDir, "BiliOrderSong.Core.dll"), "BiliOrderSong.Core.dll");
            zip.CreateEntryFromFile(Path.Combine(srcDir, "快速使用说明.txt"), "快速使用说明.txt");
        }

        try
        {
            var svc = new LegacyMigrationService();
            var detected = svc.DetectInstallDir(target, null);
            Assert.Equal(Path.GetFullPath(target), detected);

            var merged = svc.ApplyUpdate(zipPath, target, new ReleaseInfo
            {
                Tag = "v1.0.3",
                VersionCode = 4
            }, restart: false);

            Assert.Equal(Path.Combine(target, "BiliOrderSong.exe"), merged);
            Assert.True(File.Exists(Path.Combine(target, "BiliOrderSong.Core.dll")));
            Assert.True(File.Exists(Path.Combine(target, "快速使用说明.txt")));
            Assert.False(Directory.Exists(Path.Combine(target, "_internal")));
            Assert.False(File.Exists(Path.Combine(target, "BiliOrderSong-Portable.exe")));
            Assert.True(File.Exists(Path.Combine(target, "legacy_backup", "BiliOrderSong-Portable.exe")));
            var vj = File.ReadAllText(Path.Combine(target, "version.json"));
            Assert.Contains("\"versionCode\":4", vj.Replace(" ", ""));
            Assert.True(vj.StartsWith('{'));
        }
        finally { Directory.Delete(root, true); }
    }

    [Fact]
    public void ExtractZipSafe_RejectsZipSlipEntries()
    {
        var dir = TempDir();
        try
        {
            var zipPath = Path.Combine(dir, "evil.zip");
            using (var zip = ZipFile.Open(zipPath, ZipArchiveMode.Create))
            {
                zip.CreateEntry("../escape.txt");
            }
            Assert.Throws<Exception>(() => LegacyMigrationService.ExtractZipSafe(zipPath, Path.Combine(dir, "out")));
            Assert.False(File.Exists(Path.Combine(dir, "escape.txt")));
        }
        finally { Directory.Delete(dir, true); }
    }

    [Fact]
    public void CoverUrl_And_MirrorOption_DisplayFixed()
    {
        Assert.Equal("https://p1.music.126.net/a.jpg", OrderQueue.NormalizeCoverUrl("http://p1.music.126.net/a.jpg"));
        Assert.Equal("https://i0.hdslb.com/bfs/archive/a.jpg", OrderQueue.NormalizeCoverUrl("https://i0.hdslb.com/bfs/archive/a.jpg"));
        var opt = new BiliOrderSong.Core.Update.MirrorOption { Key = "自动选择", Label = "自动选择（直连优先，失败自动切换镜像）" };
        Assert.Equal(opt.Label, opt.ToString());
    }
}
