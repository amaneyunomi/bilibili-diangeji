using System.Collections.ObjectModel;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using BiliOrderSong.Core.Models;
using BiliOrderSong.Core.Playback;
using BiliOrderSong.Core.Services;
using BiliOrderSong.Helpers;
using BiliOrderSong.Models;

namespace BiliOrderSong.Pages;

public partial class ConsolePage : UserControl
{
    private readonly IOrderSongService _service;
    private readonly ObservableCollection<QueueRow> _queueRows = new();
    private IAudioPlayer? _player;
    private bool _suppressVolume = true;
    private bool _suppressIdle = true;
    private bool _detached;
    private string _selectedOrderId = "";
    private string _currentCoverUrl = "";
    private static readonly string CoverCacheDir = System.IO.Path.Combine(System.IO.Path.GetTempPath(), "BiliOrderSong_CoverCache");

    public ConsolePage(IOrderSongService service)
    {
        _service = service ?? throw new ArgumentNullException(nameof(service));
        InitializeComponent();
        QueueList.ItemsSource = _queueRows;

        _service.QueueChanged += OnQueueChanged;
        _service.NowPlayingChanged += OnNowPlayingChanged;
        _service.VolumeChanged += OnVolumeChanged;
        _service.LyricLineChanged += OnLyricLineChanged;
        _service.PositionChanged += OnPositionChanged;
        try
        {
            _player = _service.Player;
            if (_player != null)
            {
                _player.StateChanged += OnPlayerStateChanged;
            }
        }
        catch
        {
            _player = null;
        }

        Loaded += OnLoaded;
        LoadConfiguration();
        UpdateNowPlaying(_service.CurrentItem);
        UpdateLyric(_service.LyricLine);
        UpdateQueueButtons();
    }

    public IOrderSongService Service => _service;

    public static string? ExtractPlaylistId(string? input) => UiHelpers.ExtractPlaylistId(input);

    public void Detach()
    {
        if (_detached)
        {
            return;
        }

        _detached = true;
        _service.QueueChanged -= OnQueueChanged;
        _service.NowPlayingChanged -= OnNowPlayingChanged;
        _service.VolumeChanged -= OnVolumeChanged;
        _service.LyricLineChanged -= OnLyricLineChanged;
        _service.PositionChanged -= OnPositionChanged;
        if (_player != null)
        {
            try
            {
                _player.StateChanged -= OnPlayerStateChanged;
            }
            catch
            {
            }
        }
    }

    private void OnLoaded(object sender, RoutedEventArgs e)
    {
        if (_detached)
        {
            return;
        }

        UpdateNowPlaying(_service.CurrentItem);
        UpdateLyric(_service.LyricLine);
        UpdateVolume(_service.GetVolume());
        UpdateProgressFromPlayer();
    }

    private void LoadConfiguration()
    {
        var cfg = _service.Config;

        _suppressIdle = true;
        IdlePlaylistIdInput.Text = cfg.IdlePlaylistId ?? "";
        IdleModeCombo.SelectedIndex = cfg.IdlePlayRandom ? 1 : 0;
        _suppressIdle = false;

        var volume = Math.Clamp(cfg.Volume, 0, 100);
        _suppressVolume = true;
        VolumeSlider.Value = volume;
        VolumeValueText.Text = $"{volume}%";
        _suppressVolume = false;
    }

    private void OnQueueChanged(List<OrderItem> items)
    {
        UiHelpers.RunOnUi(Dispatcher, () =>
        {
            if (_detached)
            {
                return;
            }

            var selectedId = _selectedOrderId;
            _queueRows.Clear();
            if (items != null)
            {
                for (var i = 0; i < items.Count; i++)
                {
                    _queueRows.Add(QueueRow.From(items[i], i));
                }
            }

            QueueCountText.Text = $"共 {_queueRows.Count} 首";
            QueueEmptyText.Visibility = _queueRows.Count == 0 ? Visibility.Visible : Visibility.Collapsed;

            if (!string.IsNullOrEmpty(selectedId))
            {
                var match = _queueRows.FirstOrDefault(r => r.OrderId == selectedId);
                if (match != null)
                {
                    QueueList.SelectedItem = match;
                }
            }

            if (QueueList.SelectedItem == null)
            {
                _selectedOrderId = "";
            }

            UpdateQueueButtons();
        });
    }

