using System.Globalization;
using System.Net.Http.Headers;
using System.Text;
using System.Text.Encodings.Web;
using System.Text.Json;
using BiliOrderSong.Core.Config;

namespace BiliOrderSong.Core.Bilibili;

public class BiliWebLoginClient : IBiliWebLoginClient
{
    private const string AuthCodeUrl = "https://passport.bilibili.com/x/passport-tv-login/qrcode/auth_code";
    private const string PollUrl = "https://passport.bilibili.com/x/passport-tv-login/qrcode/poll";
    private const string NavUrl = "https://api.bilibili.com/x/web-interface/nav";
    private const string SpiUrl = "https://api.bilibili.com/x/frontend/finger/spi";
    private const string RoomOldUrl = "https://api.live.bilibili.com/room/v1/Room/getRoomInfoOld";

    private static readonly JsonSerializerOptions SessionJsonOptions = new()
    {
        WriteIndented = true,
        Encoder = JavaScriptEncoder.UnsafeRelaxedJsonEscaping,
        PropertyNameCaseInsensitive = true
    };

    private readonly object _lock = new();
    private readonly HttpClient _http;
    private readonly string _sessionPath;
    private readonly Dictionary<string, string> _cookies = new(StringComparer.Ordinal);
    private string _buvid = BiliWebCommon.GenerateBuvid();
    private Dictionary<string, string>? _user;
    private string _lastQrUrl = "";

    public BiliWebLoginClient(ConfigStore store, HttpMessageHandler? handler = null)
    {
        ArgumentNullException.ThrowIfNull(store);
        _sessionPath = Path.Combine(store.DataDir, "bili_session.json");
        _http = new HttpClient(handler ?? new HttpClientHandler { UseCookies = false }, disposeHandler: false)
        {
            Timeout = TimeSpan.FromSeconds(10)
        };
        Restore();
    }

    public static string UserAgentWeb => BiliWebCommon.UserAgentWeb;
    public static string UserAgentTv => BiliWebCommon.UserAgentTv;

    public static Dictionary<string, string> AppSign(
        IReadOnlyDictionary<string, object?> parameters,
        long? timestamp = null)
    {
        return BiliWebCommon.AppSign(parameters, timestamp);
    }

    public static Dictionary<string, string> WbiSign(
        IReadOnlyDictionary<string, object?> parameters,
        string imgKey,
        string subKey,
        long? wts = null)
    {
        return BiliWebCommon.WbiSign(parameters, imgKey, subKey, wts);
    }

    public static string GenerateBuvid()
    {
        return BiliWebCommon.GenerateBuvid();
    }

    public Dictionary<string, string> GetQr()
    {
        var signed = BiliWebCommon.AppSign(new Dictionary<string, object?>
        {
            ["local_id"] = "0",
            ["platform"] = "android",
            ["mobi_app"] = "android_hd"
        });
        using var response = SendTvPost(AuthCodeUrl, signed);
        using var document = ParseJsonResponse(response, "获取 B 站二维码");
        var root = document.RootElement;
        var code = BiliWebCommon.GetInt64(root, "code", long.MinValue);
        if (code != 0)
        {
            var message = FirstMessage(root, "未知错误");
            throw new InvalidOperationException($"获取 B 站二维码失败：{message}（code={code}）");
        }

        var data = BiliWebCommon.GetObject(root, "data");
        var authCode = BiliWebCommon.GetString(data, "auth_code");
        var url = BiliWebCommon.GetString(data, "url");
        if (authCode.Length == 0 || url.Length == 0)
        {
            throw new InvalidOperationException("B 站二维码接口未返回有效 auth_code 或 url");
        }
        lock (_lock)
        {
            _lastQrUrl = url;
        }
        return new Dictionary<string, string>(StringComparer.Ordinal)
        {
            ["auth_code"] = authCode,
            ["qrcode_key"] = authCode,
            ["url"] = url
        };
    }

