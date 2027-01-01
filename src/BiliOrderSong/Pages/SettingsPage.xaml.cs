using System.Text.RegularExpressions;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;
using BiliOrderSong.Core.Services;
using BiliOrderSong.Dialogs;
using BiliOrderSong.Helpers;

namespace BiliOrderSong.Pages;

public partial class SettingsPage : UserControl
{
    private readonly IOrderSongService _service;
    private bool _initializing = true;
    private bool _detached;
    private bool _loginRefreshStarted;

    public SettingsPage(IOrderSongService service)
    {
        _service = service ?? throw new ArgumentNullException(nameof(service));
        InitializeComponent();
        LoadFromConfig();

        _service.LoginStatusChanged += OnLoginStatusChanged;
        _service.BiliLoginStatusChanged += OnBiliLoginStatusChanged;
        Loaded += OnLoaded;
    }

    public IOrderSongService Service => _service;

    public void Detach()
    {
        if (_detached)
        {
            return;
        }

        _detached = true;
        _service.LoginStatusChanged -= OnLoginStatusChanged;
        _service.BiliLoginStatusChanged -= OnBiliLoginStatusChanged;
    }

    private async void OnLoaded(object sender, RoutedEventArgs e)
    {
        if (_detached || _loginRefreshStarted)
        {
            return;
        }

        _loginRefreshStarted = true;
        await RefreshBothLoginsAsync();
    }

    private void LoadFromConfig()
    {
        var cfg = _service.Config;
        _initializing = true;
        try
        {
            WebModeRadio.IsChecked = !string.Equals(cfg.DanmakuMode, "open", StringComparison.OrdinalIgnoreCase);
            OpenModeRadio.IsChecked = string.Equals(cfg.DanmakuMode, "open", StringComparison.OrdinalIgnoreCase);
            RoomIdTextBox.Text = cfg.BiliLiveRoomId ?? "";
            AdminUidsTextBox.Text = string.Join(", ", cfg.AdminUids ?? new List<string>());
            AccessKeyIdTextBox.Text = cfg.AccessKeyId ?? "";
            AccessKeySecretBox.Password = cfg.AccessKeySecred ?? "";
            AppIdTextBox.Text = cfg.AppId.ToString();

            CommandOrderTextBox.Text = cfg.CommandOrder ?? "点歌";
            CommandBiliVideoTextBox.Text = cfg.CommandBiliVideo ?? "点播";
            CommandSkipTextBox.Text = cfg.CommandSkip ?? "切歌";
            CommandPauseTextBox.Text = cfg.CommandPause ?? "暂停";
            CommandResumeTextBox.Text = cfg.CommandResume ?? "播放";
            UserMaxOrderTextBox.Text = cfg.UserMaxOrder.ToString();
            GlobalMaxOrderTextBox.Text = cfg.GlobalMaxOrder.ToString();
            OrderMaxDurationTextBox.Text = cfg.OrderMaxDuration.ToString();

            SelectQuality(cfg.PlayQuality);
            NeteaseScrobbleCheckBox.IsChecked = cfg.NeteaseScrobble;

            ObsHostTextBox.Text = cfg.ObsHost ?? "127.0.0.1";
            ObsPortTextBox.Text = cfg.ObsPort.ToString();
            ObsEnabledCheckBox.IsChecked = cfg.ObsEnabled;
            UpdateOpenPanelVisibility();
        }
        finally
        {
            _initializing = false;
        }
    }

    private void SelectQuality(string? quality)
    {
        var wanted = string.IsNullOrWhiteSpace(quality) ? "standard" : quality.Trim();
        for (var i = 0; i < PlayQualityCombo.Items.Count; i++)
        {
            if (PlayQualityCombo.Items[i] is ComboBoxItem item &&
                string.Equals(item.Tag?.ToString(), wanted, StringComparison.OrdinalIgnoreCase))
            {
                PlayQualityCombo.SelectedIndex = i;
                return;
            }
        }

        PlayQualityCombo.SelectedIndex = 0;
    }

