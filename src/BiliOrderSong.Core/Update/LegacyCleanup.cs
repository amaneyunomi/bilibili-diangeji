namespace BiliOrderSong.Core.Update;

public static class LegacyCleanup
{
    public static void CleanupLegacyPythonInternalIfNeeded(string targetDir, Action<string>? log = null)
    {
        try
        {
            var legacyDir = Path.Combine(targetDir, "_internal");
            if (!Directory.Exists(legacyDir)) return;
            if (File.Exists(Path.Combine(legacyDir, "BiliOrderSong.Core.dll"))) return;
            bool isPyInstaller = File.Exists(Path.Combine(legacyDir, "python312.dll")) ||
                                 File.Exists(Path.Combine(legacyDir, "python311.dll"));
            if (!isPyInstaller) return;

            var trash = Path.Combine(targetDir, "_legacy_pyinternal_" + Guid.NewGuid().ToString("N")[..6] + ".old");
            Directory.Move(legacyDir, trash);
            Task.Run(() =>
            {
                for (int i = 0; i < 5; i++)
                {
                    try { Directory.Delete(trash, true); return; }
                    catch { Thread.Sleep(2000); }
                }
            });
            log?.Invoke("已清理旧版 Python 运行库残留（约 180MB）");
        }
        catch (Exception ex)
        {
            log?.Invoke("清理旧运行库残留跳过: " + ex.Message);
        }
    }
}
