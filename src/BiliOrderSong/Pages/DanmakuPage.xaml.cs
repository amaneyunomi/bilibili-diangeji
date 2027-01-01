using System.Collections.ObjectModel;
using System.Diagnostics;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;
using System.Windows.Media.Animation;
using System.Windows.Threading;
using BiliOrderSong.Core.Models;
using BiliOrderSong.Core.Services;
using BiliOrderSong.Helpers;
using BiliOrderSong.Models;

namespace BiliOrderSong.Pages;

public partial class DanmakuPage : UserControl
{
    private const int MaxItems = 500;

    private sealed class ReceivedRecord
    {
        public DanmakuMessage Message { get; init; } = new();
        public DateTime ReceivedAt { get; init; }
        public DanmakuDisplayItem? VisibleItem { get; set; }
        public bool Expiring { get; set; }
    }

    private readonly IOrderSongService _service;
    private readonly ObservableCollection<DanmakuDisplayItem> _visibleItems = new();
    private readonly List<ReceivedRecord> _received = new();
    private readonly DispatcherTimer _expiryTimer;
    private bool _initializing = true;
    private bool _syncingFilters;
    private bool _styleLoading = true;
    private bool _durationTextGuard;
    private bool _detached;
    private bool _connectionPending;
    private string? _lastConnectedDetail;

    public DanmakuPage(IOrderSongService service)
    {
        _service = service ?? throw new ArgumentNullException(nameof(service));
        InitializeComponent();
        FeedItemsControl.ItemsSource = _visibleItems;
        _expiryTimer = new DispatcherTimer
        {
            Interval = TimeSpan.FromMilliseconds(500)
        };
        _expiryTimer.Tick += ExpiryTimer_Tick;

        _service.DanmakuStatusChanged += OnDanmakuStatusChanged;
        _service.DanmakuFeedReceived += OnDanmakuFeedReceived;
        _service.NoticeEmitted += OnServiceNotice;
        _service.LogAppended += OnLogAppended;
        Loaded += OnLoaded;

        _initializing = false;
        _syncingFilters = true;
        FilterAllCheckBox.IsChecked = true;
        FilterDanmakuCheckBox.IsChecked = true;
        FilterOrderCheckBox.IsChecked = true;
        FilterCommandCheckBox.IsChecked = true;
        FilterGiftCheckBox.IsChecked = true;
        _syncingFilters = false;

        LoadStyleFromConfig();
        UpdateEmptyState();
    }

    public IOrderSongService Service => _service;

    public void Detach()
    {
        if (_detached)
        {
            return;
        }

        _detached = true;
        _expiryTimer.Stop();
        _service.DanmakuStatusChanged -= OnDanmakuStatusChanged;
        _service.DanmakuFeedReceived -= OnDanmakuFeedReceived;
        _service.NoticeEmitted -= OnServiceNotice;
        _service.LogAppended -= OnLogAppended;
    }

    private async void OnLoaded(object sender, RoutedEventArgs e)
    {
        if (_detached)
        {
            return;
        }

        if (!DanmakuRoomTextBox.IsKeyboardFocused)
        {
            DanmakuRoomTextBox.Text = _service.Config.BiliLiveRoomId ?? "";
        }

        try
        {
            var state = _service.DanmakuState();
            SetConnectionStatus(state.State, state.Detail);
        }
        catch
        {
            SetConnectionStatus("disconnected", "未连接");
        }

        await RefreshOverlayUrlsAsync();
    }

    private void LoadStyleFromConfig()
    {
        _styleLoading = true;
        _durationTextGuard = true;
        try
        {
            var cfg = _service.Config;
            var fontSize = Math.Clamp(cfg.DmFontSize, 10, 36);
            var bgOpacity = Math.Clamp(cfg.DmBgOpacity, 0, 100);
            var duration = Math.Clamp(cfg.DmDuration, 0, 600);
            var nameColor = UiHelpers.NormalizeHexColor(cfg.DmNameColor, "#ffe600");
            var textColor = UiHelpers.NormalizeHexColor(cfg.DmTextColor, "#ffffff");

            FontSizeSlider.Value = fontSize;
            FontSizeValueText.Text = $"{fontSize} px";
            BgOpacitySlider.Value = bgOpacity;
            BgOpacityValueText.Text = $"{bgOpacity}%";
            StrokeCheckBox.IsChecked = cfg.DmStroke;

            DurationSlider.Value = duration;
            DurationTextBox.Text = duration.ToString();
            NameColorTextBox.Text = nameColor;
            TextColorTextBox.Text = textColor;
            NameColorSwatch.Background = UiHelpers.CreateBrush(nameColor, "#ffe600");
            TextColorSwatch.Background = UiHelpers.CreateBrush(textColor, "#ffffff");

            cfg.DmStyle = "minimal";
            cfg.DmFontSize = fontSize;
            cfg.DmNameColor = nameColor;
            cfg.DmTextColor = textColor;
            cfg.DmBgOpacity = bgOpacity;
            cfg.DmDuration = duration;
        }
        finally
        {
            _durationTextGuard = false;
            _styleLoading = false;
        }

        UpdateExpiryTimer();
    }