    private string SelectedQuality()
    {
        return PlayQualityCombo.SelectedItem is ComboBoxItem item && item.Tag is string tag && tag.Length > 0
            ? tag
            : "standard";
    }

    private void DanmakuModeRadio_Checked(object sender, RoutedEventArgs e)
    {
        if (_initializing)
        {
            return;
        }

        UpdateOpenPanelVisibility();
    }

    private void UpdateOpenPanelVisibility()
    {
        OpenPlatformPanel.Visibility = OpenModeRadio.IsChecked == true
            ? Visibility.Visible
            : Visibility.Collapsed;
    }

    private void SaveSettingsButton_Click(object sender, RoutedEventArgs e)
    {
        if (!TryParseInt(UserMaxOrderTextBox.Text, 1, int.MaxValue, "每人限点", out var userMax) ||
            !TryParseInt(GlobalMaxOrderTextBox.Text, 1, int.MaxValue, "队列上限", out var globalMax) ||
            !TryParseInt(OrderMaxDurationTextBox.Text, 0, int.MaxValue, "时长上限", out var maxDuration) ||
            !TryParseInt(ObsPortTextBox.Text, 1024, 65535, "OBS 端口", out var obsPort) ||
            !TryParseLong(AppIdTextBox.Text, out var appId))
        {
            return;
        }

        try
        {
            var cfg = _service.Config;
            var oldHost = cfg.ObsHost;
            var oldPort = cfg.ObsPort;
            var oldObsEnabled = cfg.ObsEnabled;

            cfg.DanmakuMode = OpenModeRadio.IsChecked == true ? "open" : "web";
            cfg.BiliLiveRoomId = (RoomIdTextBox.Text ?? "").Trim();
            cfg.AdminUids = ParseAdminUids(AdminUidsTextBox.Text);
            cfg.AccessKeyId = (AccessKeyIdTextBox.Text ?? "").Trim();
            cfg.AccessKeySecred = (AccessKeySecretBox.Password ?? "").Trim();
            cfg.AppId = appId;

            cfg.CommandOrder = OrDefault(CommandOrderTextBox.Text, "点歌");
            cfg.CommandBiliVideo = OrDefault(CommandBiliVideoTextBox.Text, "点播");
            cfg.CommandSkip = OrDefault(CommandSkipTextBox.Text, "切歌");
            cfg.CommandPause = OrDefault(CommandPauseTextBox.Text, "暂停");
            cfg.CommandResume = OrDefault(CommandResumeTextBox.Text, "播放");
            cfg.UserMaxOrder = userMax;
            cfg.GlobalMaxOrder = globalMax;
            cfg.OrderMaxDuration = maxDuration;
            cfg.PlayQuality = SelectedQuality();
            cfg.NeteaseScrobble = NeteaseScrobbleCheckBox.IsChecked == true;

            cfg.ObsHost = OrDefault(ObsHostTextBox.Text, "127.0.0.1");
            cfg.ObsPort = obsPort;
            cfg.ObsEnabled = ObsEnabledCheckBox.IsChecked == true;
            _service.Store.Save();

            var obsChanged = !string.Equals(oldHost, cfg.ObsHost, StringComparison.OrdinalIgnoreCase)
                             || oldPort != cfg.ObsPort
                             || oldObsEnabled != cfg.ObsEnabled;
            if (obsChanged)
            {
                _ = Task.Run(() =>
                {
                    try
                    {
                        _service.RestartObs();
                    }
                    catch
                    {
                    }
                });
            }

            SetStatus("设置已保存，可前往「弹幕」页点击「连接弹幕」。");
        }
        catch (Exception ex)
        {
            SetStatus($"保存设置失败：{ex.Message}", isError: true);
        }
    }

    private bool TryParseInt(string? text, int min, int max, string fieldName, out int value)
    {
        if (!int.TryParse((text ?? "").Trim(), out value) || value < min || value > max)
        {
            SetStatus($"{fieldName}格式不正确，请输入有效数字。", isError: true);
            return false;
        }

        return true;
    }

