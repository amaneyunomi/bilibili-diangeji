using System.Diagnostics;
using System.IO;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;
using System.Windows.Media.Animation;
using System.Windows.Navigation;
using BiliOrderSong.Core.Models;
using BiliOrderSong.Core.Services;
using BiliOrderSong.Core.Update;
using BiliOrderSong.Helpers;

namespace BiliOrderSong.Pages;

public partial class AboutPage : UserControl
{
    private readonly IOrderSongService _service;
    private readonly IUpdaterService _updater;
    private ReleaseInfo? _latestRelease;
    private bool _latestUpdateAvailable;
    private bool _loading = true;
    private bool _checking;
    private bool _downloading;
    private bool _cancelDownload;
    private bool _detached;
    private CancellationTokenSource? _downloadCts;

    public AboutPage(IOrderSongService service)
        : this(service, new UpdaterService())
    {
    }

    public AboutPage(IOrderSongService service, IUpdaterService updater)
    {
        _service = service ?? throw new ArgumentNullException(nameof(service));
        _updater = updater ?? throw new ArgumentNullException(nameof(updater));
        InitializeComponent();

        VersionText.Text = $"当前版本：v{AppVersion.Version}";
        UpdateStatusText.Text = $"当前版本 v{AppVersion.Version}，点击「检查更新」查询最新版本。";
        RepoHyperlink.NavigateUri = new Uri(AppVersion.RepoUrl);
        LoadSettings();
        UpdateButtons();
    }

    public IOrderSongService Service => _service;
    public IUpdaterService Updater => _updater;

    public void Detach()
    {
        if (_detached)
        {
            return;
        }

        _detached = true;
        _cancelDownload = true;
        try
        {
            _downloadCts?.Cancel();
            _downloadCts?.Dispose();
            _downloadCts = null;
        }
        catch
        {
        }
    }

    private void LoadSettings()
    {
        _loading = true;
        try
        {
            AutoCheckUpdateCheckBox.IsChecked = _service.Config.AutoCheckUpdate;

            var options = _updater.MirrorOptions;
            MirrorComboBox.ItemsSource = options;
            var wanted = _updater.NormalizeMirrorChoice(_service.Config.UpdateMirror);
            var selected = options.FirstOrDefault(o => string.Equals(o.Key, wanted, StringComparison.OrdinalIgnoreCase))
                           ?? options.FirstOrDefault();
            MirrorComboBox.SelectedItem = selected;
        }
        finally
        {
            _loading = false;
        }
    }

    private string SelectedMirrorKey()
    {
        return MirrorComboBox.SelectedItem is MirrorOption option && !string.IsNullOrWhiteSpace(option.Key)
            ? option.Key
            : _updater.NormalizeMirrorChoice(_service.Config.UpdateMirror);
    }

    private void AutoCheckUpdateCheckBox_Changed(object sender, RoutedEventArgs e)
    {
        if (_loading || _detached)
        {
            return;
        }

        try
        {
            _service.Config.AutoCheckUpdate = AutoCheckUpdateCheckBox.IsChecked == true;
            _service.Store.Save();
        }
        catch
        {
        }
    }

    private void MirrorComboBox_SelectionChanged(object sender, SelectionChangedEventArgs e)
    {
        if (_loading || _detached)
        {
            return;
        }

        if (MirrorComboBox.SelectedItem is not MirrorOption option)
        {
            return;
        }

        try
        {
            _service.Config.UpdateMirror = option.Key;
            _service.Store.Save();
        }
        catch
        {
        }

        if (_checking || _downloading)
        {
            return;
        }

        _latestRelease = null;
        _latestUpdateAvailable = false;
        DownloadUpdateButton.IsEnabled = false;
        SetStatus($"已切换更新源为：{option.Label}。点击「检查更新」查询最新版本。");
    }

    private async void CheckUpdateButton_Click(object sender, RoutedEventArgs e)
    {
        await CheckForUpdatesAsync(manual: true);
    }