    private DanmakuStyleSnapshot CurrentStyle()
    {
        var cfg = _service.Config;
        return new DanmakuStyleSnapshot(
            Math.Clamp(cfg.DmFontSize, 10, 36),
            UiHelpers.NormalizeHexColor(cfg.DmNameColor, "#ffe600"),
            UiHelpers.NormalizeHexColor(cfg.DmTextColor, "#ffffff"),
            UiHelpers.NormalizeHexColor(cfg.DmBgColor, "#000000"),
            Math.Clamp(cfg.DmBgOpacity, 0, 100),
            cfg.DmStroke);
    }

    private void SaveStyle()
    {
        try
        {
            _service.Config.DmStyle = "minimal";
            _service.Store.Save();
        }
        catch
        {
        }
    }

    private void ApplyStyleToVisibleItems()
    {
        var style = CurrentStyle();
        foreach (var item in _visibleItems)
        {
            item.ApplyStyle(style);
        }
    }

    private void FontSizeSlider_ValueChanged(object sender, RoutedPropertyChangedEventArgs<double> e)
    {
        if (_styleLoading || _detached)
        {
            return;
        }

        var size = Math.Clamp((int)Math.Round(e.NewValue), 10, 36);
        FontSizeValueText.Text = $"{size} px";
        _service.Config.DmFontSize = size;
        SaveStyle();
        ApplyStyleToVisibleItems();
    }

    private void BgOpacitySlider_ValueChanged(object sender, RoutedPropertyChangedEventArgs<double> e)
    {
        if (_styleLoading || _detached)
        {
            return;
        }

        var opacity = Math.Clamp((int)Math.Round(e.NewValue), 0, 100);
        BgOpacityValueText.Text = $"{opacity}%";
        _service.Config.DmBgOpacity = opacity;
        SaveStyle();
        ApplyStyleToVisibleItems();
    }

    private void StrokeCheckBox_Changed(object sender, RoutedEventArgs e)
    {
        if (_styleLoading || _detached)
        {
            return;
        }

        _service.Config.DmStroke = StrokeCheckBox.IsChecked == true;
        SaveStyle();
        ApplyStyleToVisibleItems();
    }

    private void DurationSlider_ValueChanged(object sender, RoutedPropertyChangedEventArgs<double> e)
    {
        if (_styleLoading || _durationTextGuard || _detached)
        {
            return;
        }

        var duration = Math.Clamp((int)Math.Round(e.NewValue), 0, 600);
        _durationTextGuard = true;
        DurationTextBox.Text = duration.ToString();
        _durationTextGuard = false;
        ApplyDuration(duration);
    }

    private void DurationTextBox_TextChanged(object sender, TextChangedEventArgs e)
    {
        if (_styleLoading || _durationTextGuard || _detached)
        {
            return;
        }

        if (!int.TryParse((DurationTextBox.Text ?? "").Trim(), out var duration) || duration < 0 || duration > 600)
        {
            return;
        }

        _durationTextGuard = true;
        DurationSlider.Value = duration;
        _durationTextGuard = false;
        ApplyDuration(duration);
    }

    private void ApplyDuration(int duration)
    {
        _service.Config.DmDuration = duration;
        SaveStyle();
        UpdateExpiryTimer();
    }

    private void UpdateExpiryTimer()
    {
        var duration = Math.Clamp(_service.Config.DmDuration, 0, 600);
        if (duration <= 0)
        {
            _expiryTimer.Stop();
        }
        else if (!_expiryTimer.IsEnabled)
        {
            _expiryTimer.Start();
        }

        if (duration > 0)
        {
            PruneExpired(DateTime.UtcNow);
        }
    }

