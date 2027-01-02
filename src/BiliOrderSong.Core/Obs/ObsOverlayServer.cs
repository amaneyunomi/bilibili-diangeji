using System.Collections.Concurrent;
using System.Net;
using System.Net.Sockets;
using System.Reflection;
using System.Text;
using System.Text.Json;
using BiliOrderSong.Core.Models;

namespace BiliOrderSong.Core.Obs;

public sealed class ObsOverlayServer : IObsOverlayServer
{
    private readonly string _host;
    private readonly int _port;
    private readonly Func<Dictionary<string, object?>> _stateProvider;
    private TcpListener? _listener;
    private CancellationTokenSource? _cts;
    private readonly ConcurrentQueue<ConcurrentQueue<string>> _sseClients = new();
    private readonly ConcurrentQueue<Dictionary<string, object?>> _recentDanmaku = new();
    private readonly object _lock = new();
    private static byte[]? _overlayHtml;
    private static byte[]? _danmakuHtml;
    private static readonly JsonSerializerOptions JsonOpts = new()
    {
        Encoder = System.Text.Encodings.Web.JavaScriptEncoder.UnsafeRelaxedJsonEscaping
    };
    public int ActualPort { get; private set; }

    public bool IsRunning { get; private set; }

    public ObsOverlayServer(string host, int port, Func<Dictionary<string, object?>> stateProvider)
    {
        _host = host;
        _port = port;
        _stateProvider = stateProvider;
    }

    private static byte[] LoadResource(string name)
    {
        var asm = Assembly.GetExecutingAssembly();
        using var s = asm.GetManifestResourceStream(name) ?? throw new FileNotFoundException(name);
        using var ms = new MemoryStream();
        s.CopyTo(ms);
        return ms.ToArray();
    }

    public void Start()
    {
        lock (_lock)
        {
            if (IsRunning) return;
            _cts = new CancellationTokenSource();
            int bindPort = -1;
            TcpListener? listener = null;
            var startPorts = _port == 0 ? new[] { 0 } : Enumerable.Range(_port, 11).ToArray();
            foreach (var p in startPorts)
            {
                try
                {
                    listener = new TcpListener(IPAddress.Loopback, p);
                    listener.Start(128);
                    bindPort = ((IPEndPoint)listener.LocalEndpoint).Port;
                    break;
                }
                catch
                {
                    listener?.Stop();
                    listener = null;
                }
            }
            if (listener == null || bindPort < 0) throw new Exception("OBS 本地端口绑定失败");
            _listener = listener;
            ActualPort = bindPort;
            IsRunning = true;
            _ = Task.Run(() => AcceptLoopAsync(_cts.Token));
        }
    }

    private async Task AcceptLoopAsync(CancellationToken ct)
    {
        while (!ct.IsCancellationRequested)
        {
            TcpClient client;
            try
            {
                client = await _listener!.AcceptTcpClientAsync(ct);
            }
            catch { break; }
            _ = Task.Run(() => HandleClientAsync(client));
        }
    }

