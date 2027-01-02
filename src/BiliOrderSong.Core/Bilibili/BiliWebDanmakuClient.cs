using System.Globalization;
using System.Net.WebSockets;
using System.Text;
using System.Text.Json;
using BiliOrderSong.Core.Models;

namespace BiliOrderSong.Core.Bilibili;

public class BiliWebDanmakuClient : IBiliDanmakuSource
{
    private const string RoomInitUrl = "https://api.live.bilibili.com/room/v1/Room/room_init";
    private const string NavUrl = "https://api.bilibili.com/x/web-interface/nav";
    private const string DanmuInfoUrl = "https://api.live.bilibili.com/xlive/web-room/v1/index/getDanmuInfo";
    private static readonly TimeSpan ApiTimeout = TimeSpan.FromSeconds(10);
    private static readonly TimeSpan WsConnectTimeout = TimeSpan.FromSeconds(15);
    private static readonly TimeSpan AuthTimeout = TimeSpan.FromSeconds(12);
    private static readonly TimeSpan HeartbeatInterval = TimeSpan.FromSeconds(30);
    private static readonly TimeSpan WbiCacheDuration = TimeSpan.FromMinutes(10);
    private static readonly TimeSpan ReconnectBaseDelay = TimeSpan.FromSeconds(2);
    private static readonly TimeSpan ReconnectMaxDelay = TimeSpan.FromSeconds(30);

    private readonly object _lock = new();
    private readonly object _lifecycleLock = new();
    private readonly HttpClient _http;
    private readonly Func<Dictionary<string, string>>? _cookieProvider;
    private readonly Func<string>? _buvidProvider;
    private readonly Func<string>? _uidProvider;
    private string _roomId;
    private List<string> _adminUids;

    private Thread? _thread;
    private CancellationTokenSource? _stopCts;
    private ClientWebSocket? _ws;
    private (string State, string Detail) _lastStatus = ("disconnected", "");
    private int _attemptCounter;
    private (string ImgKey, string SubKey)? _wbiKeys;
    private DateTimeOffset _wbiFetchedAt = DateTimeOffset.MinValue;
    private bool _disposed;

    public BiliWebDanmakuClient(
        string roomId,
        Func<Dictionary<string, string>>? cookieProvider = null,
        Func<string>? buvidProvider = null,
        List<string>? adminUids = null,
        HttpMessageHandler? handler = null)
        : this(roomId, cookieProvider, buvidProvider, adminUids, null, handler)
    {
    }

    public BiliWebDanmakuClient(
        string roomId,
        Func<Dictionary<string, string>>? cookieProvider,
        Func<string>? buvidProvider,
        List<string>? adminUids,
        Func<string>? uidProvider,
        HttpMessageHandler? handler = null)
    {
        _roomId = (roomId ?? "").Trim();
        _cookieProvider = cookieProvider;
        _buvidProvider = buvidProvider;
        _uidProvider = uidProvider;
        _adminUids = NormalizeAdminUids(adminUids);
        _http = new HttpClient(handler ?? new HttpClientHandler { UseCookies = false }, disposeHandler: false)
        {
            Timeout = ApiTimeout
        };
    }

    public event Action<DanmakuMessage>? MessageReceived;
    public event Action<string, string>? StatusChanged;
    public event Action<string>? LogEmitted;

    public bool IsRunning
    {
        get
        {
            lock (_lifecycleLock)
            {
                return _thread is { IsAlive: true };
            }
        }
    }

    public (string State, string Detail) LastStatus
    {
        get
        {
            lock (_lock)
            {
                return _lastStatus;
            }
        }
    }

    public void UpdateCredentials(string roomId, List<string>? adminUids = null)
    {
        bool changed;
        lock (_lock)
        {
            var normalized = (roomId ?? "").Trim();
            changed = !string.Equals(normalized, _roomId, StringComparison.Ordinal);
            _roomId = normalized;
            if (adminUids is not null)
            {
                _adminUids = NormalizeAdminUids(adminUids);
            }
        }
        if (changed)
        {
            EmitLog($"B 站直播间房间号已更新为 {_roomId}，重连后生效");
        }
    }

