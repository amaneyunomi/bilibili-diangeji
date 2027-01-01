using System.Collections;
using System.Diagnostics;
using System.Windows;
using System.Windows.Threading;
using BiliOrderSong.Core.Bilibili;
using BiliOrderSong.Core.Services;
using BiliOrderSong.Helpers;

namespace BiliOrderSong.Dialogs;

public partial class BiliQrWindow : Window
{
    private readonly IBiliWebLoginClient _client;
    private readonly DispatcherTimer _pollTimer;
    private readonly Stopwatch _startedAt = new();
    private readonly CancellationTokenSource _windowCts = new();
    private CancellationTokenSource? _pollCts;
    private int _generation;
    private string _authCode = "";
    private bool _loading;
    private bool _pollInFlight;
    private bool _done;
    private bool _closed;
    private bool _started;
    private const int TimeoutSeconds = 180;

    public BiliQrWindow(IBiliWebLoginClient client)
    {
        _client = client ?? throw new ArgumentNullException(nameof(client));
        InitializeComponent();
        _pollTimer = new DispatcherTimer
        {
            Interval = TimeSpan.FromSeconds(2)
        };
        _pollTimer.Tick += PollTimer_Tick;
        Loaded += OnLoaded;
        Closed += OnClosed;
    }

    public BiliQrWindow(IOrderSongService service)
        : this((service ?? throw new ArgumentNullException(nameof(service))).BiliLogin)
    {
    }

    public event EventHandler? LoginSucceeded;
    public bool LoginCompleted { get; private set; }

    private void OnLoaded(object sender, RoutedEventArgs e)
    {
        if (_started || _closed)
        {
            return;
        }

        _started = true;
        _ = RefreshQrAsync();
    }

    private void OnClosed(object? sender, EventArgs e)
    {
        _closed = true;
        _generation++;
        _pollTimer.Stop();
        try
        {
            _pollCts?.Cancel();
            _pollCts?.Dispose();
            _pollCts = null;
        }
        catch
        {
        }

        try
        {
            _windowCts.Cancel();
            _windowCts.Dispose();
        }
        catch
        {
        }
    }

    private async void RefreshButton_Click(object sender, RoutedEventArgs e)
    {
        await RefreshQrAsync();
    }

    private void CancelButton_Click(object sender, RoutedEventArgs e)
    {
        Close();
    }

    private async Task RefreshQrAsync()
    {
        if (_closed || _loading)
        {
            return;
        }

        _generation++;
        var generation = _generation;
        _loading = true;
        _pollInFlight = false;
        _done = false;
        _authCode = "";
        _pollTimer.Stop();
        try
        {
            _pollCts?.Cancel();
            _pollCts?.Dispose();
        }
        catch
        {
        }

        _pollCts = CancellationTokenSource.CreateLinkedTokenSource(_windowCts.Token);
        var token = _pollCts.Token;
        QrImage.Source = null;
        LoadingText.Text = "加载中...";
        LoadingText.Visibility = Visibility.Visible;
        SetStatus("正在获取二维码...", "#DFE3F0");
        DetailText.Text = "请稍候...";
        RefreshButton.IsEnabled = false;

        try
        {
            var payload = await Task.Run(() =>
            {
                token.ThrowIfCancellationRequested();
                var data = _client.GetQr();
                var authCode = data.TryGetValue("auth_code", out var ac) ? (ac ?? "").Trim() : "";
                if (authCode.Length == 0 && data.TryGetValue("qrcode_key", out var qk))
                {
                    authCode = (qk ?? "").Trim();
                }

                var url = data.TryGetValue("url", out var u) ? (u ?? "").Trim() : "";
                if (authCode.Length == 0 || url.Length == 0)
                {
                    throw new InvalidOperationException("二维码接口未返回有效 auth_code 或 url");
                }

                token.ThrowIfCancellationRequested();
                return (AuthCode: authCode, Png: QrImageHelper.GeneratePng(url));
            }, token);

            if (_closed || generation != _generation)
            {
                return;
            }

            QrImage.Source = QrImageHelper.CreateBitmapImage(payload.Png);
            LoadingText.Visibility = Visibility.Collapsed;
            _authCode = payload.AuthCode;
            _startedAt.Restart();
            SetStatus("等待扫码", "#EC4141");
            DetailText.Text = $"二维码剩余有效时间：{RemainingSeconds()} 秒（请使用哔哩哔哩 App 扫码）";
            _pollTimer.Start();
        }
        catch (OperationCanceledException)
        {
        }
        catch (Exception ex)
        {
            if (!_closed && generation == _generation)
            {
                LoadingText.Text = "获取失败";
                SetStatus($"获取二维码失败：{ex.Message}", "#FF6B6B");
                DetailText.Text = "请检查网络后点击「刷新二维码」重试";
            }
        }
        finally
        {
            if (!_closed && generation == _generation)
            {
                _loading = false;
                RefreshButton.IsEnabled = true;
            }
        }
    }

