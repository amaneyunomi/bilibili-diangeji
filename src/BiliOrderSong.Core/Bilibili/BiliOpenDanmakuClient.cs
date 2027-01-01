using System.Globalization;
using System.Net.Http.Headers;
using System.Net.WebSockets;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using BiliOrderSong.Core.Models;

namespace BiliOrderSong.Core.Bilibili;

public sealed class BiliOpenApiException : Exception
{
    public string Code { get; }
    public string RawResponse { get; }

    public BiliOpenApiException(string message, string code = "", string rawResponse = "", Exception? inner = null)
        : base(message, inner)
    {
        Code = code;
        RawResponse = rawResponse;
    }
}

public static class BiliOpenApiAuth
{
    private static readonly string[] SignatureHeaderOrder =
    {
        "x-bili-accesskeyid",
        "x-bili-content-md5",
        "x-bili-signature-method",
        "x-bili-signature-nonce",
        "x-bili-signature-version",
        "x-bili-timestamp"
    };

    public static string BuildSignatureString(
        string accessKeyId,
        string contentMd5,
        string nonce,
        long timestamp)
    {
        var values = new[]
        {
            accessKeyId ?? "",
            contentMd5 ?? "",
            "HMAC-SHA256",
            nonce ?? "",
            "1.0",
            timestamp.ToString(CultureInfo.InvariantCulture)
        };
        return string.Join(
            "\n",
            SignatureHeaderOrder.Select((name, index) => $"{name}:{values[index]}"));
    }

    public static string ComputeSignature(string accessKeySecret, string signatureString)
    {
        using var hmac = new HMACSHA256(Encoding.UTF8.GetBytes(accessKeySecret ?? ""));
        return Convert.ToHexString(hmac.ComputeHash(Encoding.UTF8.GetBytes(signatureString ?? ""))).ToLowerInvariant();
    }

    public static string Md5Hex(ReadOnlySpan<byte> payload)
    {
        return Convert.ToHexString(MD5.HashData(payload)).ToLowerInvariant();
    }

    public static Dictionary<string, string> BuildSignedHeaders(
        string accessKeyId,
        string accessKeySecret,
        byte[]? bodyBytes,
        long? timestamp = null,
        string? nonce = null)
    {
        var seconds = timestamp ?? DateTimeOffset.UtcNow.ToUnixTimeSeconds();
        var nonceValue = string.IsNullOrEmpty(nonce) ? Guid.NewGuid().ToString() : nonce;
        var contentMd5 = Md5Hex(bodyBytes ?? Array.Empty<byte>());
        var signatureString = BuildSignatureString(
            accessKeyId ?? "",
            contentMd5,
            nonceValue,
            seconds);
        var signature = ComputeSignature(accessKeySecret ?? "", signatureString);
        return new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase)
        {
            ["Content-Type"] = "application/json",
            ["Accept"] = "application/json",
            ["x-bili-accesskeyid"] = accessKeyId ?? "",
            ["x-bili-content-md5"] = contentMd5,
            ["x-bili-signature-method"] = "HMAC-SHA256",
            ["x-bili-signature-nonce"] = nonceValue,
            ["x-bili-signature-version"] = "1.0",
            ["x-bili-timestamp"] = seconds.ToString(CultureInfo.InvariantCulture),
            ["Authorization"] = signature
        };
    }
}

public class BiliOpenDanmakuClient : IBiliDanmakuSource
{
    private const string BaseUrl = "https://live-open.biliapi.com";
    private static readonly TimeSpan ApiTimeout = TimeSpan.FromSeconds(10);
    private static readonly TimeSpan WsConnectTimeout = TimeSpan.FromSeconds(15);
    private static readonly TimeSpan AuthTimeout = TimeSpan.FromSeconds(12);
    private static readonly TimeSpan HeartbeatInterval = TimeSpan.FromSeconds(20);
    private static readonly TimeSpan ReconnectMaxDelay = TimeSpan.FromSeconds(30);

    private readonly object _lock = new();
    private readonly object _lifecycleLock = new();
    private readonly HttpClient _http;
    private string _accessKeyId;
    private string _accessKeySecret;
    private long _appId;
    private string _roomCode;
    private List<string> _adminUids;

