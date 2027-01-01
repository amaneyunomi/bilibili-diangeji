using System.Diagnostics;
using System.Windows;
using System.Windows.Media;
using System.Windows.Threading;
using BiliOrderSong.Core.Netease;
using BiliOrderSong.Core.Services;
using BiliOrderSong.Helpers;

namespace BiliOrderSong.Dialogs;

public partial class NeteaseQrWindow : Window
{
    private readonly INeteaseClient _client;
    private readonly DispatcherTimer _pollTimer;
    private readonly Stopwatch _startedAt = new();
    private readonly CancellationTokenSource _windowCts = new();
    private CancellationTokenSource? _pollCts;
    private int _generation;
    private string _qrKey = "";
    private bool _loading;
    private bool _pollInFlight;
    private bool _done;
    private bool _closed;
    private bool _started;
    private const int TimeoutSeconds = 240;

    public NeteaseQrWindow(INeteaseClient client)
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

    public NeteaseQrWindow(IOrderSongService service)
        : this((service ?? throw new ArgumentNullException(nameof(service))).Netease)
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
        _qrKey = "";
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
                var key = _client.GetQrKey();
                var url = _client.GetQrUrl(key);
                if (string.IsNullOrWhiteSpace(key) || string.IsNullOrWhiteSpace(url))
                {
                    throw new InvalidOperationException("二维码接口未返回有效内容");
                }

                token.ThrowIfCancellationRequested();
                return (Key: key, Png: QrImageHelper.GeneratePng(url));
            }, token);

            if (_closed || generation != _generation)
            {
                return;
            }

            QrImage.Source = QrImageHelper.CreateBitmapImage(payload.Png);
            LoadingText.Visibility = Visibility.Collapsed;
            _qrKey = payload.Key;
            _startedAt.Restart();
            SetStatus("等待扫码", "#EC4141");
            DetailText.Text = "请使用网易云音乐 App 扫描二维码";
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
        if (_closed || _done || _pollInFlight || string.IsNullOrEmpty(_qrKey))
        {
            return;
        }

        if (_startedAt.Elapsed.TotalSeconds > TimeoutSeconds)
        {
            _pollTimer.Stop();
            _done = true;
            SetStatus("二维码已超时，请刷新后重试", "#F5A623");
            DetailText.Text = "请点击「刷新二维码」重新获取";
            RefreshButton.IsEnabled = true;
            return;
        }

        _pollInFlight = true;
        var generation = _generation;
        var key = _qrKey;
        var token = _pollCts?.Token ?? _windowCts.Token;
        try
        {
            var result = await Task.Run(() =>
            {
                token.ThrowIfCancellationRequested();
                var status = _client.CheckQrLogin(key);
                token.ThrowIfCancellationRequested();
                return status;
            }, token);

            if (_closed || generation != _generation || _done)
            {
                return;
            }

            var status = (result?.Status ?? "").Trim().ToLowerInvariant();
            if (status == "waiting")
            {
                SetStatus("等待扫码", "#EC4141");
                DetailText.Text = "请使用网易云音乐 App 扫描二维码";
            }
            else if (status == "scanned")
            {
                var nickname = result?.Nickname;
                if (string.IsNullOrWhiteSpace(nickname))
                {
                    nickname = result?.User?.Nickname ?? "";
                }

                SetStatus(string.IsNullOrWhiteSpace(nickname)
                    ? "已扫码，请在手机上确认"
                    : $"已扫码 {nickname}，请在手机上确认", "#F5A623");
                DetailText.Text = "请在手机网易云音乐 App 上点击「确认登录」";
            }
            else if (status == "expired")
            {
                _pollTimer.Stop();
                _done = true;
                RefreshButton.IsEnabled = true;
                SetStatus("二维码已过期，点击「刷新二维码」重新获取", "#FF6B6B");
                DetailText.Text = "二维码有效期为 2 分钟，过期后请重新生成";
            }
            else if (status == "success")
            {
                await HandleLoginSuccessAsync(result);
            }
            else
            {
                DetailText.Text = "正在确认扫码状态...";
            }
        }
        catch (OperationCanceledException)
        {
        }
        catch
        {
            if (!_closed && generation == _generation && !_done)
            {
                DetailText.Text = "网络请求波动，正在自动重试...";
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

    private async Task HandleLoginSuccessAsync(QrStatusResult? result)
    {
        _done = true;
        LoginCompleted = true;
        _pollTimer.Stop();
        var nickname = result?.User?.Nickname;
        if (string.IsNullOrWhiteSpace(nickname))
        {
            nickname = result?.Nickname;
        }

        nickname = string.IsNullOrWhiteSpace(nickname) ? "云音乐用户" : nickname;
        SetStatus($"登录成功，欢迎 {nickname}！", "#2BD576");
        DetailText.Text = "账号登录状态已保存，下次启动将自动登录";
        LoginSucceeded?.Invoke(this, EventArgs.Empty);

        await Task.Delay(900);
        if (_closed)
        {
            return;
        }

        CloseWithSuccess();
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