    private void OnNowPlayingChanged(OrderItem? item)
    {
        UiHelpers.RunOnUi(Dispatcher, () =>
        {
            if (!_detached)
            {
                UpdateNowPlaying(item);
            }
        });
    }

    private void UpdateNowPlaying(OrderItem? item)
    {
        if (item == null)
        {
            NowNameText.Text = "暂无播放";
            NowArtistText.Text = "等待弹幕点歌或设置空闲歌单";
            NowOrdererText.Text = "等待点歌";
            UpdateCoverImage("");
            PlaybackProgress.Value = 0;
            PositionText.Text = "00:00";
            DurationText.Text = "00:00";
            PauseResumeButton.Content = "暂停";
            return;
        }

        NowNameText.Text = string.IsNullOrWhiteSpace(item.Song.Name) ? "未知歌曲" : item.Song.Name;
        var artist = string.IsNullOrWhiteSpace(item.Song.Artist) ? "未知歌手" : item.Song.Artist;
        NowArtistText.Text = string.IsNullOrWhiteSpace(item.Song.Album)
            ? artist
            : $"{artist}  ·  {item.Song.Album}";
        NowOrdererText.Text = item.IsIdle ? "空闲歌单" : $"点歌人：{(string.IsNullOrWhiteSpace(item.Uname) ? "未知观众" : item.Uname)}";
        DurationText.Text = UiHelpers.FormatTime(item.Song.Duration);
        UpdateCoverImage(OrderQueue.NormalizeCoverUrl(item.Song.CoverUrl));
        UpdatePauseButtonText();
    }

    private void UpdateCoverImage(string url)
    {
        url = (url ?? "").Trim();
        if (url == _currentCoverUrl && CoverImage.Visibility == Visibility.Visible) return;
        _currentCoverUrl = url;
        CoverImage.Source = null;
        CoverImage.Visibility = Visibility.Collapsed;
        CoverFallbackText.Visibility = Visibility.Visible;
        if (string.IsNullOrEmpty(url)) return;

        var tokenUrl = url;
        Task.Run(async () =>
        {
            try
            {
                System.IO.Directory.CreateDirectory(CoverCacheDir);
                string hash = Convert.ToHexString(System.Security.Cryptography.MD5.HashData(System.Text.Encoding.UTF8.GetBytes(tokenUrl)))[..16];
                string ext = tokenUrl.ToLowerInvariant().EndsWith(".png") ? ".png" : ".jpg";
                string local = System.IO.Path.Combine(CoverCacheDir, hash + ext);
                if (!System.IO.File.Exists(local))
                {
                    using var http = new System.Net.Http.HttpClient { Timeout = TimeSpan.FromSeconds(15) };
                    http.DefaultRequestHeaders.UserAgent.ParseAdd("Mozilla/5.0 (Windows NT 10.0; Win64; x64)");
                    http.DefaultRequestHeaders.TryAddWithoutValidation("Referer", tokenUrl.Contains("hdslb.com") || tokenUrl.Contains("bilibili") ? "https://www.bilibili.com/" : "https://music.163.com/");
                    var bytes = await http.GetByteArrayAsync(tokenUrl);
                    var tmp = local + "." + Guid.NewGuid().ToString("N")[..6] + ".tmp";
                    await System.IO.File.WriteAllBytesAsync(tmp, bytes);
                    System.IO.File.Move(tmp, local, true);
                }

                System.Windows.Media.Imaging.BitmapImage? bmp = null;
                if (Dispatcher.CheckAccess()) bmp = CreateBitmap(local);
                else bmp = Dispatcher.Invoke(() => CreateBitmap(local));
                if (bmp != null)
                {
                    Dispatcher.Invoke(() =>
                    {
                        if (_detached || _currentCoverUrl != tokenUrl) return;
                        CoverImage.Source = bmp;
                        CoverImage.Visibility = Visibility.Visible;
                        CoverFallbackText.Visibility = Visibility.Collapsed;
                    });
                }
            }
            catch { }
        });
    }