    public Dictionary<string, object?> PollQr(string authCode)
    {
        var signed = BiliWebCommon.AppSign(new Dictionary<string, object?>
        {
            ["auth_code"] = authCode ?? "",
            ["local_id"] = "0"
        });
        using var response = SendTvPost(PollUrl, signed);
        using var document = ParseJsonResponse(response, "轮询 B 站二维码");
        var root = document.RootElement;
        var code = BiliWebCommon.GetInt64(root, "code", long.MinValue);
        var message = FirstMessage(root, "");

        if (code == 0)
        {
            var data = BiliWebCommon.GetObject(root, "data");
            var extracted = ExtractCookieInfo(data);
            lock (_lock)
            {
                foreach (var pair in extracted)
                {
                    _cookies[pair.Key] = pair.Value;
                }
            }

            var user = GetAccount(force: true);
            lock (_lock)
            {
                var uid = user is not null && user.TryGetValue("user_id", out var userId) && userId.Length > 0
                    ? userId
                    : extracted.GetValueOrDefault("DedeUserID", "");
                if (uid.Length == 0 && BiliWebCommon.TryGetProperty(data, "mid", out var midElement))
                {
                    uid = BiliWebCommon.ElementToString(midElement);
                }
                if (user is null)
                {
                    user = BuildUser(uid, "B站用户", "");
                }
                NormalizeUser(user, uid);
                _user = new Dictionary<string, string>(user, StringComparer.Ordinal);
                if (uid.Length > 0)
                {
                    _cookies.TryAdd("DedeUserID", uid);
                }
                SaveLocked();
            }

            var cookiesSnapshot = GetCookies();
            var nickname = user.GetValueOrDefault("nickname", "");
            var avatarUrl = user.GetValueOrDefault("avatar_url", "");
            var mid = user.GetValueOrDefault("user_id", "");
            return new Dictionary<string, object?>(StringComparer.Ordinal)
            {
                ["status"] = "success",
                ["user"] = new Dictionary<string, string>(user, StringComparer.Ordinal),
                ["nickname"] = nickname,
                ["avatar_url"] = avatarUrl,
                ["mid"] = mid,
                ["cookies"] = cookiesSnapshot,
                ["url"] = "",
                ["message"] = message.Length > 0 ? message : "登录成功"
            };
        }

        if (code is 86039 or 86101)
        {
            return StatusResult("waiting", message.Length > 0 ? message : "二维码尚未验证");
        }
        if (code == 86090)
        {
            return StatusResult("scanned", message.Length > 0 ? message : "已扫码，待确认");
        }
        if (code == 86038)
        {
            return StatusResult("expired", message.Length > 0 ? message : "二维码已过期");
        }
        return StatusResult("error", $"{(message.Length > 0 ? message : "未知错误")} (code={code})");
    }

    public Dictionary<string, string> GetCookies()
    {
        lock (_lock)
        {
            return new Dictionary<string, string>(_cookies, StringComparer.Ordinal);
        }
    }

    public bool IsLoggedIn()
    {
        lock (_lock)
        {
            return _cookies.TryGetValue("SESSDATA", out var sessData) && !string.IsNullOrWhiteSpace(sessData);
        }
    }

    public Dictionary<string, string>? GetAccount(bool force = false)
    {
        if (!IsLoggedIn())
        {
            return null;
        }
        lock (_lock)
        {
            if (_user is not null && !force)
            {
                return new Dictionary<string, string>(_user, StringComparer.Ordinal);
            }
        }

        try
        {
            using var request = new HttpRequestMessage(HttpMethod.Get, NavUrl);
            ApplyHeaders(request, WebHeaders());
            using var response = _http.Send(request);
            MergeSetCookies(response);
            using var document = ParseJsonResponse(response, "获取 B 站账号");
            var root = document.RootElement;
            var data = BiliWebCommon.GetObject(root, "data");
            if (BiliWebCommon.GetInt64(root, "code", -1) == 0 && BiliWebCommon.GetBool(data, "isLogin"))
            {
                var mid = BiliWebCommon.GetString(data, "mid");
                var user = BuildUser(
                    mid,
                    BiliWebCommon.GetString(data, "uname"),
                    BiliWebCommon.GetString(data, "face"));
                lock (_lock)
                {
                    _user = new Dictionary<string, string>(user, StringComparer.Ordinal);
                    SaveLocked();
                }
                return user;
            }
        }
        catch
        {
            lock (_lock)
            {
                if (_user is not null)
                {
                    return new Dictionary<string, string>(_user, StringComparer.Ordinal);
                }
            }
            return FallbackUser();
        }

        return null;
    }

    public void Logout()
    {
        lock (_lock)
        {
            _cookies.Clear();
            _user = null;
            _buvid = BiliWebCommon.GenerateBuvid();
            try
            {
                if (File.Exists(_sessionPath))
                {
                    File.Delete(_sessionPath);
                }
            }
            catch
            {
            }
        }
    }

    public string GetBuvid3()
    {
        lock (_lock)
        {
            if (_cookies.TryGetValue("buvid3", out var existing) && !string.IsNullOrWhiteSpace(existing))
            {
                return existing;
            }
        }

        try
        {
            using var request = new HttpRequestMessage(HttpMethod.Get, SpiUrl);
            ApplyHeaders(request, WebHeaders());
            using var response = _http.Send(request);
            MergeSetCookies(response);
            using var document = ParseJsonResponse(response, "获取 B 站 buvid");
            var data = BiliWebCommon.GetObject(document.RootElement, "data");
            var buvid3 = BiliWebCommon.GetString(data, "b_3");
            var buvid4 = BiliWebCommon.GetString(data, "b_4");
            if (buvid3.Length > 0)
            {
                lock (_lock)
                {
                    _cookies["buvid3"] = buvid3;
                    if (buvid4.Length > 0)
                    {
                        _cookies["buvid4"] = buvid4;
                    }
                    SaveLocked();
                }
                return buvid3;
            }
        }
        catch
        {
        }
        return "";
    }

