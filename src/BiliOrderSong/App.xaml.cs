using System.IO;
using System.IO.Pipes;
using System.Text;
using System.Windows;
using System.Windows.Threading;
using BiliOrderSong.Core.Config;
using BiliOrderSong.Core.Models;
using BiliOrderSong.Core.Services;
using BiliOrderSong.Core.Update;

namespace BiliOrderSong;

public partial class App : Application
{
    private const string SingleInstanceMutexName = "BiliOrderSong_SingleInstance_9F2A7C41";
    private const string ActivatePipeName = "BiliOrderSong_ActivatePipe_9F2A7C41";

    private Mutex? _instanceMutex;
    private CancellationTokenSource? _pipeCts;
    private IOrderSongService? _service;
    private MainWindow? _mainWindow;
    private DispatcherTimer? _offscreenTimer;
    private string _pipeName = ActivatePipeName;
    private bool _ownsMutex;

    public static bool IsOffscreenTest { get; private set; }

    protected override void OnStartup(StartupEventArgs e)
    {
        var args = e.Args ?? Array.Empty<string>();
        if (args.Any(a => string.Equals(a, "--apply-update", StringComparison.OrdinalIgnoreCase)))
        {
            var exitCode = 1;
            try
            {
                exitCode = UpdaterService.RunApplyUpdateFromCli(args);
            }
            catch (Exception ex)
            {
                WriteErrorLog(ex, "应用更新失败");
                exitCode = 2;
            }

            Environment.Exit(exitCode);
            return;
        }

        base.OnStartup(e);

        IsOffscreenTest = args.Any(a => string.Equals(a, "--offscreen-test", StringComparison.OrdinalIgnoreCase));
        DispatcherUnhandledException += OnDispatcherUnhandledException;

        if (IsOffscreenTest)
        {
            var isolatedDir = Path.Combine(Path.GetTempPath(), "BiliOrderSong_OffscreenTest_" + Guid.NewGuid().ToString("N")[..8]);
            Directory.CreateDirectory(isolatedDir);
            Environment.SetEnvironmentVariable("BILI_ORDER_DATA_DIR", isolatedDir);
        }

        if (!AcquireSingleInstance())
        {
            Shutdown(0);
            return;
        }

        StartActivationPipeServer();

        try
        {
            _service = new OrderSongService();
            _mainWindow = new MainWindow(_service);
            MainWindow = _mainWindow;
            _mainWindow.Show();

            if (IsOffscreenTest)
            {
                _offscreenTimer = new DispatcherTimer
                {
                    Interval = TimeSpan.FromSeconds(2)
                };
                _offscreenTimer.Tick += (_, _) =>
                {
                    _offscreenTimer?.Stop();
                    Shutdown(0);
                };
                _offscreenTimer.Start();
            }
        }
        catch (Exception ex)
        {
            WriteErrorLog(ex, "启动主窗口失败");
            if (!IsOffscreenTest)
            {
                MessageBox.Show(
                    $"启动 {AppVersion.DisplayName} 失败：\n{ex.Message}",
                    "启动失败",
                    MessageBoxButton.OK,
                    MessageBoxImage.Error);
            }

            Shutdown(1);
        }
    }

    protected override void OnExit(ExitEventArgs e)
    {
        _offscreenTimer?.Stop();
        _pipeCts?.Cancel();
        _pipeCts?.Dispose();
        _pipeCts = null;

        try
        {
            _service?.Stop();
        }
        catch
        {
            // Resources are already being torn down during shutdown.
        }

        if (_instanceMutex != null)
        {
            try
            {
                if (_ownsMutex)
                {
                    _instanceMutex.ReleaseMutex();
                }
            }
            catch
            {
            }

            _instanceMutex.Dispose();
            _instanceMutex = null;
        }

        base.OnExit(e);
    }

    private bool AcquireSingleInstance()
    {
        var suffix = IsOffscreenTest ? "_offscreen_test" : "";
        var mutexName = SingleInstanceMutexName + suffix;
        _pipeName = ActivatePipeName + suffix;

        try
        {
            _instanceMutex = new Mutex(true, mutexName, out var createdNew);
            if (createdNew)
            {
                _ownsMutex = true;
                return true;
            }

            NotifyExistingInstance();
            _instanceMutex.Dispose();
            _instanceMutex = null;
            return false;
        }
        catch (AbandonedMutexException)
        {
            _ownsMutex = true;
            return true;
        }
        catch
        {
            _instanceMutex?.Dispose();
            _instanceMutex = null;
            return true;
        }
    }

    private void NotifyExistingInstance()
    {
        try
        {
            using var client = new NamedPipeClientStream(".", _pipeName, PipeDirection.Out);
            client.Connect(1500);
            using var writer = new StreamWriter(client, new UTF8Encoding(false)) { AutoFlush = true };
            writer.WriteLine("activate");
        }
        catch
        {
            // The first instance may still be starting its pipe listener.
        }
    }

    private void StartActivationPipeServer()
    {
        _pipeCts?.Cancel();
        _pipeCts?.Dispose();
        _pipeCts = new CancellationTokenSource();
        var token = _pipeCts.Token;
        _ = Task.Run(() => ActivationPipeLoopAsync(token), token);
    }

    private async Task ActivationPipeLoopAsync(CancellationToken token)
    {
        while (!token.IsCancellationRequested)
        {
            try
            {
                await using var server = new NamedPipeServerStream(
                    _pipeName,
                    PipeDirection.In,
                    1,
                    PipeTransmissionMode.Byte,
                    PipeOptions.Asynchronous);
                await server.WaitForConnectionAsync(token).ConfigureAwait(false);
                using var reader = new StreamReader(server, Encoding.UTF8, false, 1024, leaveOpen: true);
                var command = await reader.ReadLineAsync(token).ConfigureAwait(false);
                if (string.Equals(command?.Trim(), "activate", StringComparison.OrdinalIgnoreCase))
                {
                    _ = Dispatcher.BeginInvoke(ActivateMainWindow);
                }
            }
            catch (OperationCanceledException)
            {
                break;
            }
            catch (ObjectDisposedException)
            {
                break;
            }
            catch
            {
                try
                {
                    await Task.Delay(200, token).ConfigureAwait(false);
                }
                catch
                {
                    break;
                }
            }
        }
    }

    private void ActivateMainWindow()
    {
        if (_mainWindow == null)
        {
            return;
        }

        if (_mainWindow.WindowState == WindowState.Minimized)
        {
            _mainWindow.WindowState = WindowState.Normal;
        }

        _mainWindow.Show();
        _mainWindow.Activate();
        _mainWindow.Topmost = true;
        _mainWindow.Topmost = false;
        _mainWindow.Focus();
    }

    private void OnDispatcherUnhandledException(object sender, DispatcherUnhandledExceptionEventArgs e)
    {
        WriteErrorLog(e.Exception, "界面线程未处理异常");
        e.Handled = true;
        _mainWindow?.ShowStatusMessage($"界面操作出现异常：{e.Exception.Message}", isError: true);
    }

    private void WriteErrorLog(Exception exception, string context)
    {
        try
        {
            var dir = _service?.Store.DataDir ?? ConfigStore.DefaultDataDir();
            Directory.CreateDirectory(dir);
            var path = Path.Combine(dir, "ui-errors.log");
            var line = $"[{DateTime.Now:yyyy-MM-dd HH:mm:ss}] {context}{Environment.NewLine}{exception}{Environment.NewLine}{Environment.NewLine}";
            File.AppendAllText(path, line, Encoding.UTF8);
        }
        catch
        {
        }
    }
}
