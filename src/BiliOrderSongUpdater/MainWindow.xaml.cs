using System.IO;
using System.Windows;
using System.Windows.Controls;
using BiliOrderSong.Core.Models;
using BiliOrderSong.Core.Update;
namespace BiliOrderSongUpdater;

public partial class MainWindow : Window
{
    private readonly LegacyMigrationService _migration = new();
    private CancellationTokenSource? _cts;
    private bool _started;
    private readonly bool _cliSilent;
    private readonly string? _cliDir;
    private readonly string? _cliMirror;
    private readonly string? _cliTag;
    private readonly string? _cliFile;
    private readonly bool _cliNoRestart;
    private readonly bool _selfTest;

    public MainWindow()
    {
        var args = Environment.GetCommandLineArgs();
        _selfTest = args.Any(a => a == "--selftest");
        _cliSilent = _selfTest || args.Any(a => a == "--silent" || a == "-s");
        _cliNoRestart = args.Any(a => a == "--norestart");
        _cliDir = GetArgValue(args, "--dir");
        _cliMirror = GetArgValue(args, "--mirror");
        _cliTag = GetArgValue(args, "--tag");
        _cliFile = GetArgValue(args, "--file");

        InitializeComponent();
        Loaded += OnLoaded;
        Closing += (_, _) => _cts?.Cancel();
    }

    private static string? GetArgValue(string[] args, string name)
    {
        for (int i = 0; i < args.Length - 1; i++)
        {
            if (args[i].Equals(name, StringComparison.OrdinalIgnoreCase)) return args[i + 1];
        }
        return null;
    }

    private void OnLoaded(object sender, RoutedEventArgs e)
    {
        foreach (var m in _migration.Updater.MirrorOptions)
        {
            MirrorCombo.Items.Add(new ComboBoxItem { Content = m.Label, Tag = m.Key });
        }
        var initialMirror = _cliMirror ?? "自动选择";
        MirrorCombo.SelectedIndex = 0;
        for (int i = 0; i < MirrorCombo.Items.Count; i++)
        {
            if (MirrorCombo.Items[i] is ComboBoxItem item && item.Tag is string key &&
                key.Equals(initialMirror, StringComparison.OrdinalIgnoreCase))
            {
                MirrorCombo.SelectedIndex = i;
                break;
            }
        }

        if (_selfTest)
        {
            Log("更新程序自检通过。");
            StatusText.Text = "自检通过";
            Dispatcher.InvokeAsync(() => Application.Current.Shutdown(0),
                System.Windows.Threading.DispatcherPriority.ApplicationIdle);
            return;
        }

        string? dir = _migration.DetectInstallDir(_cliDir, AppContext.BaseDirectory);
        if (dir != null) TargetDirBox.Text = dir;
        else if (!string.IsNullOrEmpty(_cliDir)) TargetDirBox.Text = _cliDir;

        if (_cliSilent)
        {
            Dispatcher.InvokeAsync(() => _ = RunUpgradeAsync(), System.Windows.Threading.DispatcherPriority.Background);
        }
    }

    private void MirrorCombo_SelectionChanged(object sender, SelectionChangedEventArgs e)
    {
        if (!_started) return;
    }

    private string SelectedMirrorKey()
    {
        if (MirrorCombo.SelectedItem is ComboBoxItem item && item.Tag is string key) return key;
        return "自动选择";
    }

    private void BrowseDir_Click(object sender, RoutedEventArgs e)
    {
        var dlg = new Microsoft.Win32.OpenFolderDialog
        {
            Title = "选择点歌助手旧版安装目录（包含 BiliOrderSong.exe 的文件夹）",
            InitialDirectory = TargetDirBox.Text
        };
        if (dlg.ShowDialog() == true)
        {
            TargetDirBox.Text = dlg.FolderName;
        }
    }

    private void AutoFindDir_Click(object sender, RoutedEventArgs e)
    {
        var found = _migration.DetectInstallDir(TargetDirBox.Text, AppContext.BaseDirectory);
        if (found != null)
        {
            TargetDirBox.Text = found;
            Log("已自动找到安装目录：" + found);
        }
        else
        {
            Log("未自动找到安装目录，请手动点击「浏览」选择。");
        }
    }

    private async void StartButton_Click(object sender, RoutedEventArgs e)
    {
        if (_started) return;
        var confirm = MessageBox.Show(
            "开始升级将关闭正在运行的点歌助手，并覆盖程序目录中的旧文件（配置与登录信息不受影响）。\n\n是否立即开始？",
            "确认升级",
            MessageBoxButton.YesNo,
            MessageBoxImage.Question);
        if (confirm != MessageBoxResult.Yes) return;
        await RunUpgradeAsync();
    }