    private Thread? _thread;
    private CancellationTokenSource? _stopCts;
    private ClientWebSocket? _ws;
    private (string AccessKeyId, string AccessKeySecret, long AppId, string GameId)? _activeGame;
    private (string State, string Detail) _lastStatus = ("disconnected", "");
    private int _attemptCounter;
    private bool _disposed;

    public BiliOpenDanmakuClient(
        string accessKeyId,
        string accessKeySecret,
        long appId,
        string roomCode,
        List<string>? adminUids = null,
        HttpMessageHandler? handler = null)
    {
        _accessKeyId = (accessKeyId ?? "").Trim();
        _accessKeySecret = (accessKeySecret ?? "").Trim();
        _appId = appId;
        _roomCode = (roomCode ?? "").Trim();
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

    public void UpdateCredentials(
        string accessKeyId,
        string accessKeySecret,
        long appId,
        string roomCode,
        List<string>? adminUids = null)
    {
        bool changed;
        lock (_lock)
        {
            var nextId = (accessKeyId ?? "").Trim();
            var nextSecret = (accessKeySecret ?? "").Trim();
            var nextRoom = (roomCode ?? "").Trim();
            changed = !string.Equals(nextId, _accessKeyId, StringComparison.Ordinal) ||
                      !string.Equals(nextSecret, _accessKeySecret, StringComparison.Ordinal) ||
                      appId != _appId ||
                      !string.Equals(nextRoom, _roomCode, StringComparison.Ordinal);
            _accessKeyId = nextId;
            _accessKeySecret = nextSecret;
            _appId = appId;
            _roomCode = nextRoom;
            if (adminUids is not null)
            {
                _adminUids = NormalizeAdminUids(adminUids);
            }
        }
        EmitLog(changed ? "B 站弹幕凭据已更新，将在下次连接时生效" : "B 站弹幕凭据已更新");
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
            var validationError = ValidateCredentials();
            if (validationError is not null)
            {
                EmitLog(validationError);
                EmitStatus("error", validationError);
                return;
            }
            var cts = new CancellationTokenSource();
            _stopCts = cts;
            _thread = new Thread(() => Run(cts))
            {
                Name = "BilibiliOpenDanmakuThread",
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
        if (thread != Thread.CurrentThread && thread.IsAlive)
        {
            EndGameBestEffort(TimeSpan.FromMilliseconds(400));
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
        CancellationToken cancellationToken)
    {
        var ws = new ClientWebSocket();
        ws.Options.SetRequestHeader("User-Agent", BiliWebCommon.UserAgentWeb);
        ws.Options.SetRequestHeader("Accept-Language", "zh-CN,zh;q=0.9");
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
            var validationError = ValidateCredentials();
            if (validationError is not null)
            {
                EmitLog(validationError);
                EmitStatus("error", validationError);
                return;
            }
            EmitLog("B 站弹幕客户端启动，正在连接弹幕服务器...");
            EmitStatus("connecting", "正在连接 B 站弹幕服务器...");
            while (!cancellationToken.IsCancellationRequested)
            {
                try
                {
                    ConnectAndListen(cancellationToken);
                    break;
                }
                catch (OperationCanceledException) when (cancellationToken.IsCancellationRequested)
                {
                    break;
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
                    EmitLog($"B 站弹幕连接异常：{reason}；将在 {delay.TotalSeconds:0} 秒后重连");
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
            EndGameBestEffort(TimeSpan.FromMilliseconds(1500));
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
        return TimeSpan.FromSeconds(seconds);
    }

    private void ConnectAndListen(CancellationToken cancellationToken)
    {
        var (accessKeyId, accessKeySecret, appId, roomCode) = SnapshotCredentials();
        var info = GameStart(accessKeyId, accessKeySecret, appId, roomCode);
        lock (_lock)
        {
            _activeGame = (accessKeyId, accessKeySecret, appId, info.GameId);
        }
        try
        {
            var ws = OpenWebSocket(info.WssLinks, cancellationToken);
            lock (_lock)
            {
                _ws = ws;
            }
            try
            {
                ListenWs(ws, accessKeyId, accessKeySecret, info.GameId, info.AuthBody, cancellationToken);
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
        finally
        {
            EndGameBestEffort(TimeSpan.FromMilliseconds(1500));
        }
    }

    private ClientWebSocket OpenWebSocket(List<string> links, CancellationToken cancellationToken)
    {
        var candidates = links
            .Select(link => (link ?? "").Trim())
            .Where(link => link.Length > 0)
            .Distinct(StringComparer.OrdinalIgnoreCase)
            .OrderByDescending(link => link.StartsWith("wss://", StringComparison.OrdinalIgnoreCase))
            .ToList();
        if (candidates.Count == 0)
        {
            throw new BiliOpenApiException("没有可用的弹幕服务器地址（wss_link 为空）");
        }

        var errors = new List<string>();
        foreach (var candidate in candidates)
        {
            if (cancellationToken.IsCancellationRequested)
            {
                throw new OperationCanceledException(cancellationToken);
            }
            try
            {
                EmitLog($"尝试连接弹幕服务器：{candidate}");
                return ConnectWebSocketAsync(new Uri(candidate), cancellationToken).GetAwaiter().GetResult();
            }
            catch (OperationCanceledException) when (cancellationToken.IsCancellationRequested)
            {
                throw;
            }
            catch (Exception exception)
            {
                errors.Add($"{candidate}：{exception.Message}");
                EmitLog($"连接弹幕服务器失败：{candidate}（{exception.Message}）");
            }
        }
        throw new BiliOpenApiException("所有弹幕服务器地址均连接失败：" + string.Join("；", errors.Take(3)));
    }

    private void ListenWs(
        ClientWebSocket ws,
        string accessKeyId,
        string accessKeySecret,
        string gameId,
        string authBody,
        CancellationToken cancellationToken)
    {
        SendBinary(
            ws,
            BiliProtocol.PackPacket(Encoding.UTF8.GetBytes(authBody), BiliProtocol.OpAuth, BiliProtocol.ProtocolVersionAuth, 1),
            cancellationToken);
        EmitLog("弹幕 WebSocket 已连接，已发送鉴权包");

        var buffer = new BiliPacketBuffer();
        var authed = false;
        var authDeadline = Environment.TickCount64 + (long)AuthTimeout.TotalMilliseconds;
        var lastHeartbeat = Environment.TickCount64;
        var receiveTask = ReceiveMessageAsync(ws, cancellationToken);
        ObserveBackgroundTask(receiveTask);

        try
        {
            while (!cancellationToken.IsCancellationRequested)
            {
                var now = Environment.TickCount64;
                if (!authed && now > authDeadline)
                {
                    throw new BiliProtocolException("等待 B 站弹幕服务器鉴权回复超时");
                }
                if (authed && now - lastHeartbeat >= (long)HeartbeatInterval.TotalMilliseconds)
                {
                    try
                    {
                        SendBinary(
                            ws,
                            BiliProtocol.PackPacket(
                                Encoding.UTF8.GetBytes("{}"),
                                BiliProtocol.OpHeartbeat,
                                BiliProtocol.ProtocolVersionAuth,
                                1),
                            cancellationToken);
                        lastHeartbeat = now;
                    }
                    catch (Exception exception) when (exception is not OperationCanceledException)
                    {
                        throw new IOException($"发送弹幕心跳包失败：{exception.Message}", exception);
                    }
                    HeartbeatGameBestEffort(accessKeyId, accessKeySecret, gameId);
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
                    throw new IOException($"弹幕 WebSocket 接收失败：{exception.Message}", exception);
                }
                receiveTask = ReceiveMessageAsync(ws, cancellationToken);
                ObserveBackgroundTask(receiveTask);
                if (raw.Length == 0)
                {
                    throw new IOException("B 站弹幕服务器已关闭连接");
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
                            EmitLog("B 站弹幕鉴权成功");
                            EmitStatus("connected", "B 站弹幕已连接");
                        }
                        continue;
                    }
                    if (!authed)
                    {
                        continue;
                    }
                    if (packet.Operation == BiliProtocol.OpDanmakuMessage)
                    {
                        try
                        {
                            var message = BiliProtocol.ParseDanmaku(packet.Body, AdminUidsSnapshot());
                            if (message is not null)
                            {
                                EmitMessage(message);
                            }
                        }
                        catch (Exception exception)
                        {
                            EmitLog($"弹幕消息解析失败：{exception.Message}");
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

    private GameInfo GameStart(
        string accessKeyId,
        string accessKeySecret,
        long appId,
        string roomCode)
    {
        using var document = PostApi(
            "/v2/app/start",
            new Dictionary<string, object?>
            {
                ["code"] = roomCode,
                ["app_id"] = appId
            },
            TimeSpan.FromSeconds(10),
            accessKeyId,
            accessKeySecret);
        var root = document.RootElement;
        var data = BiliWebCommon.GetObject(root, "data");
        if (data.ValueKind != JsonValueKind.Object)
        {
            throw new BiliOpenApiException("B 站开放平台启动接口未返回 data 数据");
        }
        var gameInfo = BiliWebCommon.GetObject(data, "game_info");
        var websocketInfo = BiliWebCommon.GetObject(data, "websocket_info");
        var gameId = BiliWebCommon.GetString(gameInfo, "game_id");
        if (gameId.Length == 0)
        {
            throw new BiliOpenApiException("B 站开放平台启动接口未返回 game_id");
        }
        var links = new List<string>();
        var rawLinks = BiliWebCommon.GetArray(websocketInfo, "wss_link");
        if (rawLinks.ValueKind == JsonValueKind.Array)
        {
            foreach (var link in rawLinks.EnumerateArray())
            {
                if (link.ValueKind == JsonValueKind.String)
                {
                    var value = (link.GetString() ?? "").Trim();
                    if (value.Length > 0)
                    {
                        links.Add(value);
                    }
                }
            }
        }
        if (links.Count == 0)
        {
            throw new BiliOpenApiException("B 站开放平台启动接口未返回可用的弹幕服务器地址（wss_link）");
        }

        var authBody = "";
        if (BiliWebCommon.TryGetProperty(websocketInfo, "auth_body", out var authElement))
        {
            authBody = authElement.ValueKind == JsonValueKind.String
                ? authElement.GetString() ?? ""
                : authElement.GetRawText();
        }
        if (string.IsNullOrWhiteSpace(authBody))
        {
            throw new BiliOpenApiException("B 站开放平台启动接口未返回鉴权信息（auth_body）");
        }
        return new GameInfo(gameId, links, authBody);
    }

    private void HeartbeatGameBestEffort(string accessKeyId, string accessKeySecret, string gameId)
    {
        try
        {
            using var _ = PostApi(
                "/v2/app/heartbeat",
                new Dictionary<string, object?> { ["game_id"] = gameId },
                TimeSpan.FromSeconds(10),
                accessKeyId,
                accessKeySecret);
        }
        catch (Exception exception)
        {
            EmitLog($"B 站开放平台项目心跳失败（已忽略）：{exception.Message}");
        }
    }

    private void EndGameBestEffort(TimeSpan timeout)
    {
        (string AccessKeyId, string AccessKeySecret, long AppId, string GameId)? active;
        lock (_lock)
        {
            active = _activeGame;
            _activeGame = null;
        }
        if (active is null)
        {
            return;
        }
        try
        {
            using var _ = PostApi(
                "/v2/app/end",
                new Dictionary<string, object?>
                {
                    ["app_id"] = active.Value.AppId,
                    ["game_id"] = active.Value.GameId
                },
                timeout,
                active.Value.AccessKeyId,
                active.Value.AccessKeySecret);
            EmitLog("已调用 B 站开放平台 gameEnd 结束场次");
        }
        catch (Exception exception)
        {
            EmitLog($"调用 B 站开放平台 gameEnd 失败（已忽略）：{exception.Message}");
        }
    }

    private JsonDocument PostApi(
        string path,
        Dictionary<string, object?> payload,
        TimeSpan timeout,
        string? accessKeyId = null,
        string? accessKeySecret = null)
    {
        if (accessKeyId is null || accessKeySecret is null)
        {
            var snapshot = SnapshotCredentials();
            accessKeyId ??= snapshot.AccessKeyId;
            accessKeySecret ??= snapshot.AccessKeySecret;
        }

        var body = JsonSerializer.SerializeToUtf8Bytes(payload);
        var signedHeaders = BiliOpenApiAuth.BuildSignedHeaders(accessKeyId, accessKeySecret, body);
        var url = BaseUrl + path;
        using var request = new HttpRequestMessage(HttpMethod.Post, url);
        request.Content = new ByteArrayContent(body);
        request.Content.Headers.ContentType = new MediaTypeHeaderValue("application/json");
        foreach (var pair in signedHeaders)
        {
            if (string.Equals(pair.Key, "Content-Type", StringComparison.OrdinalIgnoreCase))
            {
                continue;
            }
            if (!request.Headers.TryAddWithoutValidation(pair.Key, pair.Value))
            {
                request.Content.Headers.TryAddWithoutValidation(pair.Key, pair.Value);
            }
        }

        using var timeoutCts = new CancellationTokenSource(timeout);
        HttpResponseMessage response;
        try
        {
            response = _http.Send(request, HttpCompletionOption.ResponseContentRead, timeoutCts.Token);
        }
        catch (Exception exception)
        {
            throw new BiliOpenApiException($"请求 B 站开放平台接口失败（{path}）：{exception.Message}", inner: exception);
        }

        using (response)
        {
            var text = response.Content.ReadAsStringAsync(timeoutCts.Token).GetAwaiter().GetResult();
            try
            {
                var document = JsonDocument.Parse(text);
                if (document.RootElement.ValueKind != JsonValueKind.Object)
                {
                    document.Dispose();
                    throw new BiliOpenApiException($"B 站开放平台接口返回格式异常（{path}）");
                }
                var codeElement = BiliWebCommon.GetInt64(document.RootElement, "code", long.MinValue);
                if (codeElement != 0)
                {
                    var rawCode = BiliWebCommon.TryGetProperty(document.RootElement, "code", out var codeProperty)
                        ? BiliWebCommon.ElementToString(codeProperty)
                        : "unknown";
                    var message = BiliWebCommon.GetString(document.RootElement, "message");
                    if (message.Length == 0)
                    {
                        message = BiliWebCommon.GetString(document.RootElement, "msg", "未知错误");
                    }
                    var raw = document.RootElement.GetRawText();
                    document.Dispose();
                    throw new BiliOpenApiException(
                        $"B 站开放平台接口返回错误（{path}，code={rawCode}）：{message}",
                        rawCode,
                        raw);
                }
                return document;
            }
            catch (JsonException exception)
            {
                var snippet = text.Trim();
                if (snippet.Length > 200)
                {
                    snippet = snippet[..200];
                }
                throw new BiliOpenApiException(
                    $"B 站开放平台接口返回非 JSON 响应（{path}，HTTP {(int)response.StatusCode}）：{snippet}",
                    inner: exception);
            }
        }
    }

    private string? ValidateCredentials()
    {
        string accessKeyId;
        string accessKeySecret;
        string roomCode;
        lock (_lock)
        {
            accessKeyId = _accessKeyId;
            accessKeySecret = _accessKeySecret;
            roomCode = _roomCode;
        }
        var missing = new List<string>();
        if (accessKeyId.Length == 0)
        {
            missing.Add("AccessKeyId");
        }
        if (accessKeySecret.Length == 0)
        {
            missing.Add("AccessKeySecret");
        }
        if (roomCode.Length == 0)
        {
            missing.Add("直播间身份码（room_code）");
        }
        return missing.Count == 0 ? null : "请填写 B 站开放平台配置：" + string.Join("、", missing);
    }

    private (string AccessKeyId, string AccessKeySecret, long AppId, string RoomCode) SnapshotCredentials()
    {
        lock (_lock)
        {
            return (_accessKeyId, _accessKeySecret, _appId, _roomCode);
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
                throw new WebSocketException("B 站弹幕服务器已关闭连接");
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

    private sealed record GameInfo(string GameId, List<string> WssLinks, string AuthBody);
}