    public string GetMyLiveRoomId()
    {
        var mid = GetCookies().GetValueOrDefault("DedeUserID", "");
        var user = GetAccount();
        if (user is not null &&
            user.TryGetValue("user_id", out var userId) &&
            !string.IsNullOrWhiteSpace(userId))
        {
            mid = userId;
        }
        if (mid.Length == 0)
        {
            return "";
        }

        try
        {
            var url = RoomOldUrl + "?mid=" + BiliWebCommon.EncodeQueryComponent(mid, false);
            using var request = new HttpRequestMessage(HttpMethod.Get, url);
            ApplyHeaders(request, WebHeaders("https://live.bilibili.com/"));
            using var response = _http.Send(request);
            MergeSetCookies(response);
            using var document = ParseJsonResponse(response, "查询直播间");
            var root = document.RootElement;
            if (BiliWebCommon.GetInt64(root, "code", -1) == 0)
            {
                var data = BiliWebCommon.GetObject(root, "data");
                var rid = BiliWebCommon.GetString(data, "roomid");
                if (rid.Length == 0)
                {
                    rid = BiliWebCommon.GetString(data, "room_id");
                }
                if (BiliWebCommon.GetInt64(data, "roomStatus") == 1 && rid.Length > 0 && rid != "0")
                {
                    return rid;
                }
            }
        }
        catch
        {
        }
        return "";
    }

    private HttpResponseMessage SendTvPost(string url, Dictionary<string, string> signed)
    {
        var query = BiliWebCommon.BuildQuery(signed, false);
        using var request = new HttpRequestMessage(HttpMethod.Post, url + "?" + query);
        request.Content = new StringContent("", Encoding.UTF8, "application/x-www-form-urlencoded");
        var headers = request.Headers;
        headers.TryAddWithoutValidation("buvid", GetBuvidSnapshot());
        headers.TryAddWithoutValidation("env", "prod");
        headers.TryAddWithoutValidation("app-key", "android_hd");
        headers.TryAddWithoutValidation("User-Agent", BiliWebCommon.UserAgentTv);
        headers.TryAddWithoutValidation("x-bili-trace-id", BiliWebCommon.TraceId);
        headers.TryAddWithoutValidation("x-bili-aurora-eid", "");
        headers.TryAddWithoutValidation("x-bili-aurora-zone", "");
        var response = _http.Send(request);
        MergeSetCookies(response);
        return response;
    }

    private void Restore()
    {
        lock (_lock)
        {
            if (!File.Exists(_sessionPath))
            {
                return;
            }
            try
            {
                using var document = JsonDocument.Parse(File.ReadAllText(_sessionPath, Encoding.UTF8));
                var root = document.RootElement;
                if (root.ValueKind != JsonValueKind.Object)
                {
                    return;
                }
                var buvid = BiliWebCommon.GetString(root, "buvid");
                if (buvid.Length > 0)
                {
                    _buvid = buvid;
                }
                var cookies = BiliWebCommon.GetObject(root, "cookies");
                if (cookies.ValueKind == JsonValueKind.Object)
                {
                    foreach (var property in cookies.EnumerateObject())
                    {
                        _cookies[property.Name] = BiliWebCommon.ElementToString(property.Value);
                    }
                }
                var user = BiliWebCommon.GetObject(root, "user");
                if (user.ValueKind == JsonValueKind.Object)
                {
                    var loaded = new Dictionary<string, string>(StringComparer.Ordinal);
                    foreach (var property in user.EnumerateObject())
                    {
                        loaded[property.Name] = BiliWebCommon.ElementToString(property.Value);
                    }
                    var uid = loaded.GetValueOrDefault("user_id", "");
                    if (uid.Length == 0)
                    {
                        uid = loaded.GetValueOrDefault("mid", "");
                    }
                    if (uid.Length > 0)
                    {
                        _user = BuildUser(
                            uid,
                            loaded.GetValueOrDefault("nickname", "B站用户"),
                            loaded.GetValueOrDefault("avatar_url", ""));
                    }
                }
            }
            catch
            {
            }
        }
    }

    private void SaveLocked()
    {
        try
        {
            Directory.CreateDirectory(Path.GetDirectoryName(_sessionPath)!);
            var payload = new Dictionary<string, object?>
            {
                ["cookies"] = new Dictionary<string, string>(_cookies, StringComparer.Ordinal),
                ["user"] = _user is null ? null : new Dictionary<string, string>(_user, StringComparer.Ordinal),
                ["buvid"] = _buvid
            };
            var temporary = _sessionPath + ".tmp";
            File.WriteAllText(
                temporary,
                JsonSerializer.Serialize(payload, SessionJsonOptions),
                new UTF8Encoding(encoderShouldEmitUTF8Identifier: false));
            File.Move(temporary, _sessionPath, overwrite: true);
        }
        catch
        {
        }
    }