    private void CancelButton_Click(object sender, RoutedEventArgs e)
    {
        _cts?.Cancel();
        CancelButton.IsEnabled = false;
        StatusText.Text = "正在取消...";
    }

    private async Task RunUpgradeAsync()
    {
        _started = true;
        StartButton.IsEnabled = false;
        CancelButton.IsEnabled = true;
        _cts = new CancellationTokenSource();
        var ct = _cts.Token;

        try
        {
            string targetDir = TargetDirBox.Text.Trim();
            if (string.IsNullOrEmpty(targetDir) || !Directory.Exists(targetDir))
            {
                var found = _migration.DetectInstallDir(null, AppContext.BaseDirectory);
                if (found == null) throw new Exception("未能找到旧版安装目录，请手动指定包含 BiliOrderSong.exe 的目录。");
                targetDir = found;
                TargetDirBox.Text = targetDir;
            }

            ReleaseInfo? release = null;
            string pkgPath;
            string mirror = SelectedMirrorKey();

            if (!string.IsNullOrWhiteSpace(_cliFile))
            {
                if (!File.Exists(_cliFile)) throw new Exception("本地安装包不存在：" + _cliFile);
                pkgPath = Path.GetFullPath(_cliFile);
                Log("使用本地安装包：" + pkgPath);
                ProgressBar.Value = 100;
            }
            else
            {
                StatusText.Text = "正在检查最新 Release...";
                Log($"正在通过更新源「{_migration.Updater.DescribeMirrorChoice(mirror)}」查询最新版本...");

                if (!string.IsNullOrWhiteSpace(_cliTag))
                {
                    release = await FetchReleaseByTagAsync(_cliTag, mirror, ct);
                }
                else
                {
                    release = await _migration.FetchLatestAsync(mirror, ct);
                }
                var pkgAsset = _migration.PickPackage(release);
                if (pkgAsset == null) throw new Exception($"Release {release.Tag} 中未找到可用的安装包。");

                Log($"最新版本：{release.Tag}，安装包：{pkgAsset.Name}");
                var destDir = Path.Combine(Path.GetTempPath(), "BiliOrderSongUpdater_Download_" + Guid.NewGuid().ToString("N")[..8]);
                StatusText.Text = $"正在下载 {release.Tag}...";

                pkgPath = await Task.Run(() => _migration.DownloadPackageAsync(
                    release, destDir, mirror,
                    (recv, total, speed) =>
                    {
                        Dispatcher.BeginInvoke(() =>
                        {
                            if (total > 0)
                            {
                                var anim = new System.Windows.Media.Animation.DoubleAnimation(
                                    Math.Clamp(recv * 100.0 / total, 0, 100),
                                    TimeSpan.FromMilliseconds(220));
                                ProgressBar.BeginAnimation(ProgressBar.ValueProperty, anim);
                            }
                            StatusText.Text = total > 0
                                ? $"正在下载：{recv * 100 / total:F1}%（{recv / 1048576.0:F1}/{total / 1048576.0:F1} MB，{speed / 1048576.0:F2} MB/s）"
                                : $"正在下载：{recv / 1048576.0:F1} MB";
                        });
                    }, ct), ct);
            }

            ct.ThrowIfCancellationRequested();
            StatusText.Text = "正在安装并合并文件...";
            ProgressBar.IsIndeterminate = true;

            var finalRelease = release;
            var mergedExe = await Task.Run(() => _migration.ApplyUpdate(
                pkgPath, targetDir, finalRelease,
                msg => Dispatcher.BeginInvoke(() => Log(msg)),
                restart: !_cliNoRestart), ct);

            ProgressBar.IsIndeterminate = false;
            ProgressBar.Value = 100;
            StatusText.Text = "升级完成！";
            Log($"新版主程序：{mergedExe}");

            if (!_cliSilent)
            {
                MessageBox.Show(this, "升级完成，点击确定后更新程序将自动退出并删除自身。",
                    "升级完成", MessageBoxButton.OK, MessageBoxImage.Information);
            }
            CancelButton.IsEnabled = false;
            StartButton.IsEnabled = false;
            ScheduleSelfDelete();
            Application.Current.Shutdown(0);
        }
        catch (OperationCanceledException)
        {
            ProgressBar.IsIndeterminate = false;
            StatusText.Text = "已取消升级。";
            Log("用户取消了升级操作。");
            CancelButton.IsEnabled = false;
            StartButton.IsEnabled = true;
            _started = false;
            if (_cliSilent)
            {
                Application.Current.Shutdown(1);
            }
        }
        catch (Exception ex)
        {
            ProgressBar.IsIndeterminate = false;
            StatusText.Text = "升级失败：" + ex.Message;
            Log("升级失败：" + ex);
            CancelButton.IsEnabled = false;
            StartButton.IsEnabled = true;
            _started = false;
            if (_cliSilent)
            {
                Application.Current.Shutdown(2);
            }
            else
            {
                MessageBox.Show(this, "升级失败：\n" + ex.Message, "升级失败", MessageBoxButton.OK, MessageBoxImage.Error);
            }
        }
    }

