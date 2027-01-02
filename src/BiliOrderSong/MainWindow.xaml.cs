using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;
using System.Windows.Threading;
using BiliOrderSong.Core.Services;
using BiliOrderSong.Pages;

namespace BiliOrderSong;

public partial class MainWindow : Window
{
    private readonly IOrderSongService _service;
    private readonly ConsolePage _consolePage;
    private readonly SettingsPage _settingsPage;
    private readonly DanmakuPage _danmakuPage;
    private readonly AboutPage _aboutPage;
    private DispatcherTimer? _autoUpdateTimer;
    private bool _serviceStarted;
    private bool _detached;
    private bool _ownsService;

    public MainWindow() : this(new OrderSongService())
    {
        _ownsService = true;
    }

    public MainWindow(IOrderSongService service)
    {
        _service = service ?? throw new ArgumentNullException(nameof(service));
        InitializeComponent();

        _consolePage = new ConsolePage(_service);
        _settingsPage = new SettingsPage(_service);
        _danmakuPage = new DanmakuPage(_service);
        _aboutPage = new AboutPage(_service);

        PageHost.Content = _consolePage;
        _service.NoticeEmitted += OnServiceNotice;
        _service.DanmakuStatusChanged += OnDanmakuStatusChanged;
        Loaded += MainWindow_Loaded;
        Closed += MainWindow_Closed;
    }

    public IOrderSongService Service => _service;
    public ConsolePage ConsolePage => _consolePage;
    public SettingsPage SettingsPage => _settingsPage;
    public DanmakuPage DanmakuPage => _danmakuPage;
    public AboutPage AboutPage => _aboutPage;

    public void ShowStatusMessage(string message, bool isError = false)
    {
        if (Dispatcher.HasShutdownStarted || Dispatcher.HasShutdownFinished)
        {
            return;
        }

        void Update()
        {
            StatusText.Text = string.IsNullOrWhiteSpace(message) ? "就绪" : message;
            StatusText.Foreground = isError
                ? new SolidColorBrush(Color.FromRgb(0xFF, 0x7A, 0x7A))
                : (Brush)FindResource("SecondaryTextBrush");
        }

        if (Dispatcher.CheckAccess())
        {
            Update();
        }
        else
        {
            Dispatcher.BeginInvoke(Update);
        }
    }

    private void MainWindow_Loaded(object sender, RoutedEventArgs e)
    {
        if (_serviceStarted || _detached)
        {
            return;
        }

        _serviceStarted = true;
        try
        {
            _service.Start();
        }
        catch (Exception ex)
        {
            ShowStatusMessage($"启动点歌服务失败：{ex.Message}", isError: true);
        }

        if (!App.IsOffscreenTest && _service.Config.AutoCheckUpdate)
        {
            _autoUpdateTimer = new DispatcherTimer
            {
                Interval = TimeSpan.FromMilliseconds(3500)
            };
            _autoUpdateTimer.Tick += async (_, _) =>
            {
                _autoUpdateTimer?.Stop();
                if (!_detached)
                {
                    await _aboutPage.CheckForUpdatesAsync(manual: false);
                }
            };
            _autoUpdateTimer.Start();
        }
    }

    private void MainWindow_Closed(object? sender, EventArgs e)
    {
        Detach();
    }

    public void Detach()
    {
        if (_detached)
        {
            return;
        }

        _detached = true;
        _autoUpdateTimer?.Stop();
        _autoUpdateTimer = null;
        _service.NoticeEmitted -= OnServiceNotice;
        _service.DanmakuStatusChanged -= OnDanmakuStatusChanged;

        _consolePage.Detach();
        _settingsPage.Detach();
        _danmakuPage.Detach();
        _aboutPage.Detach();

        if (_ownsService)
        {
            try
            {
                _service.Stop();
            }
            catch
            {
            }
        }
    }

    private void NavButton_Click(object sender, RoutedEventArgs e)
    {
        if (sender is not Button clicked)
        {
            return;
        }

        var buttons = new[] { ConsoleNavButton, SettingsNavButton, DanmakuNavButton, AboutNavButton };
        foreach (var button in buttons)
        {
            button.Tag = ReferenceEquals(button, clicked) ? "active" : null;
        }

        if (ReferenceEquals(clicked, SettingsNavButton))
        {
            PageHost.Content = _settingsPage;
            Title = "设置 - bilibili主播助手";
        }
        else if (ReferenceEquals(clicked, DanmakuNavButton))
        {
            PageHost.Content = _danmakuPage;
            Title = "弹幕 - bilibili主播助手";
        }
        else if (ReferenceEquals(clicked, AboutNavButton))
        {
            PageHost.Content = _aboutPage;
            Title = "关于软件 - bilibili主播助手";
        }
        else
        {
            PageHost.Content = _consolePage;
            Title = "点歌台 - bilibili主播助手";
        }
    }

    private void OnServiceNotice(string text, string level)
    {
        if (_detached)
        {
            return;
        }

        var isError = string.Equals(level, "error", StringComparison.OrdinalIgnoreCase)
                      || string.Equals(level, "warn", StringComparison.OrdinalIgnoreCase);
        ShowStatusMessage(text, isError);
    }

    private void OnDanmakuStatusChanged(string state, string detail)
    {
        if (_detached)
        {
            return;
        }

        var label = state switch
        {
            "connected" => "弹幕已连接",
            "connecting" => "弹幕连接中",
            "reconnecting" => "弹幕重连中",
            "error" => "弹幕连接异常",
            "disconnected" => "弹幕未连接",
            _ => $"弹幕状态：{state}"
        };
        ShowStatusMessage(string.IsNullOrWhiteSpace(detail) ? label : $"{label} — {detail}",
            isError: state is "error");
    }
}