    public void Start()
    {
        lock (_lifecycleLock)
        {
            if (_disposed)
            {
                EmitStatus("error", "B 站弹幕客户端已释放");
                return;
            }
            if (_thread is { IsAlive: true })
            {
                EmitLog("B 站弹幕客户端已在运行，忽略重复启动");
                return;
            }
            string room;
            lock (_lock)
            {
                room = _roomId;
            }
            if (room.Length == 0)
            {
                EmitStatus("error", "请填写直播间房间号，或先扫码登录 B 站账号");
                return;
            }

            var cts = new CancellationTokenSource();
            _stopCts = cts;
            _thread = new Thread(() => Run(cts))
            {
                Name = "BiliWebDanmakuThread",
                IsBackground = true
            };
            _thread.Start();
        }
    }

    public void Stop()
    {
        Thread? thread;
        CancellationTokenSource? cts;
        ClientWebSocket? ws;
        lock (_lifecycleLock)
        {
            thread = _thread;
            if (thread is null)
            {
                return;
            }
            cts = _stopCts;
            lock (_lock)
            {
                ws = _ws;
                _ws = null;
            }
        }

        try
        {
            cts?.Cancel();
        }
        catch
        {
        }
        AbortAndDispose(ws);
        if (thread != Thread.CurrentThread)
        {
            thread.Join(TimeSpan.FromMilliseconds(3000));
        }
        lock (_lifecycleLock)
        {
            if (_thread == thread && !thread.IsAlive)
            {
                _thread = null;
            }
        }
    }

    public void Dispose()
    {
        lock (_lifecycleLock)
        {
            if (_disposed)
            {
                return;
            }
            _disposed = true;
        }
        Stop();
        _http.Dispose();
    }

    protected virtual async Task<ClientWebSocket> ConnectWebSocketAsync(
        Uri uri,
        string cookie,
        CancellationToken cancellationToken)
    {
        var ws = new ClientWebSocket();
        ws.Options.SetRequestHeader("User-Agent", BiliWebCommon.UserAgentWeb);
        ws.Options.SetRequestHeader("Accept-Language", "zh-CN,zh;q=0.9");
        try
        {
            ws.Options.SetRequestHeader("Origin", "https://live.bilibili.com");
        }
        catch
        {
        }
        if (cookie.Length > 0)
        {
            ws.Options.SetRequestHeader("Cookie", cookie);
        }

        using var timeoutCts = CancellationTokenSource.CreateLinkedTokenSource(cancellationToken);
        timeoutCts.CancelAfter(WsConnectTimeout);
        try
        {
            await ws.ConnectAsync(uri, timeoutCts.Token).ConfigureAwait(false);
            return ws;
        }
        catch (OperationCanceledException) when (!cancellationToken.IsCancellationRequested)
        {
            ws.Dispose();
            throw new TimeoutException($"连接弹幕服务器超时：{uri}");
        }
        catch
        {
            ws.Dispose();
            throw;
        }
    }

    private void Run(CancellationTokenSource cts)
    {
        var cancellationToken = cts.Token;
        _attemptCounter = 0;
        try
        {
            EmitStatus("connecting", $"正在连接直播间 {RoomSnapshot()} 弹幕...");
            EmitLog($"B 站网页弹幕客户端启动，目标房间号：{RoomSnapshot()}");

            while (!cancellationToken.IsCancellationRequested)
            {
                try
                {
                    ConnectAndListen(cancellationToken);
                    if (cancellationToken.IsCancellationRequested) break;
                    var normalDelay = NextReconnectDelay();
                    EmitLog($"弹幕连接已断开，{normalDelay.TotalSeconds:0} 秒后自动重连");
                    EmitStatus("reconnecting", $"连接断开，{normalDelay.TotalSeconds:0} 秒后自动重连");
                    if (cancellationToken.WaitHandle.WaitOne(normalDelay)) break;
                }
                catch (OperationCanceledException) when (cancellationToken.IsCancellationRequested)
                {
                    break;
                }
                catch (BiliProtocolException exception)
                {
                    if (cancellationToken.IsCancellationRequested)
                    {
                        break;
                    }
                    var delay = NextReconnectDelay();
                    EmitLog($"弹幕协议/鉴权错误：{exception.Message}；{delay.TotalSeconds:0} 秒后重试");
                    EmitStatus("reconnecting", $"{exception.Message}；{delay.TotalSeconds:0} 秒后重试");
                    if (cancellationToken.WaitHandle.WaitOne(delay))
                    {
                        break;
                    }
                }
                catch (Exception exception)
                {
                    if (cancellationToken.IsCancellationRequested)
                    {
                        break;
                    }
                    var delay = NextReconnectDelay();
                    var reason = string.IsNullOrWhiteSpace(exception.Message)
                        ? exception.GetType().Name
                        : exception.Message;
                    EmitLog($"弹幕连接异常：{reason}；{delay.TotalSeconds:0} 秒后重连");
                    EmitStatus("reconnecting", $"{reason}；{delay.TotalSeconds:0} 秒后重连");
                    if (cancellationToken.WaitHandle.WaitOne(delay))
                    {
                        break;
                    }
                }
            }
        }
        finally
        {
            ClientWebSocket? ws;
            lock (_lock)
            {
                ws = _ws;
                _ws = null;
            }
            AbortAndDispose(ws);
            EmitStatus("disconnected", "已断开连接");
            EmitLog("B 站弹幕客户端已停止");
            lock (_lifecycleLock)
            {
                if (_stopCts == cts)
                {
                    _stopCts = null;
                }
                if (_thread == Thread.CurrentThread)
                {
                    _thread = null;
                }
            }
            cts.Dispose();
        }
    }