    private void NameColorTextBox_TextChanged(object sender, TextChangedEventArgs e)
    {
        if (_styleLoading || _detached)
        {
            return;
        }

        if (!UiHelpers.TryParseColor(NameColorTextBox.Text, out _))
        {
            return;
        }

        var color = UiHelpers.NormalizeHexColor(NameColorTextBox.Text, "#ffe600");
        NameColorSwatch.Background = UiHelpers.CreateBrush(color, "#ffe600");
        _service.Config.DmNameColor = color;
        SaveStyle();
        ApplyStyleToVisibleItems();
    }

    private void TextColorTextBox_TextChanged(object sender, TextChangedEventArgs e)
    {
        if (_styleLoading || _detached)
        {
            return;
        }

        if (!UiHelpers.TryParseColor(TextColorTextBox.Text, out _))
        {
            return;
        }

        var color = UiHelpers.NormalizeHexColor(TextColorTextBox.Text, "#ffffff");
        TextColorSwatch.Background = UiHelpers.CreateBrush(color, "#ffffff");
        _service.Config.DmTextColor = color;
        SaveStyle();
        ApplyStyleToVisibleItems();
    }

    private void FilterCheckBox_Changed(object sender, RoutedEventArgs e)
    {
        if (_initializing || _syncingFilters || _detached)
        {
            return;
        }

        _syncingFilters = true;
        try
        {
            if (ReferenceEquals(sender, FilterAllCheckBox))
            {
                var all = FilterAllCheckBox.IsChecked == true;
                FilterDanmakuCheckBox.IsChecked = all;
                FilterOrderCheckBox.IsChecked = all;
                FilterCommandCheckBox.IsChecked = all;
                FilterGiftCheckBox.IsChecked = all;
            }
            else
            {
                FilterAllCheckBox.IsChecked = FilterDanmakuCheckBox.IsChecked == true
                                              && FilterOrderCheckBox.IsChecked == true
                                              && FilterCommandCheckBox.IsChecked == true
                                              && FilterGiftCheckBox.IsChecked == true;
            }
        }
        finally
        {
            _syncingFilters = false;
        }

        RebuildVisibleFeed();
    }

    private void OnDanmakuFeedReceived(DanmakuMessage msg)
    {
        UiHelpers.RunOnUi(Dispatcher, () =>
        {
            if (!_detached && msg != null)
            {
                AddIncomingMessage(msg, string.Equals(msg.Kind, "system", StringComparison.OrdinalIgnoreCase));
            }
        });
    }

    private void AddIncomingMessage(DanmakuMessage msg, bool isSystem = false)
    {
        if (_received.Any(r => ReferenceEquals(r.Message, msg)))
        {
            return;
        }

        var record = new ReceivedRecord
        {
            Message = msg,
            ReceivedAt = DateTime.UtcNow
        };
        _received.Add(record);

        while (_received.Count > MaxItems)
        {
            var oldest = _received[0];
            _received.RemoveAt(0);
            if (oldest.VisibleItem != null)
            {
                _visibleItems.Remove(oldest.VisibleItem);
            }
        }

        if (MatchesFilter(msg))
        {
            var item = CreateDisplayItem(record, isSystem);
            record.VisibleItem = item;
            _visibleItems.Add(item);
            UpdateEmptyState();
            ScrollFeedToBottom();
        }
    }

    private DanmakuDisplayItem CreateDisplayItem(ReceivedRecord record, bool isSystem)
    {
        var item = new DanmakuDisplayItem(record.Message, record.ReceivedAt, isSystem);
        item.ApplyStyle(CurrentStyle());
        return item;
    }

    private bool MatchesFilter(DanmakuMessage msg)
    {
        var kind = (msg.Kind ?? "danmaku").Trim().ToLowerInvariant();
        if (kind == "system")
        {
            return true;
        }

        if (kind is "gift" or "super_chat" or "superchat" or "sc" or "guard")
        {
            return FilterGiftCheckBox.IsChecked == true;
        }

        var text = (msg.Msg ?? "").Trim();
        var cfg = _service.Config;
        var videoCmd = (cfg.CommandBiliVideo ?? "").Trim();
        var orderCmd = (cfg.CommandOrder ?? "").Trim();
        var skipCmd = (cfg.CommandSkip ?? "").Trim();
        var pauseCmd = (cfg.CommandPause ?? "").Trim();
        var resumeCmd = (cfg.CommandResume ?? "").Trim();

        if (StartsWith(text, videoCmd) || StartsWith(text, orderCmd))
        {
            return FilterOrderCheckBox.IsChecked == true;
        }

        if (StartsWith(text, skipCmd) || StartsWith(text, pauseCmd) || StartsWith(text, resumeCmd))
        {
            return FilterCommandCheckBox.IsChecked == true;
        }

        return FilterDanmakuCheckBox.IsChecked == true;
    }