    private async Task HandleClientAsync(TcpClient client)
    {
        using var clientCts = new CancellationTokenSource();
        var ct = clientCts.Token;
        using (client)
        {
            try
            {
                var stream = client.GetStream();
                var headerBuf = new MemoryStream();
                var one = new byte[1];
                while (headerBuf.Length < 16384)
                {
                    int n = await stream.ReadAsync(one.AsMemory(0, 1), ct);
                    if (n == 0) return;
                    headerBuf.WriteByte(one[0]);
                    if (one[0] == (byte)'\n' && headerBuf.Length >= 4)
                    {
                        var b = headerBuf.GetBuffer();
                        long len = headerBuf.Length;
                        if (b[len - 4] == '\r' && b[len - 3] == '\n' && b[len - 2] == '\r' && b[len - 1] == '\n') break;
                    }
                }
                var headerText = Encoding.UTF8.GetString(headerBuf.ToArray());
                var firstLine = headerText.Split("\r\n")[0].Split(' ');
                var rawPath = firstLine.Length >= 2 ? firstLine[1] : "/";
                var pathOnly = rawPath.Split('?')[0];
                var query = rawPath.Contains('?') ? rawPath[(rawPath.IndexOf('?') + 1)..] : "";

                switch (pathOnly)
                {
                    case "/":
                        await SendResponseAsync(stream, 302, "Found", "text/plain", Array.Empty<byte>(), new Dictionary<string, string> { ["Location"] = "/overlay" });
                        break;
                    case "/overlay":
                    case "/overlay.html":
                    case "/index.html":
                        _overlayHtml ??= LoadResource("BiliOrderSong.Core.Obs.static.overlay.html");
                        await SendResponseAsync(stream, 200, "OK", "text/html; charset=utf-8", _overlayHtml);
                        break;
                    case "/danmaku":
                    case "/danmaku.html":
                    case "/chat":
                        _danmakuHtml ??= LoadResource("BiliOrderSong.Core.Obs.static.danmaku.html");
                        await SendResponseAsync(stream, 200, "OK", "text/html; charset=utf-8", _danmakuHtml);
                        break;
                    case "/api/state":
                        await SendJsonAsync(stream, 200, _stateProvider());
                        break;
                    case "/api/danmaku":
                        await SendJsonAsync(stream, 200, new Dictionary<string, object?>
                        {
                            ["ok"] = true,
                            ["items"] = _recentDanmaku.Reverse().ToList()
                        });
                        break;
                    case "/healthz":
                        await SendJsonAsync(stream, 200, new Dictionary<string, object?> { ["ok"] = true });
                        break;
                    case "/favicon.ico":
                        await SendResponseAsync(stream, 204, "No Content", "image/x-icon", Array.Empty<byte>());
                        break;
                    case "/events":
                        await ServeEventsAsync(stream, ct);
                        break;
                    default:
                        await SendJsonAsync(stream, 404, new Dictionary<string, object?> { ["ok"] = false, ["error"] = "not found" });
                        break;
                }
            }
            catch { }
        }
    }

    private async Task ServeEventsAsync(NetworkStream stream, CancellationToken ct)
    {
        var headers = Encoding.UTF8.GetBytes(
            "HTTP/1.1 200 OK\r\nContent-Type: text/event-stream; charset=utf-8\r\nCache-Control: no-cache\r\nConnection: close\r\nAccess-Control-Allow-Origin: *\r\nX-Accel-Buffering: no\r\n\r\n");
        await stream.WriteAsync(headers, ct);

        var queue = new ConcurrentQueue<string>();
        _sseClients.Enqueue(queue);
        try
        {
            // Initial snapshot
            var snapshot = new Dictionary<string, object?> { ["type"] = "state_snapshot", ["state"] = _stateProvider() };
            await WriteEventAsync(stream, snapshot, ct);

            var lastHeartbeat = Environment.TickCount64;
            while (!ct.IsCancellationRequested && IsRunning)
            {
                if (queue.TryDequeue(out var msg))
                {
                    var bytes = Encoding.UTF8.GetBytes(msg);
                    await stream.WriteAsync(bytes, ct);
                    await stream.FlushAsync(ct);
                    lastHeartbeat = Environment.TickCount64;
                }
                else
                {
                    await Task.Delay(200, ct);
                    if (Environment.TickCount64 - lastHeartbeat >= 10000)
                    {
                        var ping = Encoding.UTF8.GetBytes(": ping\n\n");
                        await stream.WriteAsync(ping, ct);
                        await stream.FlushAsync(ct);
                        lastHeartbeat = Environment.TickCount64;
                    }
                }
            }
        }
        catch { }
        finally
        {
            CleanupQueues(queue);
        }
    }

    private void CleanupQueues(ConcurrentQueue<string> target)
    {
        lock (_lock)
        {
            var kept = _sseClients.Where(q => !ReferenceEquals(q, target)).ToList();
            while (_sseClients.TryDequeue(out _)) { }
            foreach (var q in kept) _sseClients.Enqueue(q);
        }
    }

    private static async Task WriteEventAsync(NetworkStream stream, object payload, CancellationToken ct)
    {
        var json = JsonSerializer.Serialize(payload, JsonOpts);
        var data = Encoding.UTF8.GetBytes($"data: {json}\n\n");
        await stream.WriteAsync(data, ct);
        await stream.FlushAsync(ct);
    }

    private static async Task SendJsonAsync(NetworkStream stream, int code, object obj)
    {
        var body = JsonSerializer.SerializeToUtf8Bytes(obj, JsonOpts);
        await SendResponseAsync(stream, code, code == 200 ? "OK" : "Error", "application/json; charset=utf-8", body);
    }