    private TimeSpan NextReconnectDelay()
    {
        var exponent = Math.Min(_attemptCounter + 1, 5);
        _attemptCounter = Math.Min(_attemptCounter + 1, 5);
        var seconds = Math.Min(ReconnectMaxDelay.TotalSeconds, Math.Pow(2, exponent));
        return TimeSpan.FromSeconds(Math.Max(ReconnectBaseDelay.TotalSeconds, seconds));
    }

    private void ConnectAndListen(CancellationToken cancellationToken)
    {
        var roomId = RoomSnapshot();
        var realRoomId = ResolveRoomId(roomId, cancellationToken);
        var keys = GetWbiKeys(cancellationToken);
        var signedParameters = BiliWebCommon.WbiSign(
            new Dictionary<string, object?>
            {
                ["id"] = realRoomId,
                ["type"] = 0
            },
            keys.ImgKey,
            keys.SubKey);
        using var infoDocument = HttpGetJson(
            DanmuInfoUrl,
            signedParameters,
            $"https://live.bilibili.com/{realRoomId}",
            cancellationToken);
        var infoRoot = infoDocument.RootElement;
        var code = BiliWebCommon.GetInt64(infoRoot, "code", long.MinValue);
        if (code != 0)
        {
            var message = BiliWebCommon.GetString(infoRoot, "message");
            throw new InvalidOperationException($"获取弹幕服务器信息失败：code={code} {message}");
        }

        var data = BiliWebCommon.GetObject(infoRoot, "data");
        var authToken = BiliWebCommon.GetString(data, "token");
        if (authToken.Length == 0)
        {
            throw new InvalidOperationException("弹幕服务器未返回鉴权 token");
        }

        var endpoints = new List<(string Host, int Port)>();
        var hostList = BiliWebCommon.GetArray(data, "host_list");
        if (hostList.ValueKind == JsonValueKind.Array)
        {
            foreach (var item in hostList.EnumerateArray())
            {
                var host = BiliWebCommon.GetString(item, "host");
                if (host.Length == 0)
                {
                    continue;
                }
                var port = (int)BiliWebCommon.GetInt64(item, "wss_port", 443);
                endpoints.Add((host, port > 0 ? port : 443));
            }
        }
        if (endpoints.Count == 0)
        {
            endpoints.Add(("broadcastlv.chat.bilibili.com", 443));
        }

        Exception? lastError = null;
        foreach (var endpoint in endpoints.Take(5))
        {
            cancellationToken.ThrowIfCancellationRequested();
            var uri = new Uri($"wss://{endpoint.Host}:{endpoint.Port}/sub");
            EmitLog($"正在连接弹幕服务器：{uri}");
            ClientWebSocket ws;
            try
            {
                ws = ConnectWebSocketAsync(uri, CookieHeader(), cancellationToken)
                    .GetAwaiter()
                    .GetResult();
            }
            catch (OperationCanceledException) when (cancellationToken.IsCancellationRequested)
            {
                return;
            }
            catch (Exception exception)
            {
                lastError = exception;
                EmitLog($"连接 {uri} 失败：{exception.Message}");
                continue;
            }

            lock (_lock)
            {
                _ws = ws;
            }
            try
            {
                ListenWs(ws, realRoomId, authToken, cancellationToken);
                return;
            }
            finally
            {
                AbortAndDispose(ws);
                lock (_lock)
                {
                    if (_ws == ws)
                    {
                        _ws = null;
                    }
                }
            }
        }

        if (lastError is not null)
        {
            throw new IOException($"所有弹幕服务器均连接失败：{lastError.Message}", lastError);
        }
    }