    private static bool StartsWith(string text, string prefix)
    {
        return prefix.Length > 0 && text.StartsWith(prefix, StringComparison.OrdinalIgnoreCase);
    }

    private void RebuildVisibleFeed()
    {
        if (_detached)
        {
            return;
        }

        _visibleItems.Clear();
        foreach (var record in _received)
        {
            if (record.Expiring || !MatchesFilter(record.Message))
            {
                record.VisibleItem = null;
                continue;
            }

            var item = CreateDisplayItem(record, string.Equals(record.Message.Kind, "system", StringComparison.OrdinalIgnoreCase));
            record.VisibleItem = item;
            _visibleItems.Add(item);
        }

        UpdateEmptyState();
        ScrollFeedToBottom();
    }

    private void ClearFeed()
    {
        _received.Clear();
        _visibleItems.Clear();
        UpdateEmptyState();
    }

    private void UpdateEmptyState()
    {
        FeedEmptyText.Visibility = _visibleItems.Count == 0 ? Visibility.Visible : Visibility.Collapsed;
    }

    private void ScrollFeedToBottom()
    {
        Dispatcher.BeginInvoke(DispatcherPriority.Loaded, () =>
        {
            if (!_detached)
            {
                FeedScrollViewer.ScrollToEnd();
            }
        });
    }

    private void ExpiryTimer_Tick(object? sender, EventArgs e)
    {
        if (_detached)
        {
            return;
        }

        var duration = Math.Clamp(_service.Config.DmDuration, 0, 600);
        if (duration <= 0)
        {
            _expiryTimer.Stop();
            return;
        }

        PruneExpired(DateTime.UtcNow);
    }

    private void PruneExpired(DateTime now)
    {
        var duration = Math.Clamp(_service.Config.DmDuration, 0, 600);
        if (duration <= 0)
        {
            return;
        }

        var expired = _received
            .Where(r => !r.Expiring && (now - r.ReceivedAt).TotalSeconds >= duration)
            .ToList();
        foreach (var record in expired)
        {
            record.Expiring = true;
            _received.Remove(record);
            if (record.VisibleItem != null)
            {
                RemoveItemWithFade(record.VisibleItem);
            }
        }
    }

    private void RemoveItemWithFade(DanmakuDisplayItem item)
    {
        if (!_visibleItems.Contains(item))
        {
            return;
        }

        var container = FeedItemsControl.ItemContainerGenerator.ContainerFromItem(item) as FrameworkElement;
        if (container == null)
        {
            _visibleItems.Remove(item);
            UpdateEmptyState();
            return;
        }

        var animation = new DoubleAnimation
        {
            From = container.Opacity,
            To = 0,
            Duration = TimeSpan.FromMilliseconds(280),
            EasingFunction = new QuadraticEase { EasingMode = EasingMode.EaseOut },
            FillBehavior = FillBehavior.HoldEnd
        };
        animation.Completed += (_, _) =>
        {
            if (!_detached)
            {
                _visibleItems.Remove(item);
                UpdateEmptyState();
            }
        };
        container.BeginAnimation(UIElement.OpacityProperty, animation);
    }

    private void ConnectDanmakuButton_Click(object sender, RoutedEventArgs e)
    {
        if (_detached)
        {
            return;
        }

        var roomInput = (DanmakuRoomTextBox.Text ?? "").Trim();
        try
        {
            var cfg = _service.Config;
            if (!string.Equals(cfg.BiliLiveRoomId, roomInput, StringComparison.Ordinal))
            {
                cfg.BiliLiveRoomId = roomInput;
                _service.Store.Save();
            }
        }
        catch
        {
        }

        _lastConnectedDetail = null;
        _connectionPending = true;
        ClearFeed();
        AddSystemMessage($"正在连接弹幕服务器（{CurrentRoomLabel(roomInput)}）....");
        SetConnectionStatus("connecting", "正在连接弹幕服务器...");
        try
        {
            _service.ConnectDanmaku();
        }
        catch (Exception ex)
        {
            _connectionPending = false;
            AddSystemMessage($"连接失败：{ex.Message}");
            SetConnectionStatus("error", ex.Message);
        }
    }