    public async Task CheckForUpdatesAsync(bool manual = true, CancellationToken ct = default)
    {
        if (_detached || _checking || _downloading)
        {
            return;
        }

        _checking = true;
        DownloadProgressPanel.Visibility = Visibility.Collapsed;
        DownloadProgressBar.Visibility = Visibility.Collapsed;
        DownloadProgressBar.BeginAnimation(ProgressBar.ValueProperty, null);
        DownloadProgressBar.Value = 0;
        UpdateButtons();
        var mirror = SelectedMirrorKey();
        SetStatus($"正在检查更新（更新源：{_updater.DescribeMirrorChoice(mirror)}）...");

        try
        {
            var result = await Task.Run(async () =>
            {
                var release = await _updater.FetchLatestReleaseAsync(mirror, ct).ConfigureAwait(false);
                var available = _updater.IsUpdateAvailable(release);
                return (Release: release, Available: available);
            }, ct);

            if (_detached)
            {
                return;
            }

            _latestRelease = result.Release;
            _latestUpdateAvailable = result.Available;
            if (result.Release == null)
            {
                ReleaseNotesTextBox.Text = "";
                ReleaseNotesPlaceholder.Visibility = Visibility.Visible;
                SetStatus("暂未找到可用的 Release 版本。");
                return;
            }

            var releaseInfo = result.Release;
            var cleanNotes = _updater.CleanReleaseNotes(releaseInfo.Notes);
            ReleaseNotesTextBox.Text = $"{releaseInfo.Tag}  {releaseInfo.Name}\n\n{(cleanNotes.Length > 0 ? cleanNotes : "（无更新说明）")}";
            ReleaseNotesPlaceholder.Visibility = Visibility.Collapsed;

            if (result.Available)
            {
                SetStatus($"发现新版本 {releaseInfo.Tag}（当前版本 v{AppVersion.Version}）。", isSuccess: true);
            }
            else
            {
                SetStatus($"当前已是最新版本（v{AppVersion.Version}）。", isSuccess: true);
            }
        }
        catch (OperationCanceledException)
        {
            if (!_detached)
            {
                SetStatus("已取消检查更新。");
            }
        }
        catch (Exception ex)
        {
            if (!_detached)
            {
                SetStatus($"检查更新失败：{ex.Message}", isError: true);
            }
        }
        finally
        {
            _checking = false;
            if (!_detached)
            {
                UpdateButtons();
            }
        }
    }

    private async void DownloadUpdateButton_Click(object sender, RoutedEventArgs e)
    {
        await DownloadUpdateAsync();
    }