    private void ListenWs(
        ClientWebSocket ws,
        long realRoomId,
        string authToken,
        CancellationToken cancellationToken)
    {
        var cookies = CookiesSnapshot();
        var uid = ResolveUid(cookies);
        var buvid = ResolveBuvid(cookies);
        var authObject = new Dictionary<string, object?>
        {
            ["uid"] = uid,
            ["roomid"] = realRoomId,
            ["protover"] = 3,
            ["buvid"] = buvid,
            ["key"] = authToken,
            ["platform"] = "web",
            ["type"] = 2
        };
        var authBody = JsonSerializer.SerializeToUtf8Bytes(authObject);
        SendBinary(ws, BiliProtocol.PackPacket(authBody, BiliProtocol.OpAuth, BiliProtocol.ProtocolVersionAuth, 1), cancellationToken);

        var admins = AdminUidsSnapshot();
        if (uid != 0 && !admins.Contains(uid.ToString(CultureInfo.InvariantCulture), StringComparer.Ordinal))
        {
            admins.Add(uid.ToString(CultureInfo.InvariantCulture));
        }

        var buffer = new BiliPacketBuffer();
        var authed = false;
        var startedAt = Environment.TickCount64;
        var authDeadline = startedAt + (long)AuthTimeout.TotalMilliseconds;
        var lastHeartbeat = startedAt;
        var receiveTask = ReceiveMessageAsync(ws, cancellationToken);
        ObserveBackgroundTask(receiveTask);

        try
        {
            while (!cancellationToken.IsCancellationRequested)
            {
                var now = Environment.TickCount64;
                if (!authed && now > authDeadline)
                {
                    throw new BiliProtocolException("等待弹幕服务器鉴权回复超时");
                }
                if (authed && now - lastHeartbeat >= (long)HeartbeatInterval.TotalMilliseconds)
                {
                    try
                    {
                        SendBinary(
                            ws,
                            BiliProtocol.PackPacket(
                                Encoding.UTF8.GetBytes("[object Object]"),
                                BiliProtocol.OpHeartbeat,
                                BiliProtocol.ProtocolVersionAuth,
                                1),
                            cancellationToken);
                        lastHeartbeat = now;
                    }
                    catch (Exception exception) when (exception is not OperationCanceledException)
                    {
                        throw new IOException($"发送心跳失败：{exception.Message}", exception);
                    }
                }

                var completed = Task.WhenAny(
                        receiveTask,
                        Task.Delay(TimeSpan.FromMilliseconds(500), cancellationToken))
                    .GetAwaiter()
                    .GetResult();
                if (completed != receiveTask)
                {
                    continue;
                }

                byte[] raw;
                try
                {
                    raw = receiveTask.GetAwaiter().GetResult();
                }
                catch (OperationCanceledException) when (cancellationToken.IsCancellationRequested)
                {
                    return;
                }
                catch (Exception exception)
                {
                    if (cancellationToken.IsCancellationRequested)
                    {
                        return;
                    }
                    throw new IOException($"弹幕 WebSocket 接收异常：{exception.Message}", exception);
                }
                receiveTask = ReceiveMessageAsync(ws, cancellationToken);
                ObserveBackgroundTask(receiveTask);

                if (raw.Length == 0)
                {
                    throw new IOException("弹幕服务器已关闭连接");
                }

                List<BiliProtocolPacket> packets;
                try
                {
                    packets = buffer.Feed(raw);
                }
                catch (BiliProtocolException exception)
                {
                    EmitLog($"弹幕包解析警告：{exception.Message}");
                    continue;
                }

                foreach (var packet in packets)
                {
                    if (cancellationToken.IsCancellationRequested)
                    {
                        return;
                    }
                    if (packet.Operation == BiliProtocol.OpAuthReply)
                    {
                        if (!authed)
                        {
                            BiliProtocol.ParseAuthReply(packet.Body);
                            authed = true;
                            _attemptCounter = 0;
                            lastHeartbeat = Environment.TickCount64;
                            EmitStatus("connected", $"B 站直播间 {realRoomId} 弹幕已连接");
                            EmitLog("弹幕鉴权成功");
                        }
                        continue;
                    }
                    if (!authed)
                    {
                        continue;
                    }
                    if (packet.Operation == BiliProtocol.OpDanmakuMessage)
                    {
                        var message = BiliProtocol.ParseDanmaku(packet.Body, admins);
                        if (message is not null)
                        {
                            EmitMessage(message);
                        }
                    }
                }
            }
        }
        finally
        {
            try
            {
                if (!cancellationToken.IsCancellationRequested &&
                    ws.State is WebSocketState.Open or WebSocketState.CloseReceived)
                {
                    using var closeCts = new CancellationTokenSource(TimeSpan.FromMilliseconds(500));
                    ws.CloseOutputAsync(
                            WebSocketCloseStatus.NormalClosure,
                            "stop",
                            closeCts.Token)
                        .GetAwaiter()
                        .GetResult();
                }
            }
            catch
            {
            }
        }
    }