    private async void PollTimer_Tick(object? sender, EventArgs e)
    {
        if (_closed || _done || _pollInFlight || string.IsNullOrEmpty(_authCode))
        {
            return;
        }

        if (_startedAt.Elapsed.TotalSeconds > TimeoutSeconds)
        {
            _pollTimer.Stop();
            _done = true;
            RefreshButton.IsEnabled = true;
            SetStatus("二维码已过期，点击「刷新二维码」重新获取", "#F5A623");
            DetailText.Text = "二维码有效期已结束，请点击「刷新二维码」重新获取";
            return;
        }

        _pollInFlight = true;
        var generation = _generation;
        var authCode = _authCode;
        var token = _pollCts?.Token ?? _windowCts.Token;
        try
        {
            var payload = await Task.Run(() =>
            {
                token.ThrowIfCancellationRequested();
                var result = _client.PollQr(authCode);
                token.ThrowIfCancellationRequested();
                return result;
            }, token);

            if (_closed || generation != _generation || _done)
            {
                return;
            }

            var status = (UiHelpers.GetString(payload, "status") ?? "").Trim().ToLowerInvariant();
            var message = UiHelpers.GetString(payload, "message") ?? "";
            if (status == "waiting")
            {
                SetStatus("等待扫码", "#EC4141");
                DetailText.Text = $"二维码剩余有效时间：{RemainingSeconds()} 秒（请使用哔哩哔哩 App 扫码）";
            }
            else if (status == "scanned")
            {
                SetStatus("已扫码，请在手机上确认", "#F5A623");
                DetailText.Text = message.Length > 0 ? message : "请在哔哩哔哩手机 App 上点击「确认登录」";
            }
            else if (status == "expired")
            {
                _pollTimer.Stop();
                _done = true;
                RefreshButton.IsEnabled = true;
                SetStatus("二维码已过期，点击「刷新二维码」重新获取", "#FF6B6B");
                DetailText.Text = message.Length > 0 ? message : "二维码已过期，请点击「刷新二维码」重新获取";
            }
            else if (status is "success" or "confirmed")
            {
                await HandleLoginSuccessAsync(payload, message);
            }
            else if (status == "error")
            {
                DetailText.Text = message.Length > 0 ? message : "扫码状态查询失败，正在自动重试...";
            }
            else if (message.Length > 0)
            {
                DetailText.Text = message;
            }
        }
        catch (OperationCanceledException)
        {
        }
        catch
        {
            if (!_closed && generation == _generation && !_done)
            {
                DetailText.Text = "扫码状态查询失败，正在自动重试...";
            }
        }
        finally
        {
            if (!_closed && generation == _generation)
            {
                _pollInFlight = false;
            }
        }
    }

    private async Task HandleLoginSuccessAsync(IReadOnlyDictionary<string, object?> payload, string message)
    {
        _done = true;
        LoginCompleted = true;
        _pollTimer.Stop();
        var nickname = UiHelpers.GetString(payload, "nickname")
                       ?? ReadNestedUserValue(payload, "nickname")
                       ?? "哔哩哔哩用户";
        SetStatus($"登录成功，欢迎 {nickname}！", "#2BD576");
        DetailText.Text = message.Length > 0 ? message : "账号登录状态已保存，下次启动将自动登录";
        LoginSucceeded?.Invoke(this, EventArgs.Empty);

        await Task.Delay(900);
        if (_closed)
        {
            return;
        }

        CloseWithSuccess();
    }

    private static string? ReadNestedUserValue(IReadOnlyDictionary<string, object?> payload, string key)
    {
        if (!payload.TryGetValue("user", out var raw) || raw == null)
        {
            return null;
        }

        if (raw is IReadOnlyDictionary<string, object?> objectMap)
        {
            return UiHelpers.GetString(objectMap, key);
        }

        if (raw is IReadOnlyDictionary<string, string> stringMap && stringMap.TryGetValue(key, out var value))
        {
            return string.IsNullOrWhiteSpace(value) ? null : value;
        }

        if (raw is IDictionary dictionary && dictionary.Contains(key))
        {
            var nestedValue = dictionary[key]?.ToString();
            return string.IsNullOrWhiteSpace(nestedValue) ? null : nestedValue;
        }

        return null;
    }

    private int RemainingSeconds()
    {
        return Math.Max(0, (int)Math.Ceiling(TimeoutSeconds - _startedAt.Elapsed.TotalSeconds));
    }

    private void CloseWithSuccess()
    {
        try
        {
            DialogResult = true;
        }
        catch
        {
            Close();
        }
    }

    private void SetStatus(string text, string color)
    {
        StatusText.Text = text;
        StatusText.Foreground = UiHelpers.CreateBrush(color, "#DFE3F0");
    }
}