    private static System.Windows.Media.Imaging.BitmapImage? CreateBitmap(string local)
    {
        try
        {
            var bmp = new System.Windows.Media.Imaging.BitmapImage();
            bmp.BeginInit();
            bmp.CacheOption = System.Windows.Media.Imaging.BitmapCacheOption.OnLoad;
            bmp.DecodePixelWidth = 160;
            bmp.UriSource = new Uri(local);
            bmp.EndInit();
            bmp.Freeze();
            return bmp;
        }
        catch { return null; }
    }

    private void OnLyricLineChanged(string line)
    {
        UiHelpers.RunOnUi(Dispatcher, () =>
        {
            if (!_detached)
            {
                UpdateLyric(line);
            }
        });
    }

    private void UpdateLyric(string? line)
    {
        LyricText.Text = string.IsNullOrWhiteSpace(line) ? "暂无歌词" : line.Trim();
    }

    private void OnPositionChanged(double position, double duration)
    {
        UiHelpers.RunOnUi(Dispatcher, () =>
        {
            if (_detached)
            {
                return;
            }

            PositionText.Text = UiHelpers.FormatTime(position);
            if (duration > 0)
            {
                DurationText.Text = UiHelpers.FormatTime(duration);
                PlaybackProgress.Value = Math.Clamp(position / duration * 1000.0, 0, 1000);
            }
            else
            {
                var currentDuration = _service.CurrentItem?.Song.Duration ?? 0;
                if (currentDuration > 0)
                {
                    DurationText.Text = UiHelpers.FormatTime(currentDuration);
                    PlaybackProgress.Value = Math.Clamp(position / currentDuration * 1000.0, 0, 1000);
                }
                else
                {
                    PlaybackProgress.Value = 0;
                }
            }
        });
    }

    private void UpdateProgressFromPlayer()
    {
        try
        {
            if (_player != null)
            {
                OnPositionChanged(_player.PositionSec(), _player.DurationSec());
            }
        }
        catch
        {
        }
    }

    private void OnVolumeChanged(int value)
    {
        UiHelpers.RunOnUi(Dispatcher, () =>
        {
            if (!_detached)
            {
                UpdateVolume(value);
            }
        });
    }

    private void UpdateVolume(int value)
    {
        value = Math.Clamp(value, 0, 100);
        if (Math.Abs(VolumeSlider.Value - value) > 0.01)
        {
            _suppressVolume = true;
            VolumeSlider.Value = value;
            _suppressVolume = false;
        }

        VolumeValueText.Text = $"{value}%";
    }

    private void VolumeSlider_ValueChanged(object sender, RoutedPropertyChangedEventArgs<double> e)
    {
        if (_suppressVolume || _detached)
        {
            return;
        }

        var requested = (int)Math.Round(e.NewValue);
        try
        {
            var applied = _service.SetVolume(requested);
            VolumeValueText.Text = $"{applied}%";
            if (applied != requested)
            {
                _suppressVolume = true;
                VolumeSlider.Value = applied;
                _suppressVolume = false;
            }
        }
        catch
        {
            VolumeValueText.Text = $"{requested}%";
        }
    }

    private void OnPlayerStateChanged(bool playing, bool paused)
    {
        UiHelpers.RunOnUi(Dispatcher, () =>
        {
            if (!_detached)
            {
                PauseResumeButton.Content = paused ? "继续" : "暂停";
            }
        });
    }

    private void UpdatePauseButtonText()
    {
        var paused = false;
        try
        {
            paused = _player?.IsPaused() ?? false;
        }
        catch
        {
        }

        PauseResumeButton.Content = paused ? "继续" : "暂停";
    }

    private void PauseResumeButton_Click(object sender, RoutedEventArgs e)
    {
        try
        {
            _service.PauseOrResume();
            UpdatePauseButtonText();
        }
        catch
        {
        }
    }