    private static async Task<byte[]> ReceiveMessageAsync(
        ClientWebSocket ws,
        CancellationToken cancellationToken)
    {
        using var stream = new MemoryStream();
        var chunk = new byte[8192];
        while (true)
        {
            var result = await ws.ReceiveAsync(new ArraySegment<byte>(chunk), cancellationToken)
                .ConfigureAwait(false);
            if (result.MessageType == WebSocketMessageType.Close)
            {
                throw new WebSocketException("弹幕服务器已关闭连接");
            }
            if (result.Count > 0)
            {
                stream.Write(chunk, 0, result.Count);
            }
            if (result.EndOfMessage)
            {
                return stream.ToArray();
            }
        }
    }

    private static void SendBinary(ClientWebSocket ws, byte[] packet, CancellationToken cancellationToken)
    {
        ws.SendAsync(
                new ArraySegment<byte>(packet),
                WebSocketMessageType.Binary,
                endOfMessage: true,
                cancellationToken)
            .GetAwaiter()
            .GetResult();
    }

    private long ResolveRoomId(string roomId, CancellationToken cancellationToken)
    {
        using var payload = HttpGetJson(
            RoomInitUrl,
            new Dictionary<string, string> { ["id"] = roomId },
            "https://live.bilibili.com/",
            cancellationToken);
        var root = payload.RootElement;
        if (BiliWebCommon.GetInt64(root, "code", long.MinValue) != 0)
        {
            var message = BiliWebCommon.GetString(root, "message");
            if (message.Length == 0)
            {
                message = BiliWebCommon.GetInt64(root, "code").ToString(CultureInfo.InvariantCulture);
            }
            throw new InvalidOperationException($"查询直播间信息失败：{message}");
        }
        var realId = BiliWebCommon.GetInt64(BiliWebCommon.GetObject(root, "data"), "room_id");
        if (realId <= 0)
        {
            throw new InvalidOperationException($"直播间房间号无效：{roomId}");
        }
        return realId;
    }

    private (string ImgKey, string SubKey) GetWbiKeys(CancellationToken cancellationToken)
    {
        var now = DateTimeOffset.UtcNow;
        lock (_lock)
        {
            if (_wbiKeys is not null && now - _wbiFetchedAt < WbiCacheDuration)
            {
                return _wbiKeys.Value;
            }
        }

        using var payload = HttpGetJson(
            NavUrl,
            null,
            BiliWebCommon.Referer,
            cancellationToken);
        var data = BiliWebCommon.GetObject(payload.RootElement, "data");
        var wbiImage = BiliWebCommon.GetObject(data, "wbi_img");
        var imgKey = BiliWebCommon.ExtractWbiKey(BiliWebCommon.GetString(wbiImage, "img_url"));
        var subKey = BiliWebCommon.ExtractWbiKey(BiliWebCommon.GetString(wbiImage, "sub_url"));
        if (imgKey.Length == 0 || subKey.Length == 0)
        {
            throw new InvalidOperationException("获取 WBI 签名密钥失败");
        }
        lock (_lock)
        {
            _wbiKeys = (imgKey, subKey);
            _wbiFetchedAt = now;
        }
        return (imgKey, subKey);
    }