    private static async Task<ReleaseInfo> FetchReleaseByTagAsync(string tag, string mirror, CancellationToken ct)
    {
        var urls = new List<string>();
        foreach (var opt in new UpdaterService().MirrorOptions.Where(o => o.SupportsApi || o.Key == "自动选择"))
        {
            var baseUrl = $"https://api.github.com/repos/{AppVersion.RepoOwner}/{AppVersion.RepoName}/releases/tags/{tag}";
            urls.Add(opt.Url.Length == 0 ? baseUrl : opt.Url + baseUrl);
        }
        foreach (var url in urls)
        {
            try
            {
                using var http = new System.Net.Http.HttpClient { Timeout = TimeSpan.FromSeconds(15) };
                http.DefaultRequestHeaders.UserAgent.ParseAdd("BiliOrderSongUpdater");
                using var resp = await http.GetAsync(url, ct);
                if (!resp.IsSuccessStatusCode) continue;
                using var doc = System.Text.Json.JsonDocument.Parse(await resp.Content.ReadAsStringAsync(ct));
                var root = doc.RootElement;
                var info = new ReleaseInfo
                {
                    Tag = root.GetProperty("tag_name").GetString() ?? tag,
                    Name = root.TryGetProperty("name", out var n) ? n.GetString() ?? tag : tag,
                    Notes = root.TryGetProperty("body", out var b) ? b.GetString() ?? "" : "",
                    HtmlUrl = root.TryGetProperty("html_url", out var h) ? h.GetString() ?? "" : ""
                };
                if (root.TryGetProperty("assets", out var arr))
                {
                    foreach (var a in arr.EnumerateArray())
                    {
                        info.Assets.Add(new ReleaseAsset
                        {
                            Name = a.GetProperty("name").GetString() ?? "",
                            Url = a.GetProperty("browser_download_url").GetString() ?? "",
                            Size = a.TryGetProperty("size", out var s) ? s.GetInt64() : 0
                        });
                    }
                }
                return info;
            }
            catch (OperationCanceledException) { throw; }
            catch { }
        }
        throw new Exception("未能获取标签 " + tag + " 对应的 Release 信息。");
    }

    private void Log(string text)
    {
        if (!Dispatcher.CheckAccess())
        {
            Dispatcher.BeginInvoke(() => Log(text));
            return;
        }
        LogBox.AppendText($"[{DateTime.Now:HH:mm:ss}] {text}{Environment.NewLine}");
        LogBox.ScrollToEnd();
    }

    private void ScheduleSelfDelete()
    {
        try
        {
            var exePath = Environment.ProcessPath;
            if (string.IsNullOrEmpty(exePath) || !File.Exists(exePath)) return;
            if (exePath.EndsWith(".dll", StringComparison.OrdinalIgnoreCase)) return;

            int pid = Environment.ProcessId;
            var cleaner = Path.Combine(Path.GetTempPath(), "bos_self_clean_" + Guid.NewGuid().ToString("N")[..8] + ".cmd");
            File.WriteAllLines(cleaner, new[]
            {
                "@echo off",
                ":loop",
                $"tasklist /FI \"PID eq {pid}\" 2>nul | find \"{pid}\" >nul",
                "if not errorlevel 1 (ping 127.0.0.1 -n 2 >nul & goto loop)",
                "ping 127.0.0.1 -n 2 >nul",
                $"del /f /q \"{exePath}\" >nul 2>nul",
                $"if exist \"{exePath}\" goto loop",
                "del /f /q \"%~f0\" >nul 2>nul"
            });

            System.Diagnostics.Process.Start(new System.Diagnostics.ProcessStartInfo
            {
                FileName = cleaner,
                UseShellExecute = false,
                CreateNoWindow = true,
                WindowStyle = System.Diagnostics.ProcessWindowStyle.Hidden
            });
        }
        catch
        {
        }
    }
}