    private void SkipButton_Click(object sender, RoutedEventArgs e)
    {
        try
        {
            _service.SkipCurrent();
        }
        catch
        {
        }
    }

    private void ManualInput_KeyDown(object sender, KeyEventArgs e)
    {
        if (e.Key == Key.Enter)
        {
            e.Handled = true;
            SubmitManualOrder();
        }
    }

    private void ManualOrderButton_Click(object sender, RoutedEventArgs e)
    {
        SubmitManualOrder();
    }

    private void SubmitManualOrder()
    {
        var text = (ManualInput.Text ?? "").Trim();
        if (text.Length == 0)
        {
            return;
        }

        try
        {
            _service.ManualOrder(text);
            ManualInput.Clear();
        }
        catch
        {
        }
    }

    private void IdleModeCombo_SelectionChanged(object sender, SelectionChangedEventArgs e)
    {
        if (_suppressIdle || _detached)
        {
            return;
        }

        var random = IdleModeCombo.SelectedIndex == 1;
        try
        {
            if (_service.Config.IdlePlayRandom != random)
            {
                _service.Config.IdlePlayRandom = random;
                _service.Store.Save();
            }
        }
        catch
        {
        }
    }

    private void RefreshIdlePlaylistButton_Click(object sender, RoutedEventArgs e)
    {
        var raw = (IdlePlaylistIdInput.Text ?? "").Trim();
        var playlistId = ExtractPlaylistId(raw);
        if (playlistId == null)
        {
            IdleStatusText.Text = "未识别到歌单 ID，请粘贴包含 id=数字 的网易云歌单链接或纯数字 ID。";
            IdleStatusText.Visibility = Visibility.Visible;
            return;
        }

        try
        {
            var cfg = _service.Config;
            cfg.IdlePlaylistId = playlistId;
            cfg.IdlePlayRandom = IdleModeCombo.SelectedIndex == 1;
            _service.Store.Save();
            IdlePlaylistIdInput.Text = playlistId;
            IdleStatusText.Text = playlistId.Length > 0
                ? $"已保存空闲歌单 ID：{playlistId}，正在刷新。"
                : "已清空空闲歌单设置。";
            IdleStatusText.Visibility = Visibility.Visible;
            _service.RefreshIdlePlaylist();
        }
        catch (Exception ex)
        {
            IdleStatusText.Text = $"刷新空闲歌单失败：{ex.Message}";
            IdleStatusText.Visibility = Visibility.Visible;
        }
    }

    private void QueueList_SelectionChanged(object sender, SelectionChangedEventArgs e)
    {
        _selectedOrderId = (QueueList.SelectedItem as QueueRow)?.OrderId ?? "";
        UpdateQueueButtons();
    }

    private void UpdateQueueButtons()
    {
        var selected = QueueList.SelectedItem as QueueRow;
        RemoveSelectedButton.IsEnabled = selected != null;
        BlacklistUserButton.IsEnabled = selected != null && !selected.IsIdle;
    }

    private void RemoveSelectedButton_Click(object sender, RoutedEventArgs e)
    {
        if (QueueList.SelectedItem is not QueueRow row)
        {
            return;
        }

        try
        {
            _service.RemoveQueueItem(row.OrderId);
        }
        catch
        {
        }
    }

    private void BlacklistUserButton_Click(object sender, RoutedEventArgs e)
    {
        if (QueueList.SelectedItem is not QueueRow row || row.IsIdle)
        {
            return;
        }

        try
        {
            _service.AddUserBlacklist(row.Uid, row.Uname);
            QueueStatusText.Text = $"已将 {row.Uname} 加入用户黑名单。";
            QueueStatusText.Visibility = Visibility.Visible;
        }
        catch (Exception ex)
        {
            QueueStatusText.Text = $"加入黑名单失败：{ex.Message}";
            QueueStatusText.Visibility = Visibility.Visible;
        }
    }

    private void ClearQueueButton_Click(object sender, RoutedEventArgs e)
    {
        try
        {
            _service.ClearQueue();
        }
        catch
        {
        }
    }
}