    private void DisconnectDanmakuButton_Click(object sender, RoutedEventArgs e)
    {
        _connectionPending = false;
        try
        {
            _service.DisconnectDanmaku();
        }
        catch (Exception ex)
        {
            SetConnectionStatus("error", ex.Message);
        }
    }

    private string CurrentRoomLabel(string roomInput)
    {
        var cfg = _service.Config;
        var room = roomInput;
        if (string.Equals(cfg.DanmakuMode, "open", StringComparison.OrdinalIgnoreCase))
        {
            var roomCode = (cfg.RoomCode ?? "").Trim();
            if (roomCode.Length > 0)
            {
                room = roomCode;
            }
        }

        return string.IsNullOrWhiteSpace(room) ? "自动获取" : room;
    }

    private void AddSystemMessage(string text)
    {
        var msg = new DanmakuMessage
        {
            Uid = "0",
            Uname = "",
            Msg = text,
            Kind = "system",
            Timestamp = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds() / 1000.0
        };
        AddIncomingMessage(msg, isSystem: true);
    }

    private void OnDanmakuStatusChanged(string state, string detail)
    {
        UiHelpers.RunOnUi(Dispatcher, () =>
        {
            if (_detached)
            {
                return;
            }

            var normalizedState = (state ?? "").Trim().ToLowerInvariant();
            if (_connectionPending
                && normalizedState == "disconnected"
                && (string.IsNullOrWhiteSpace(detail) || detail == "未连接"))
            {
                return;
            }

            if (normalizedState is "connected" or "error")
            {
                _connectionPending = false;
            }

            SetConnectionStatus(normalizedState, detail);
            if (normalizedState == "connected")
            {
                var key = detail ?? "";
                if (_lastConnectedDetail != key)
                {
                    _lastConnectedDetail = key;
                    AddSystemMessage("连接成功");
                }
            }
            else if (normalizedState == "error"
                     && !string.IsNullOrWhiteSpace(detail))
            {
                AddSystemMessage($"连接失败：{detail}");
            }
        });
    }

    private void OnServiceNotice(string text, string level)
    {
        UiHelpers.RunOnUi(Dispatcher, () =>
        {
            if (_detached || string.IsNullOrWhiteSpace(text))
            {
                return;
            }

            ServiceNoticeText.Text = text;
            ServiceNoticeText.Visibility = Visibility.Visible;
            ServiceNoticeText.Foreground = string.Equals(level, "error", StringComparison.OrdinalIgnoreCase)
                ? UiHelpers.CreateBrush("#ff7a7a", "#ff7a7a")
                : string.Equals(level, "warn", StringComparison.OrdinalIgnoreCase)
                    ? UiHelpers.CreateBrush("#f5a623", "#f5a623")
                    : (Brush)FindResource("SecondaryTextBrush");
        });
    }

    private void OnLogAppended(string line)
    {
        UiHelpers.RunOnUi(Dispatcher, () =>
        {
            if (_detached || string.IsNullOrWhiteSpace(line))
            {
                return;
            }

            if (line.Contains("弹幕", StringComparison.OrdinalIgnoreCase)
                || line.Contains("连接", StringComparison.OrdinalIgnoreCase)
                || line.Contains("OBS", StringComparison.OrdinalIgnoreCase))
            {
                ServiceNoticeText.Text = line.Trim();
                ServiceNoticeText.Visibility = Visibility.Visible;
                ServiceNoticeText.Foreground = (Brush)FindResource("SecondaryTextBrush");
            }
        });
    }

    private void SetConnectionStatus(string state, string detail)
    {
        var (label, color) = (state ?? "").ToLowerInvariant() switch
        {
            "connected" => ("已连接", "#2BD576"),
            "connecting" => ("连接中", "#F5A623"),
            "reconnecting" => ("重连中", "#F5A623"),
            "error" => ("异常", "#FF7A7A"),
            _ => ("未连接", "#9AA1B5")
        };

        ConnectionStatusText.Text = string.IsNullOrWhiteSpace(detail)
            ? $"弹幕状态：{label}"
            : $"弹幕状态：{label} · {detail}";
        ConnectionStatusText.Foreground = UiHelpers.CreateBrush(color, "#9AA1B5");
    }