    private Dictionary<string, string> ExtractCookieInfo(JsonElement data)
    {
        var result = new Dictionary<string, string>(StringComparer.Ordinal);
        var cookieInfo = BiliWebCommon.GetObject(data, "cookie_info");
        var cookies = BiliWebCommon.GetArray(cookieInfo, "cookies");
        if (cookies.ValueKind == JsonValueKind.Array)
        {
            foreach (var item in cookies.EnumerateArray())
            {
                var name = BiliWebCommon.GetString(item, "name");
                if (name.Length > 0)
                {
                    result[name] = BiliWebCommon.GetString(item, "value");
                }
            }
        }
        return result;
    }

    private void MergeSetCookies(HttpResponseMessage response)
    {
        if (!response.Headers.TryGetValues("Set-Cookie", out var values))
        {
            return;
        }
        lock (_lock)
        {
            foreach (var header in values)
            {
                var first = header.Split(';', 2)[0];
                var separator = first.IndexOf('=');
                if (separator <= 0)
                {
                    continue;
                }
                var name = first[..separator].Trim();
                var value = first[(separator + 1)..].Trim();
                if (name.Length > 0)
                {
                    _cookies[name] = value;
                }
            }
        }
    }

    private Dictionary<string, string> WebHeaders(string referer = BiliWebCommon.Referer)
    {
        var headers = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase)
        {
            ["User-Agent"] = BiliWebCommon.UserAgentWeb,
            ["Referer"] = referer
        };
        var cookie = CookieHeader();
        if (cookie.Length > 0)
        {
            headers["Cookie"] = cookie;
        }
        return headers;
    }

    private string CookieHeader()
    {
        lock (_lock)
        {
            return string.Join("; ", _cookies.Select(pair => $"{pair.Key}={pair.Value}"));
        }
    }

    private string GetBuvidSnapshot()
    {
        lock (_lock)
        {
            return _buvid;
        }
    }

    private Dictionary<string, string>? FallbackUser()
    {
        var uid = GetCookies().GetValueOrDefault("DedeUserID", "");
        return uid.Length > 0 ? BuildUser(uid, "B站用户", "") : null;
    }

    private static Dictionary<string, string> BuildUser(string mid, string nickname, string avatarUrl)
    {
        return new Dictionary<string, string>(StringComparer.Ordinal)
        {
            ["user_id"] = mid,
            ["nickname"] = nickname,
            ["avatar_url"] = avatarUrl
        };
    }

    private static void NormalizeUser(Dictionary<string, string> user, string uid)
    {
        var userId = user.GetValueOrDefault("user_id", "");
        if (string.IsNullOrWhiteSpace(userId))
        {
            userId = uid;
        }
        var normalized = BuildUser(
            userId,
            user.GetValueOrDefault("nickname", "B站用户"),
            user.GetValueOrDefault("avatar_url", ""));
        user.Clear();
        foreach (var pair in normalized)
        {
            user[pair.Key] = pair.Value;
        }
    }

    private static Dictionary<string, object?> StatusResult(string status, string message)
    {
        return new Dictionary<string, object?>(StringComparer.Ordinal)
        {
            ["status"] = status,
            ["message"] = message
        };
    }

    private static string FirstMessage(JsonElement root, string fallback)
    {
        var message = BiliWebCommon.GetString(root, "message");
        if (message.Length == 0)
        {
            message = BiliWebCommon.GetString(root, "msg");
        }
        return message.Length > 0 ? message : fallback;
    }

    private static JsonDocument ParseJsonResponse(HttpResponseMessage response, string action)
    {
        var body = response.Content.ReadAsStringAsync().GetAwaiter().GetResult();
        try
        {
            var document = JsonDocument.Parse(body);
            if (document.RootElement.ValueKind != JsonValueKind.Object)
            {
                document.Dispose();
                throw new InvalidOperationException("B 站接口返回格式异常");
            }
            return document;
        }
        catch (JsonException exception)
        {
            var snippet = body.Length > 120 ? body[..120] : body;
            throw new InvalidOperationException(
                $"{action}失败：B 站接口返回非 JSON 响应（HTTP {(int)response.StatusCode}）：{snippet}",
                exception);
        }
    }

    private static void ApplyHeaders(HttpRequestMessage request, Dictionary<string, string> headers)
    {
        foreach (var pair in headers)
        {
            request.Headers.TryAddWithoutValidation(pair.Key, pair.Value);
        }
    }
}