    public async Task DownloadUpdateAsync()
    {
        if (_detached || _checking || _downloading || _latestRelease == null)
        {
            return;
        }

        bool portableMode = UpdaterService.IsPortableMode();
        var asset = portableMode
            ? _latestRelease.Assets.FirstOrDefault(a => a.Name.Contains("portable", StringComparison.OrdinalIgnoreCase) &&
                a.Name.EndsWith(".exe", StringComparison.OrdinalIgnoreCase))
              ?? _updater.PickAsset(_latestRelease, preferZip: false)
              ?? _updater.PickAsset(_latestRelease, preferZip: true)
            : _updater.PickAsset(_latestRelease, preferZip: true)
              ?? _updater.PickAsset(_latestRelease, preferZip: false);
        if (asset == null)
        {
            SetStatus("未找到可用的更新包。", isError: true);
            return;
        }

        _downloading = true;
        _cancelDownload = false;
        _downloadCts?.Dispose();
        _downloadCts = new CancellationTokenSource();
        var token = _downloadCts.Token;
        DownloadProgressBar.BeginAnimation(ProgressBar.ValueProperty, null);
        DownloadProgressBar.Value = 0;
        DownloadProgressBar.Visibility = Visibility.Visible;
        DownloadProgressPanel.Visibility = Visibility.Visible;
        DownloadSpeedText.Text = "0.00 MB/s";
        UpdateButtons();

        var mirror = SelectedMirrorKey();
        var destDir = Path.Combine(Path.GetTempPath(), "bilidgj_update_" + Guid.NewGuid().ToString("N")[..8]);
        SetStatus($"正在下载 {asset.Name}（更新源：{_updater.DescribeMirrorChoice(mirror)}）...");
        long lastUiTicks = 0;

        try
        {
            var downloadedPath = await Task.Run(() => _updater.DownloadAssetAsync(
                asset,
                destDir,
                mirror,
                (received, total, speed) =>
                {
                    long nowTicks = Environment.TickCount64;
                    if (nowTicks - lastUiTicks < 120 && received < total)
                        return;
                    lastUiTicks = nowTicks;
                    var pct = total > 0 ? Math.Clamp(received * 100.0 / total, 0.0, 100.0) : 0;
                    var speedText = UiHelpers.FormatSpeed(speed);
                    UiHelpers.RunOnUi(Dispatcher, () =>
                    {
                        if (_detached || _cancelDownload || !_downloading)
                        {
                            return;
                        }

                        var anim = new DoubleAnimation(pct, TimeSpan.FromMilliseconds(220))
                        {
                            EasingFunction = new QuadraticEase { EasingMode = EasingMode.EaseOut }
                        };
                        DownloadProgressBar.BeginAnimation(ProgressBar.ValueProperty, anim);
                        DownloadSpeedText.Text = speedText;
                        SetStatus($"正在下载：{pct:F1}%");
                    });
                },
                token), token);

            if (_detached)
            {
                return;
            }

            if (_cancelDownload)
            {
                SetStatus("已取消更新下载。");
                return;
            }

            _downloading = false;
            UpdateButtons();
            DownloadProgressBar.BeginAnimation(ProgressBar.ValueProperty, null);
            DownloadProgressBar.Value = 100;
            DownloadSpeedText.Text = "100%";
            SetStatus("下载完成，正在应用更新并重启...", isSuccess: true);

            var started = _updater.StartApplyUpdateAndExit(downloadedPath);
            if (!started)
            {
                SetStatus("更新包已下载，但未能启动更新程序。", isError: true);
                return;
            }

            await Task.Delay(350);
            _ = Task.Run(async () =>
            {
                await Task.Delay(8000);
                Environment.Exit(0);
            });
            Application.Current?.Shutdown(0);
        }
        catch (OperationCanceledException)
        {
            if (!_detached)
            {
                SetStatus("已取消更新下载。");
            }
        }
        catch (Exception ex)
        {
            if (!_detached)
            {
                if (_cancelDownload)
                {
                    SetStatus("已取消更新下载。");
                }
                else
                {
                    SetStatus($"下载更新失败：{ex.Message}", isError: true);
                }
            }
        }
        finally
        {
            _downloading = false;
            if (!_detached)
            {
                DownloadProgressBar.Visibility = Visibility.Collapsed;
                DownloadProgressPanel.Visibility = Visibility.Collapsed;
                UpdateButtons();
            }
        }
    }

    private void CancelDownloadButton_Click(object sender, RoutedEventArgs e)
    {
        if (!_downloading)
        {
            return;
        }

        _cancelDownload = true;
        CancelDownloadButton.IsEnabled = false;
        SetStatus("正在取消下载...");
        try
        {
            _downloadCts?.Cancel();
        }
        catch
        {
        }
    }

    private void UpdateButtons()
    {
        CheckUpdateButton.IsEnabled = !_checking && !_downloading;
        DownloadUpdateButton.IsEnabled = !_checking && !_downloading
                                         && _latestRelease != null
                                         && _latestUpdateAvailable;
        CancelDownloadButton.Visibility = _downloading ? Visibility.Visible : Visibility.Collapsed;
        CancelDownloadButton.IsEnabled = _downloading && !_cancelDownload;
    }

    private void SetStatus(string text, bool isError = false, bool isSuccess = false)
    {
        UpdateStatusText.Text = text;
        UpdateStatusText.Foreground = isError
            ? UiHelpers.CreateBrush("#ff7a7a", "#ff7a7a")
            : isSuccess
                ? UiHelpers.CreateBrush("#2bd576", "#2bd576")
                : (Brush)FindResource("SecondaryTextBrush");
    }

    private void RepoHyperlink_RequestNavigate(object sender, RequestNavigateEventArgs e)
    {
        e.Handled = true;
        OpenUrl(e.Uri?.AbsoluteUri ?? AppVersion.RepoUrl);
    }

    private void OpenRepoButton_Click(object sender, RoutedEventArgs e)
    {
        OpenUrl(AppVersion.RepoUrl);
    }

    private void OpenReleasesButton_Click(object sender, RoutedEventArgs e)
    {
        OpenUrl(AppVersion.ReleasesUrl);
    }

    private void OpenUrl(string url)
    {
        try
        {
            Process.Start(new ProcessStartInfo(url) { UseShellExecute = true });
        }
        catch (Exception ex)
        {
            SetStatus($"打开链接失败：{ex.Message}", isError: true);
        }
    }
}