    private void SendTestDanmakuButton_Click(object sender, RoutedEventArgs e)
    {
        var content = (TestMessageTextBox.Text ?? "").Trim();
        if (content.Length == 0)
        {
            return;
        }

        var nickname = (TestNicknameTextBox.Text ?? "").Trim();
        if (nickname.Length == 0)
        {
            nickname = "测试观众";
        }

        var msg = new DanmakuMessage
        {
            Uid = "test_" + Math.Abs(StringComparer.Ordinal.GetHashCode(nickname)),
            Uname = nickname,
            Msg = content,
            Kind = "danmaku",
            Timestamp = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds() / 1000.0
        };

        try
        {
            _service.HandleDanmakuMessage(msg);
        }
        catch
        {
        }

        if (!_received.Any(r => ReferenceEquals(r.Message, msg)))
        {
            AddIncomingMessage(msg);
        }
    }

    private async Task RefreshOverlayUrlsAsync()
    {
        try
        {
            var urls = await Task.Run(() => (_service.DanmakuOverlayUrl(), _service.ObsOverlayUrl()));
            if (!_detached)
            {
                DanmakuOverlayUrlTextBox.Text = urls.Item1 ?? "";
                ObsOverlayUrlTextBox.Text = urls.Item2 ?? "";
            }
        }
        catch
        {
            if (!_detached)
            {
                var cfg = _service.Config;
                var baseUrl = $"http://{cfg.ObsHost}:{cfg.ObsPort}";
                DanmakuOverlayUrlTextBox.Text = baseUrl + "/danmaku";
                ObsOverlayUrlTextBox.Text = baseUrl + "/overlay";
            }
        }
    }

    private async Task<string> GetOverlayUrlAsync(bool danmaku)
    {
        var box = danmaku ? DanmakuOverlayUrlTextBox : ObsOverlayUrlTextBox;
        var url = (box.Text ?? "").Trim();
        if (url.Length > 0)
        {
            return url;
        }

        await RefreshOverlayUrlsAsync();
        return (box.Text ?? "").Trim();
    }

    private async void CopyDanmakuOverlayButton_Click(object sender, RoutedEventArgs e)
    {
        await CopyOverlayUrlAsync(true);
    }

    private async void CopyObsOverlayButton_Click(object sender, RoutedEventArgs e)
    {
        await CopyOverlayUrlAsync(false);
    }

    private async Task CopyOverlayUrlAsync(bool danmaku)
    {
        var url = await GetOverlayUrlAsync(danmaku);
        if (url.Length == 0)
        {
            ShowPageStatus("叠加层地址尚未就绪，请稍后重试。", isError: true);
            return;
        }

        try
        {
            Clipboard.SetText(url);
            ShowPageStatus(danmaku ? "已复制弹幕叠加层地址。" : "已复制点歌叠加层地址。");
        }
        catch (Exception ex)
        {
            ShowPageStatus($"复制地址失败：{ex.Message}", isError: true);
        }
    }

    private async void PreviewDanmakuOverlayButton_Click(object sender, RoutedEventArgs e)
    {
        await PreviewOverlayUrlAsync(true);
    }

    private async void PreviewObsOverlayButton_Click(object sender, RoutedEventArgs e)
    {
        await PreviewOverlayUrlAsync(false);
    }

    private async Task PreviewOverlayUrlAsync(bool danmaku)
    {
        var url = await GetOverlayUrlAsync(danmaku);
        if (url.Length == 0)
        {
            ShowPageStatus("叠加层地址尚未就绪，请稍后重试。", isError: true);
            return;
        }

        try
        {
            Process.Start(new ProcessStartInfo(url) { UseShellExecute = true });
        }
        catch (Exception ex)
        {
            ShowPageStatus($"打开预览失败：{ex.Message}", isError: true);
        }
    }

    private void ShowPageStatus(string text, bool isError = false)
    {
        if (Window.GetWindow(this) is MainWindow main)
        {
            main.ShowStatusMessage(text, isError);
        }
        else
        {
            ServiceNoticeText.Text = text;
            ServiceNoticeText.Visibility = Visibility.Visible;
            ServiceNoticeText.Foreground = isError
                ? UiHelpers.CreateBrush("#ff7a7a", "#ff7a7a")
                : (Brush)FindResource("SecondaryTextBrush");
        }
    }
}