    private JsonDocument HttpGetJson(
        string url,
        IReadOnlyDictionary<string, string>? parameters,
        string referer,
        CancellationToken cancellationToken)
    {
        var fullUrl = url;
        if (parameters is not null && parameters.Count > 0)
        {
            fullUrl += "?" + BiliWebCommon.BuildQuery(parameters, false);
        }
        using var request = new HttpRequestMessage(HttpMethod.Get, fullUrl);
        request.Headers.TryAddWithoutValidation("User-Agent", BiliWebCommon.UserAgentWeb);
        request.Headers.TryAddWithoutValidation("Referer", referer);
        var cookie = CookieHeader();
        if (cookie.Length > 0)
        {
            request.Headers.TryAddWithoutValidation("Cookie", cookie);
        }

        using var response = _http.Send(request, HttpCompletionOption.ResponseContentRead, cancellationToken);
        if (!response.IsSuccessStatusCode)
        {
            throw new InvalidOperationException($"HTTP {(int)response.StatusCode}");
        }
        var body = response.Content.ReadAsStringAsync(cancellationToken).GetAwaiter().GetResult();
        try
        {
            var document = JsonDocument.Parse(body);
            if (document.RootElement.ValueKind != JsonValueKind.Object)
            {
                document.Dispose();
                throw new InvalidOperationException($"接口返回格式异常：{url}");
            }
            return document;
        }
        catch (JsonException exception)
        {
            throw new InvalidOperationException($"接口返回非 JSON：{url}", exception);
        }
    }

    private long ResolveUid(Dictionary<string, string> cookies)
    {
        string? raw = null;
        if (_uidProvider is not null)
        {
            try
            {
                raw = _uidProvider();
            }
            catch
            {
            }
        }
        if (string.IsNullOrWhiteSpace(raw))
        {
            cookies.TryGetValue("DedeUserID", out raw);
        }
        return long.TryParse(raw, NumberStyles.Integer, CultureInfo.InvariantCulture, out var uid) && uid > 0
            ? uid
            : 0;
    }

    private string ResolveBuvid(Dictionary<string, string> cookies)
    {
        var buvid = "";
        if (_buvidProvider is not null)
        {
            try
            {
                buvid = (_buvidProvider() ?? "").Trim();
            }
            catch
            {
                buvid = "";
            }
        }
        if (buvid.Length == 0 && cookies.TryGetValue("buvid3", out var cookieBuvid))
        {
            buvid = cookieBuvid;
        }
        return buvid;
    }

    private Dictionary<string, string> CookiesSnapshot()
    {
        if (_cookieProvider is null)
        {
            return new Dictionary<string, string>(StringComparer.Ordinal);
        }
        try
        {
            var provided = _cookieProvider();
            return provided is null
                ? new Dictionary<string, string>(StringComparer.Ordinal)
                : new Dictionary<string, string>(provided, StringComparer.Ordinal);
        }
        catch
        {
            return new Dictionary<string, string>(StringComparer.Ordinal);
        }
    }

    private string CookieHeader()
    {
        return string.Join(
            "; ",
            CookiesSnapshot()
                .Where(pair => !string.IsNullOrEmpty(pair.Value))
                .Select(pair => $"{pair.Key}={pair.Value}"));
    }

    private string RoomSnapshot()
    {
        lock (_lock)
        {
            return _roomId;
        }
    }

    private List<string> AdminUidsSnapshot()
    {
        lock (_lock)
        {
            return new List<string>(_adminUids);
        }
    }

    private static List<string> NormalizeAdminUids(List<string>? values)
    {
        return (values ?? new List<string>())
            .Select(value => (value ?? "").Trim())
            .Where(value => value.Length > 0)
            .Distinct(StringComparer.Ordinal)
            .ToList();
    }

    private void EmitMessage(DanmakuMessage message)
    {
        try
        {
            MessageReceived?.Invoke(message);
        }
        catch
        {
        }
    }

    private void EmitStatus(string state, string detail)
    {
        lock (_lock)
        {
            _lastStatus = (state, detail);
        }
        try
        {
            StatusChanged?.Invoke(state, detail);
        }
        catch
        {
        }
    }

    private void EmitLog(string text)
    {
        try
        {
            LogEmitted?.Invoke(text);
        }
        catch
        {
        }
    }

    private static void AbortAndDispose(ClientWebSocket? ws)
    {
        if (ws is null)
        {
            return;
        }
        try
        {
            ws.Abort();
        }
        catch
        {
        }
        try
        {
            ws.Dispose();
        }
        catch
        {
        }
    }

    private static void ObserveBackgroundTask(Task task)
    {
        _ = task.ContinueWith(
            completed => _ = completed.Exception,
            CancellationToken.None,
            TaskContinuationOptions.OnlyOnFaulted | TaskContinuationOptions.ExecuteSynchronously,
            TaskScheduler.Default);
    }
}