    private static async Task SendResponseAsync(NetworkStream stream, int code, string reason, string contentType, byte[] body, Dictionary<string, string>? extra = null)
    {
        var sb = new StringBuilder();
        sb.Append($"HTTP/1.1 {code} {reason}\r\nContent-Type: {contentType}\r\nContent-Length: {body.Length}\r\nCache-Control: no-store\r\nAccess-Control-Allow-Origin: *\r\nX-Content-Type-Options: nosniff\r\nConnection: close\r\n");
        if (extra != null)
            foreach (var kv in extra) sb.Append($"{kv.Key}: {kv.Value}\r\n");
        sb.Append("\r\n");
        var hb = Encoding.UTF8.GetBytes(sb.ToString());
        await stream.WriteAsync(hb);
        if (body.Length > 0) await stream.WriteAsync(body);
        await stream.FlushAsync();
    }

    public string OverlayUrl()
    {
        var p = IsRunning && ActualPort > 0 ? ActualPort : _port;
        var h = (_host is "0.0.0.0" or "") ? "127.0.0.1" : _host;
        return $"http://{h}:{p}/overlay";
    }

    public string DanmakuOverlayUrl()
    {
        var p = IsRunning && ActualPort > 0 ? ActualPort : _port;
        var h = (_host is "0.0.0.0" or "") ? "127.0.0.1" : _host;
        return $"http://{h}:{p}/danmaku";
    }

    private void PushSse(object payload)
    {
        if (!IsRunning) return;
        var json = JsonSerializer.Serialize(payload, JsonOpts);
        var msg = $"data: {json}\n\n";
        lock (_lock)
        {
            foreach (var q in _sseClients)
            {
                while (q.Count > 128) q.TryDequeue(out _);
                q.Enqueue(msg);
            }
        }
    }

    public void BroadcastState(Dictionary<string, object?> state) => PushSse(state);

    public void BroadcastNotice(string text, string level = "info")
    {
        PushSse(new Dictionary<string, object?> { ["type"] = "notice", ["text"] = text, ["level"] = level, ["timestamp"] = DateTimeOffset.UtcNow.ToUnixTimeSeconds() });
    }

    public void BroadcastDanmaku(DanmakuMessage msg, Dictionary<string, object?>? style = null)
    {
        var d = NormalizeDanmaku(msg);
        _recentDanmaku.Enqueue(d);
        while (_recentDanmaku.Count > 50) _recentDanmaku.TryDequeue(out _);
        var payload = new Dictionary<string, object?> { ["type"] = "danmaku", ["item"] = d, ["danmaku"] = d };
        if (style != null)
        {
            foreach (var kv in style) payload[kv.Key] = kv.Value;
        }
        PushSse(payload);
    }

    private static string NormColor(string? c)
    {
        c = (c ?? "").Trim();
        if (c.StartsWith("#") && (c.Length == 7 || c.Length == 4)) return c.ToLowerInvariant();
        return "";
    }

    public static Dictionary<string, object?> NormalizeDanmaku(DanmakuMessage m)
    {
        var kind = (m.Kind ?? "danmaku").Trim().ToLowerInvariant().Replace("-", "_");
        if (kind == "superchat") kind = "super_chat";
        if (string.IsNullOrWhiteSpace(kind)) kind = "danmaku";
        var guard = m.GuardLevel is 1 or 2 or 3 ? m.GuardLevel : 0;
        var ts = m.Timestamp > 0 ? m.Timestamp : DateTimeOffset.UtcNow.ToUnixTimeMilliseconds() / 1000.0;
        return new Dictionary<string, object?>
        {
            ["uid"] = m.Uid, ["uname"] = m.Uname, ["msg"] = m.Msg, ["is_admin"] = m.IsAdmin,
            ["timestamp"] = ts, ["kind"] = kind, ["price"] = Math.Max(0, m.Price),
            ["gift_num"] = Math.Max(0, m.GiftNum), ["gift_name"] = m.GiftName,
            ["guard_level"] = guard, ["medal_name"] = m.MedalName,
            ["medal_level"] = Math.Max(0, m.MedalLevel), ["medal_color"] = NormColor(m.MedalColor),
            ["user_level"] = Math.Max(0, m.UserLevel), ["is_vip"] = m.IsVip,
            ["is_room_admin"] = m.IsRoomAdmin, ["color"] = NormColor(m.Color)
        };
    }

    public void Stop()
    {
        lock (_lock)
        {
            IsRunning = false;
            try { _cts?.Cancel(); } catch { }
            try { _listener?.Stop(); } catch { }
            _listener = null;
            ActualPort = 0;
        }
    }

    public void Dispose() => Stop();
}