    private bool TryParseLong(string? text, out long value)
    {
        var raw = (text ?? "").Trim();
        if (raw.Length == 0)
        {
            value = 0;
            return true;
        }

        if (!long.TryParse(raw, out value) || value < 0)
        {
            SetStatus("AppId 格式不正确，请输入纯数字。", isError: true);
            return false;
        }

        return true;
    }

    private static List<string> ParseAdminUids(string? raw)
    {
        return Regex.Split(raw ?? "", @"[,，;；\s]+")
            .Select(s => s.Trim())
            .Where(s => s.Length > 0)
            .Distinct()
            .ToList();
    }

    private static string OrDefault(string? value, string fallback)
    {
        var text = (value ?? "").Trim();
        return text.Length == 0 ? fallback : text;
    }

    private void SetStatus(string text, bool isError = false)
    {
        SettingsStatusText.Text = text;
        SettingsStatusText.Visibility = Visibility.Visible;
        SettingsStatusText.Foreground = isError
            ? new SolidColorBrush(Color.FromRgb(0xFF, 0x7A, 0x7A))
            : new SolidColorBrush(Color.FromRgb(0x2B, 0xD5, 0x76));
    }

    private void OnLoginStatusChanged(Dictionary<string, object?> payload)
    {
        UiHelpers.RunOnUi(Dispatcher, () =>
        {
            if (!_detached)
            {
                UpdateNeteaseAccount(payload);
            }
        });
    }

    private void OnBiliLoginStatusChanged(Dictionary<string, object?> payload)
    {
        UiHelpers.RunOnUi(Dispatcher, () =>
        {
            if (!_detached)
            {
                UpdateBiliAccount(payload);
            }
        });
    }

    private async Task RefreshBothLoginsAsync()
    {
        await RefreshNeteaseLoginAsync();
        await RefreshBiliLoginAsync();
    }

    private async Task RefreshNeteaseLoginAsync()
    {
        try
        {
            var account = await Task.Run(() => _service.CheckLoginNow());
            var payload = new Dictionary<string, object?>();
            if (account != null)
            {
                foreach (var pair in account)
                {
                    payload[pair.Key] = pair.Value;
                }

                payload["logged_in"] = true;
            }
            else
            {
                payload["logged_in"] = false;
            }

            if (!_detached)
            {
                UpdateNeteaseAccount(payload);
            }
        }
        catch
        {
        }
    }

    private async Task RefreshBiliLoginAsync()
    {
        try
        {
            var account = await Task.Run(() => _service.CheckBiliLoginNow());
            var payload = new Dictionary<string, object?>();
            if (account != null)
            {
                foreach (var pair in account)
                {
                    payload[pair.Key] = pair.Value;
                }

                payload["logged_in"] = true;
            }
            else
            {
                payload["logged_in"] = false;
            }

            if (!_detached)
            {
                UpdateBiliAccount(payload);
            }
        }
        catch
        {
        }
    }

    private void UpdateNeteaseAccount(IReadOnlyDictionary<string, object?>? payload)
    {
        var uid = UiHelpers.GetString(payload, "user_id", "uid", "userId");
        var nickname = UiHelpers.GetString(payload, "nickname", "nick");
        var logged = UiHelpers.GetBool(payload, "logged_in") || !string.IsNullOrWhiteSpace(uid) || !string.IsNullOrWhiteSpace(nickname);

        if (logged)
        {
            var display = string.IsNullOrWhiteSpace(nickname) ? "网易云用户" : nickname;
            NeteaseAccountText.Text = string.IsNullOrWhiteSpace(uid)
                ? $"网易云账号：已登录 {display}"
                : $"网易云账号：已登录 {display} (UID: {uid})";
            NeteaseLogoutButton.IsEnabled = true;
        }
        else
        {
            NeteaseAccountText.Text = "网易云账号：未登录";
            NeteaseLogoutButton.IsEnabled = false;
        }
    }

    private void UpdateBiliAccount(IReadOnlyDictionary<string, object?>? payload)
    {
        var uid = UiHelpers.GetString(payload, "mid", "user_id", "uid");
        var nickname = UiHelpers.GetString(payload, "nickname", "uname");
        var logged = UiHelpers.GetBool(payload, "logged_in") || !string.IsNullOrWhiteSpace(uid) || !string.IsNullOrWhiteSpace(nickname);

        if (logged)
        {
            var display = string.IsNullOrWhiteSpace(nickname) ? "B站用户" : nickname;
            BiliAccountText.Text = string.IsNullOrWhiteSpace(uid)
                ? $"B 站账号：已登录 {display}"
                : $"B 站账号：已登录 {display} (UID: {uid})";
            BiliLogoutButton.IsEnabled = true;
        }
        else
        {
            BiliAccountText.Text = "B 站账号：未登录";
            BiliLogoutButton.IsEnabled = false;
        }
    }

    private async void NeteaseLoginButton_Click(object sender, RoutedEventArgs e)
    {
        try
        {
            var dialog = new NeteaseQrWindow(_service.Netease)
            {
                Owner = Window.GetWindow(this)
            };
            var success = dialog.ShowDialog() == true;
            if (success)
            {
                await RefreshNeteaseLoginAsync();
                SetStatus("网易云扫码登录成功。");
            }
        }
        catch (Exception ex)
        {
            SetStatus($"网易云扫码登录失败：{ex.Message}", isError: true);
        }
    }

    private async void NeteaseLogoutButton_Click(object sender, RoutedEventArgs e)
    {
        NeteaseLogoutButton.IsEnabled = false;
        try
        {
            await Task.Run(() => _service.Netease.Logout());
            await RefreshNeteaseLoginAsync();
            SetStatus("已退出网易云登录。");
        }
        catch (Exception ex)
        {
            SetStatus($"退出网易云登录失败：{ex.Message}", isError: true);
        }
    }

    private async void BiliLoginButton_Click(object sender, RoutedEventArgs e)
    {
        try
        {
            var dialog = new BiliQrWindow(_service.BiliLogin)
            {
                Owner = Window.GetWindow(this)
            };
            var success = dialog.ShowDialog() == true;
            if (success)
            {
                await RefreshBiliLoginAsync();
                SetStatus("B 站扫码登录成功。");
            }
        }
        catch (Exception ex)
        {
            SetStatus($"B 站扫码登录失败：{ex.Message}", isError: true);
        }
    }

    private async void BiliLogoutButton_Click(object sender, RoutedEventArgs e)
    {
        BiliLogoutButton.IsEnabled = false;
        try
        {
            await Task.Run(() => _service.BiliLogin.Logout());
            await RefreshBiliLoginAsync();
            SetStatus("已退出 B 站登录。");
        }
        catch (Exception ex)
        {
            SetStatus($"退出 B 站登录失败：{ex.Message}", isError: true);
        }
    }

    private async void AutoFillRoomButton_Click(object sender, RoutedEventArgs e)
    {
        AutoFillRoomButton.IsEnabled = false;
        SetStatus("正在获取我的直播间房间号...");
        try
        {
            var room = await Task.Run(() => _service.BiliLogin.GetMyLiveRoomId());
            room = (room ?? "").Trim();
            if (room.Length > 0)
            {
                RoomIdTextBox.Text = room;
                SetStatus($"已填入直播间房间号：{room}，请点击「保存设置」。");
            }
            else
            {
                SetStatus("未获取到直播间房间号，请确认已登录 B 站并开通直播间。", isError: true);
            }
        }
        catch (Exception ex)
        {
            SetStatus($"获取直播间房间号失败：{ex.Message}", isError: true);
        }
        finally
        {
            AutoFillRoomButton.IsEnabled = true;
        }
    }
}
