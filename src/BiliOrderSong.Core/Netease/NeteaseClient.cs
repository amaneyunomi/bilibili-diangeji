using System.Globalization;
using System.Net;
using System.Net.Http.Headers;
using System.Numerics;
using System.Security.Cryptography;
using System.Text;
using System.Text.Encodings.Web;
using System.Text.Json;
using System.Text.RegularExpressions;
using BiliOrderSong.Core.Config;
using BiliOrderSong.Core.Crypto;
using BiliOrderSong.Core.Models;

namespace BiliOrderSong.Core.Netease;

public sealed class NeteaseException : Exception
{
    public int? Code { get; }

    public NeteaseException(string message, int? code = null, Exception? innerException = null)
        : base(message, innerException)
    {
        Code = code;
    }
}

public sealed class NeteaseClient : INeteaseClient, IDisposable
{
    private const string BrowserUserAgent =
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) " +
        "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Safari/605.1.15";

    private const string EapiUserAgent =
        "Mozilla/5.0 (Windows NT 10.0; WOW64) AppleWebKit/537.36 " +
        "(KHTML, like Gecko) Safari/537.36 Chrome/91.0.4472.164 " +
        "NeteaseMusicDesktop/3.1.17.204416";

    private static readonly Regex DeviceIdRegex = new(
        @"^[0-9A-F]{52}$",
        RegexOptions.Compiled | RegexOptions.CultureInvariant);

    private static readonly Regex MaxAgeRegex = new(
        @";\s*max-age=(-?\d+)",
        RegexOptions.Compiled | RegexOptions.IgnoreCase | RegexOptions.CultureInvariant);

    private static readonly Regex ExpiredEpochRegex = new(
        @";\s*expires=\s*thu,\s*01\s+jan\s+1970",
        RegexOptions.Compiled | RegexOptions.IgnoreCase | RegexOptions.CultureInvariant);

    private static readonly Regex CombinedSetCookieSplitRegex = new(
        @",(?=\s*[^;,\s]+=)",
        RegexOptions.Compiled | RegexOptions.CultureInvariant);

    private static readonly JsonSerializerOptions SessionJsonOptions = new()
    {
        WriteIndented = true,
        Encoder = JavaScriptEncoder.UnsafeRelaxedJsonEscaping,
    };

    private static readonly HashSet<string> CookieAttributeNames = new(
        new[] { "path", "domain", "expires", "max-age", "samesite", "secure", "httponly" },
        StringComparer.OrdinalIgnoreCase);

    private readonly ConfigStore _store;
    private readonly object _lock = new();
    private readonly HttpClient _http;
    private readonly Dictionary<string, string> _cookies = new(StringComparer.Ordinal);
    private readonly Dictionary<string, QrStatusResult> _qrSuccess = new(StringComparer.Ordinal);
    private string _deviceId = "";
    private NeteaseAccount? _account;

    public NeteaseClient(ConfigStore store, HttpMessageHandler? handler = null)
    {
        _store = store ?? throw new ArgumentNullException(nameof(store));
        if (handler is null)
        {
            _http = new HttpClient(CreateDefaultHandler(), disposeHandler: true);
        }
        else
        {
            if (handler is HttpClientHandler clientHandler)
            {
                try
                {
                    clientHandler.UseCookies = false;
                }
                catch (InvalidOperationException)
                {
                }
            }
            _http = new HttpClient(handler, disposeHandler: false);
        }
        _http.Timeout = Timeout.InfiniteTimeSpan;

        lock (_lock)
        {
            var loaded = LoadSession();
            if (!DeviceIdRegex.IsMatch(_deviceId))
            {
                _deviceId = NewDeviceId();
                loaded = false;
            }
            if (!loaded) SaveSession();
        }
    }

    private string SessionPath => Path.Combine(_store.DataDir, "netease_session.json");

    private static HttpClientHandler CreateDefaultHandler()
    {
        var handler = new HttpClientHandler
        {
            UseCookies = false,
            AllowAutoRedirect = true,
            AutomaticDecompression = DecompressionMethods.All,
        };
        var configuredProxy = Environment.GetEnvironmentVariable("BILI_ORDER_NETEASE_PROXY")
                              ?? Environment.GetEnvironmentVariable("BILI_ORDER_PROXY");
        if (!string.IsNullOrWhiteSpace(configuredProxy))
        {
            var value = configuredProxy.Trim();
            if (value.Equals("direct", StringComparison.OrdinalIgnoreCase)
                || value.Equals("none", StringComparison.OrdinalIgnoreCase)
                || value.Equals("off", StringComparison.OrdinalIgnoreCase)
                || value == "0")
            {
                handler.UseProxy = false;
            }
            else
            {
                handler.Proxy = new WebProxy(value);
                handler.UseProxy = true;
            }
        }
        return handler;
    }

    public void Dispose()
    {
        _http.Dispose();
    }

    private static string NewDeviceId() => Convert.ToHexString(RandomNumberGenerator.GetBytes(26));

    private bool LoadSession()
    {
        try
        {
            var path = SessionPath;
            if (!File.Exists(path)) return false;
            var raw = File.ReadAllText(path);
            using var document = JsonDocument.Parse(raw);
            var root = document.RootElement;
            if (root.ValueKind != JsonValueKind.Object) return false;

            if (root.TryGetProperty("cookies", out var cookiesElement)
                && cookiesElement.ValueKind == JsonValueKind.Object)
            {
                _cookies.Clear();
                foreach (var property in cookiesElement.EnumerateObject())
                {
                    if (property.Value.ValueKind == JsonValueKind.Null) continue;
                    if (property.Name.Length == 0) continue;
                    _cookies[property.Name] = JsonValueToPythonString(property.Value);
                }
            }
            else
            {
                var properties = root.EnumerateObject().ToList();
                if (properties.Count > 0
                    && properties.All(property => property.Value.ValueKind == JsonValueKind.String))
                {
                    _cookies.Clear();
                    foreach (var property in properties)
                    {
                        if (property.Name.Length == 0) continue;
                        _cookies[property.Name] = property.Value.GetString() ?? "";
                    }
                }
            }

            JsonElement? device = null;
            if (root.TryGetProperty("deviceId", out var devicePrimary) && IsTruthy(devicePrimary))
            {
                device = devicePrimary;
            }
            else if (root.TryGetProperty("device_id", out var deviceFallback) && IsTruthy(deviceFallback))
            {
                device = deviceFallback;
            }
            if (device is { ValueKind: JsonValueKind.String } deviceString)
            {
                _deviceId = (deviceString.GetString() ?? "").Trim().ToUpperInvariant();
            }
            return true;
        }
        catch (Exception exception) when (
            exception is IOException
            or UnauthorizedAccessException
            or JsonException
            or NotSupportedException)
        {
            return false;
        }
    }

    private void SaveSession()
    {
        lock (_lock)
        {
            var payload = new Dictionary<string, object?>
            {
                ["cookies"] = new Dictionary<string, string>(_cookies),
                ["deviceId"] = _deviceId,
            };
            string? temporaryPath = null;
            try
            {
                var path = SessionPath;
                var directory = Path.GetDirectoryName(path);
                if (!string.IsNullOrEmpty(directory)) Directory.CreateDirectory(directory);
                temporaryPath = $"{path}.{Environment.ProcessId}.{Environment.CurrentManagedThreadId}.{Guid.NewGuid():N}.tmp";
                var json = JsonSerializer.Serialize(payload, SessionJsonOptions);
                File.WriteAllText(temporaryPath, json, new UTF8Encoding(false));
                File.Move(temporaryPath, path, overwrite: true);
            }
            catch (Exception exception) when (
                exception is IOException
                or UnauthorizedAccessException
                or NotSupportedException)
            {
                if (temporaryPath is not null)
                {
                    try
                    {
                        if (File.Exists(temporaryPath)) File.Delete(temporaryPath);
                    }
                    catch
                    {
                    }
                }
            }
        }
    }

    private string CookieHeader()
    {
        return string.Join("; ", _cookies.Select(entry => $"{entry.Key}={entry.Value}"));
    }

    private bool MergeCookiePair(string name, string? value, bool expired = false)
    {
        name = (name ?? "").Trim();
        if (name.Length == 0) return false;
        if (expired || value is null || value.Length == 0)
        {
            return _cookies.Remove(name);
        }
        var text = value.Trim();
        if (text.Length >= 2 && text[0] == '"' && text[^1] == '"')
        {
            text = text[1..^1];
        }
        if (_cookies.TryGetValue(name, out var existing) && existing == text) return false;
        _cookies[name] = text;
        return true;
    }

    private static List<string> ExtractSetCookieLines(HttpResponseMessage response)
    {
        var rawLines = new List<string>();
        void Collect(HttpHeaders headers)
        {
            try
            {
                if (headers.TryGetValues("Set-Cookie", out var values))
                {
                    rawLines.AddRange(values);
                }
            }
            catch
            {
            }
        }
        Collect(response.Headers);
        if (response.Content is not null) Collect(response.Content.Headers);

        var lines = new List<string>();
        var seen = new HashSet<string>(StringComparer.Ordinal);
        foreach (var raw in rawLines)
        {
            if (string.IsNullOrEmpty(raw)) continue;
            foreach (var part in CombinedSetCookieSplitRegex.Split(raw))
            {
                var line = part.Trim();
                if (line.Length == 0) continue;
                if (seen.Add(line)) lines.Add(line);
            }
        }
        return lines;
    }

    private bool MergeResponseCookies(HttpResponseMessage response)
    {
        var changed = false;
        foreach (var line in ExtractSetCookieLines(response))
        {
            var first = line.Split(';', 2)[0];
            var equalsIndex = first.IndexOf('=');
            if (equalsIndex < 0) continue;
            var name = first[..equalsIndex];
            var value = first[(equalsIndex + 1)..];
            var expired = false;
            var maxAge = MaxAgeRegex.Match(line);
            if (maxAge.Success
                && long.TryParse(
                    maxAge.Groups[1].Value,
                    NumberStyles.AllowLeadingSign,
                    CultureInfo.InvariantCulture,
                    out var maxAgeValue)
                && maxAgeValue <= 0)
            {
                expired = true;
            }
            if (!expired && ExpiredEpochRegex.IsMatch(line)) expired = true;
            changed |= MergeCookiePair(name, value, expired);
        }
        if (changed) SaveSession();
        return changed;
    }

    private bool MergeCookieString(string cookieText)
    {
        var changed = false;
        foreach (var rawPart in cookieText.Split(';'))
        {
            var part = rawPart.Trim();
            if (part.Length == 0) continue;
            var equalsIndex = part.IndexOf('=');
            if (equalsIndex < 0) continue;
            var name = part[..equalsIndex].Trim();
            var value = part[(equalsIndex + 1)..];
            if (CookieAttributeNames.Contains(name)) continue;
            changed |= MergeCookiePair(name, value);
        }
        return changed;
    }

    private bool MergeCookiePayload(JsonElement data)
    {
        if (data.ValueKind != JsonValueKind.Object) return false;
        var candidates = new List<JsonElement>();
        AddCookieCandidates(candidates, data);
        if (data.TryGetProperty("data", out var nested) && nested.ValueKind == JsonValueKind.Object)
        {
            AddCookieCandidates(candidates, nested);
        }
        var changed = false;
        foreach (var candidate in candidates)
        {
            if (candidate.ValueKind == JsonValueKind.String)
            {
                var text = candidate.GetString() ?? "";
                if (!string.IsNullOrWhiteSpace(text))
                {
                    changed |= MergeCookieString(text);
                }
            }
            else if (candidate.ValueKind == JsonValueKind.Object)
            {
                foreach (var property in candidate.EnumerateObject())
                {
                    var value = property.Value.ValueKind == JsonValueKind.Null
                        ? null
                        : JsonValueToPythonString(property.Value);
                    changed |= MergeCookiePair(property.Name, value);
                }
            }
        }
        return changed;
    }

    private static void AddCookieCandidates(List<JsonElement> candidates, JsonElement source)
    {
        if (source.TryGetProperty("cookie", out var cookie)) candidates.Add(cookie);
        if (source.TryGetProperty("cookies", out var cookies)) candidates.Add(cookies);
    }

    private bool PlayReportAllowed()
    {
        try
        {
            return _store.Config.NeteaseScrobble;
        }
        catch
        {
            return false;
        }
    }

    private static bool IsPlayLogEndpoint(string url)
    {
        var lower = (url ?? "").ToLowerInvariant();
        return lower.Contains("/clientlog/")
               || lower.Contains("clientlog3.music.163.com")
               || lower.Contains("/weblog");
    }

    private readonly record struct RawResponse(int StatusCode, string Text);

    private RawResponse SendRequest(
        HttpMethod method,
        string url,
        Dictionary<string, string>? headers = null,
        byte[]? body = null,
        string? contentType = null,
        int timeoutSeconds = 10)
    {
        if (IsPlayLogEndpoint(url) && !PlayReportAllowed())
        {
            throw new NeteaseException("已开启「不上传播放记录」，已拦截向网易云上传听歌日志");
        }
        try
        {
            using var request = new HttpRequestMessage(method, url);
            if (headers is not null)
            {
                foreach (var header in headers)
                {
                    if (header.Key.Equals("Content-Type", StringComparison.OrdinalIgnoreCase))
                    {
                        contentType ??= header.Value;
                        continue;
                    }
                    request.Headers.TryAddWithoutValidation(header.Key, header.Value);
                }
            }
            if (body is not null)
            {
                var content = new ByteArrayContent(body);
                if (!string.IsNullOrEmpty(contentType))
                {
                    content.Headers.TryAddWithoutValidation("Content-Type", contentType);
                }
                request.Content = content;
            }
            using var cancellation = new CancellationTokenSource(TimeSpan.FromSeconds(timeoutSeconds));
            using var response = _http.SendAsync(
                    request,
                    HttpCompletionOption.ResponseContentRead,
                    cancellation.Token)
                .ConfigureAwait(false)
                .GetAwaiter()
                .GetResult();
            MergeResponseCookies(response);
            var bytes = response.Content.ReadAsByteArrayAsync(cancellation.Token)
                .ConfigureAwait(false)
                .GetAwaiter()
                .GetResult();
            var encoding = Encoding.UTF8;
            var charset = response.Content.Headers.ContentType?.CharSet?.Trim().Trim('"');
            if (!string.IsNullOrWhiteSpace(charset))
            {
                try
                {
                    encoding = Encoding.GetEncoding(charset);
                }
                catch
                {
                    encoding = Encoding.UTF8;
                }
            }
            return new RawResponse((int)response.StatusCode, encoding.GetString(bytes));
        }
        catch (NeteaseException)
        {
            throw;
        }
        catch (Exception exception) when (
            exception is HttpRequestException
            or TaskCanceledException
            or OperationCanceledException
            or IOException)
        {
            throw new NeteaseException($"网络请求失败: {exception.Message}", innerException: exception);
        }
    }

    private static JsonElement DecodeResponse(string text)
    {
        if (string.IsNullOrWhiteSpace(text))
        {
            throw new NeteaseException("网易云响应解析失败: 响应为空");
        }
        try
        {
            using var document = JsonDocument.Parse(text);
            return document.RootElement.Clone();
        }
        catch (JsonException exception)
        {
            throw new NeteaseException($"网易云响应解析失败: {exception.Message}", innerException: exception);
        }
    }

    private static string ExtractMessage(JsonElement data)
    {
        if (data.ValueKind != JsonValueKind.Object) return "";
        foreach (var key in new[] { "message", "msg", "error" })
        {
            if (data.TryGetProperty(key, out var value) && IsTruthy(value))
            {
                return ElementToPythonString(value).Trim();
            }
        }
        return "";
    }

    private static int? AsIntOrNull(JsonElement element)
    {
        switch (element.ValueKind)
        {
            case JsonValueKind.Null:
            case JsonValueKind.Undefined:
            case JsonValueKind.True:
            case JsonValueKind.False:
                return null;
            case JsonValueKind.String:
                var text = (element.GetString() ?? "").Trim();
                return int.TryParse(text, NumberStyles.AllowLeadingSign, CultureInfo.InvariantCulture, out var parsed)
                    ? parsed
                    : null;
            case JsonValueKind.Number:
                var raw = element.GetRawText().Trim();
                return int.TryParse(raw, NumberStyles.AllowLeadingSign, CultureInfo.InvariantCulture, out var number)
                    ? number
                    : null;
            default:
                return null;
        }
    }

    private static void CheckCode(JsonElement data, string path, params int[] allowed)
    {
        if (data.ValueKind != JsonValueKind.Object || !data.TryGetProperty("code", out var codeElement))
        {
            return;
        }
        var code = AsIntOrNull(codeElement);
        if (code is null) return;
        if (allowed.Contains(code.Value)) return;
        var message = ExtractMessage(data);
        if (string.IsNullOrEmpty(message)) message = "请求失败";
        throw new NeteaseException($"网易云接口 {path} 失败: {message} ({code})", code);
    }

    private JsonElement RequestJson(
        HttpMethod method,
        string url,
        Dictionary<string, string>? headers,
        byte[]? body,
        string? contentType,
        string path,
        int[] allowed,
        int timeoutSeconds = 10)
    {
        var raw = SendRequest(method, url, headers, body, contentType, timeoutSeconds);
        JsonElement data;
        try
        {
            data = DecodeResponse(raw.Text);
        }
        catch (NeteaseException)
        {
            if (raw.StatusCode >= 400)
            {
                throw new NeteaseException($"HTTP 请求失败 ({raw.StatusCode})", raw.StatusCode);
            }
            throw;
        }
        if (raw.StatusCode >= 400)
        {
            int? code = data.ValueKind == JsonValueKind.Object && data.TryGetProperty("code", out var codeElement)
                ? AsIntOrNull(codeElement)
                : null;
            var message = ExtractMessage(data);
            var detail = message.Length > 0 ? $": {message}" : "";
            throw new NeteaseException($"HTTP 请求失败 ({raw.StatusCode}){detail}", code ?? raw.StatusCode);
        }
        if (data.ValueKind != JsonValueKind.Object)
        {
            throw new NeteaseException("网易云接口返回了非 JSON 对象");
        }
        CheckCode(data, path, allowed);
        return data;
    }

    private Dictionary<string, object?> BuildEapiHeader()
    {
        var nowMs = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds();
        var header = new Dictionary<string, object?>
        {
            ["osver"] = "Microsoft-Windows-10-Professional-build-19045-64bit",
            ["deviceId"] = _deviceId,
            ["os"] = "pc",
            ["appver"] = "3.1.17.204416",
            ["versioncode"] = "140",
            ["mobilename"] = "",
            ["buildver"] = (nowMs / 1000).ToString(CultureInfo.InvariantCulture),
            ["resolution"] = "1920x1080",
            ["channel"] = "netease",
            ["requestId"] = $"{nowMs}_{RandomNumberGenerator.GetInt32(1000):D4}",
            ["__csrf"] = _cookies.TryGetValue("__csrf", out var csrf) ? csrf : "",
        };
        foreach (var key in new[] { "MUSIC_U", "MUSIC_A", "NMTID" })
        {
            if (_cookies.TryGetValue(key, out var value) && !string.IsNullOrEmpty(value))
            {
                header[key] = value;
            }
        }
        return header;
    }

    private JsonElement Eapi(
        string path,
        Dictionary<string, object?>? data = null,
        int[]? allowed = null)
    {
        lock (_lock)
        {
            var header = BuildEapiHeader();
            var parameters = NeteaseCrypto.EapiEncrypt(path, data, header);
            var url = NeteaseCrypto.EapiBase + ReplaceFirstApiSegment(path, "eapi");
            var cookieHeader = string.Join(
                "; ",
                header.Select(entry =>
                    $"{PercentEncode(entry.Key, spaceAsPlus: false)}={PercentEncode(ToPythonString(entry.Value), spaceAsPlus: false)}"));
            var headers = new Dictionary<string, string>
            {
                ["User-Agent"] = EapiUserAgent,
                ["Cookie"] = cookieHeader,
            };
            var body = EncodeForm(new[]
            {
                new KeyValuePair<string, object?>("params", parameters),
            });
            return RequestJson(
                HttpMethod.Post,
                url,
                headers,
                body,
                "application/x-www-form-urlencoded",
                path,
                allowed ?? new[] { 200 });
        }
    }

    private JsonElement Weapi(
        string path,
        Dictionary<string, object?>? data = null,
        int[]? allowed = null)
    {
        lock (_lock)
        {
            var csrf = _cookies.TryGetValue("__csrf", out var csrfValue) ? csrfValue : "";
            var payload = new List<KeyValuePair<string, object?>>();
            if (data is not null) payload.AddRange(data);
            SetOrAdd(payload, "csrf_token", csrf);
            var encoded = NeteaseCrypto.WeapiEncrypt(payload);
            var url = NeteaseCrypto.Site
                      + ReplaceFirstApiSegment(path, "weapi")
                      + $"?csrf_token={PercentEncode(csrf, spaceAsPlus: false)}";
            var headers = new Dictionary<string, string>
            {
                ["User-Agent"] = BrowserUserAgent,
                ["Origin"] = NeteaseCrypto.Site,
                ["Referer"] = NeteaseCrypto.Site + "/",
                ["Accept"] = "*/*",
                ["Accept-Language"] = "en-US,en;q=0.5",
            };
            var cookieHeader = CookieHeader();
            if (cookieHeader.Length > 0) headers["Cookie"] = cookieHeader;
            var body = EncodeForm(new[]
            {
                new KeyValuePair<string, object?>("params", encoded["params"]),
                new KeyValuePair<string, object?>("encSecKey", encoded["encSecKey"]),
            });
            return RequestJson(
                HttpMethod.Post,
                url,
                headers,
                body,
                "application/x-www-form-urlencoded",
                path,
                allowed ?? new[] { 200 });
        }
    }

    private JsonElement Web(
        string path,
        Dictionary<string, object?>? data = null,
        string method = "GET",
        int[]? allowed = null)
    {
        lock (_lock)
        {
            var upperMethod = (method ?? "GET").ToUpperInvariant();
            var headers = new Dictionary<string, string>
            {
                ["User-Agent"] = BrowserUserAgent,
                ["Referer"] = NeteaseCrypto.Site + "/",
            };
            var cookieHeader = CookieHeader();
            if (cookieHeader.Length > 0) headers["Cookie"] = cookieHeader;
            var url = path.StartsWith("http", StringComparison.OrdinalIgnoreCase)
                ? path
                : NeteaseCrypto.Site + path;
            byte[]? body = null;
            string? contentType = null;
            if (upperMethod == "GET")
            {
                if (data is not null && data.Count > 0)
                {
                    var query = EncodeForm(data.Select(entry =>
                        new KeyValuePair<string, object?>(entry.Key, entry.Value))).ToArray();
                    url += "?" + Encoding.ASCII.GetString(query);
                }
            }
            else
            {
                contentType = "application/x-www-form-urlencoded";
                body = data is null || data.Count == 0
                    ? Array.Empty<byte>()
                    : EncodeForm(data.Select(entry =>
                        new KeyValuePair<string, object?>(entry.Key, entry.Value))).ToArray();
            }
            return RequestJson(
                new HttpMethod(upperMethod),
                url,
                headers,
                body,
                contentType,
                path,
                allowed ?? new[] { 200 });
        }
    }

    private static string ReplaceFirstApiSegment(string path, string segment)
    {
        const string marker = "/api/";
        var index = path.IndexOf(marker, StringComparison.Ordinal);
        if (index < 0) return path;
        return path[..index] + $"/{segment}/" + path[(index + marker.Length)..];
    }

    private static void SetOrAdd(List<KeyValuePair<string, object?>> items, string key, object? value)
    {
        for (var index = 0; index < items.Count; index++)
        {
            if (items[index].Key == key)
            {
                items[index] = new KeyValuePair<string, object?>(key, value);
                return;
            }
        }
        items.Add(new KeyValuePair<string, object?>(key, value));
    }

    private static byte[] EncodeForm(IEnumerable<KeyValuePair<string, object?>> pairs)
    {
        var builder = new StringBuilder();
        var first = true;
        foreach (var entry in pairs)
        {
            if (entry.Value is null) continue;
            if (!first) builder.Append('&');
            first = false;
            builder.Append(PercentEncode(entry.Key, spaceAsPlus: true));
            builder.Append('=');
            builder.Append(PercentEncode(ToPythonString(entry.Value), spaceAsPlus: true));
        }
        return Encoding.ASCII.GetBytes(builder.ToString());
    }

    private static string PercentEncode(string? text, bool spaceAsPlus)
    {
        var bytes = Encoding.UTF8.GetBytes(text ?? "");
        var builder = new StringBuilder(bytes.Length * 3);
        foreach (var value in bytes)
        {
            if ((value >= 'a' && value <= 'z')
                || (value >= 'A' && value <= 'Z')
                || (value >= '0' && value <= '9')
                || value is (byte)'-' or (byte)'_' or (byte)'.' or (byte)'~')
            {
                builder.Append((char)value);
            }
            else if (value == ' ' && spaceAsPlus)
            {
                builder.Append('+');
            }
            else
            {
                builder.Append('%');
                builder.Append(value.ToString("X2", CultureInfo.InvariantCulture));
            }
        }
        return builder.ToString();
    }

    private static bool IsTruthy(JsonElement element)
    {
        switch (element.ValueKind)
        {
            case JsonValueKind.Null:
            case JsonValueKind.Undefined:
            case JsonValueKind.False:
                return false;
            case JsonValueKind.True:
                return true;
            case JsonValueKind.String:
                return (element.GetString() ?? "").Length > 0;
            case JsonValueKind.Number:
                if (element.TryGetDouble(out var number)) return number != 0;
                return element.GetRawText().Trim('0', '.', '-', '+').Length > 0;
            case JsonValueKind.Array:
                return element.GetArrayLength() > 0;
            case JsonValueKind.Object:
                return element.EnumerateObject().Any();
            default:
                return false;
        }
    }

    private static string ElementToPythonString(JsonElement element)
    {
        return element.ValueKind switch
        {
            JsonValueKind.String => element.GetString() ?? "",
            JsonValueKind.Number => element.GetRawText(),
            JsonValueKind.True => "True",
            JsonValueKind.False => "False",
            JsonValueKind.Null => "None",
            JsonValueKind.Undefined => "",
            _ => element.GetRawText(),
        };
    }

    private static string JsonValueToPythonString(JsonElement element)
    {
        return element.ValueKind == JsonValueKind.String
            ? element.GetString() ?? ""
            : ElementToPythonString(element);
    }

    private static string ToPythonString(object? value)
    {
        return value switch
        {
            null => "None",
            bool boolean => boolean ? "True" : "False",
            string text => text,
            IFormattable formattable => formattable.ToString(null, CultureInfo.InvariantCulture) ?? "",
            _ => value.ToString() ?? "",
        };
    }

    private static string TruthyString(JsonElement source, params string[] names)
    {
        if (source.ValueKind != JsonValueKind.Object) return "";
        foreach (var name in names)
        {
            if (source.TryGetProperty(name, out var element) && IsTruthy(element))
            {
                return ElementToPythonString(element);
            }
        }
        return "";
    }

    private static string? ElementIdOrNull(JsonElement element)
    {
        if (element.ValueKind is JsonValueKind.Null or JsonValueKind.Undefined) return null;
        var text = ElementToPythonString(element).Trim();
        return text.Length == 0 ? null : text;
    }

    public string GetQrKey()
    {
        lock (_lock)
        {
            NeteaseException? lastError = null;
            try
            {
                var data = Eapi(
                    "/api/login/qrcode/unikey",
                    new Dictionary<string, object?> { ["type"] = 3 },
                    new[] { 200 });
                var key = ExtractUnikey(data);
                if (key.Length > 0) return key;
                lastError = new NeteaseException("网易云未返回二维码 unikey");
            }
            catch (NeteaseException exception)
            {
                lastError = exception;
            }

            try
            {
                var data = Weapi(
                    "/api/login/qrcode/unikey",
                    new Dictionary<string, object?> { ["type"] = 3 },
                    new[] { 200 });
                var key = ExtractUnikey(data);
                if (key.Length > 0) return key;
                lastError = new NeteaseException("网易云未返回二维码 unikey", lastError?.Code);
            }
            catch (NeteaseException exception)
            {
                lastError = exception;
            }

            throw new NeteaseException(
                $"获取网易云登录二维码失败: {lastError?.Message}",
                lastError?.Code,
                lastError);
        }
    }

    private static string ExtractUnikey(JsonElement data)
    {
        var direct = TruthyString(data, "unikey", "key");
        if (direct.Length > 0) return direct.Trim();
        if (data.ValueKind == JsonValueKind.Object
            && data.TryGetProperty("data", out var nested)
            && nested.ValueKind == JsonValueKind.Object)
        {
            var nestedKey = TruthyString(nested, "unikey", "key");
            if (nestedKey.Length > 0) return nestedKey.Trim();
        }
        return "";
    }

    public string GetQrUrl(string key)
    {
        return $"{NeteaseCrypto.Site}/login?codekey={PercentEncode(key ?? "", spaceAsPlus: false)}";
    }

    public QrStatusResult CheckQrLogin(string key)
    {
        key = (key ?? "").Trim();
        if (key.Length == 0) throw new NeteaseException("二维码 key 不能为空");
        lock (_lock)
        {
            if (_qrSuccess.TryGetValue(key, out var cached))
            {
                if (_cookies.TryGetValue("MUSIC_U", out var musicU) && !string.IsNullOrEmpty(musicU)
                    || _cookies.TryGetValue("MUSIC_A", out var musicA) && !string.IsNullOrEmpty(musicA))
                {
                    return CloneResult(cached);
                }
                _qrSuccess.Remove(key);
            }

            var data = Eapi(
                "/api/login/qrcode/client/login",
                new Dictionary<string, object?> { ["key"] = key, ["type"] = 3 },
                new[] { 800, 801, 802, 803 });
            int? code = data.TryGetProperty("code", out var codeElement) ? AsIntOrNull(codeElement) : null;
            if (code == 801) return new QrStatusResult { Status = "waiting" };
            if (code == 802)
            {
                return new QrStatusResult
                {
                    Status = "scanned",
                    Nickname = TruthyString(data, "nickname", "uname"),
                    AvatarUrl = TruthyString(data, "avatarUrl", "avatar"),
                };
            }
            if (code == 800) return new QrStatusResult { Status = "expired" };
            if (code == 803)
            {
                if (MergeCookiePayload(data)) SaveSession();
                var user = ExtractQrUser(data);
                if (user.UserId.Length == 0 || user.Nickname.Length == 0)
                {
                    NeteaseAccount? account = null;
                    try
                    {
                        account = GetAccount();
                    }
                    catch
                    {
                        account = null;
                    }
                    if (account is not null)
                    {
                        user = new NeteaseAccount
                        {
                            UserId = account.UserId.Length > 0 ? account.UserId : user.UserId,
                            Nickname = account.Nickname.Length > 0 ? account.Nickname : user.Nickname,
                            AvatarUrl = account.AvatarUrl.Length > 0 ? account.AvatarUrl : user.AvatarUrl,
                        };
                    }
                }
                var result = new QrStatusResult
                {
                    Status = "success",
                    Nickname = user.Nickname,
                    AvatarUrl = user.AvatarUrl,
                    User = user,
                    Cookie = CookieHeader(),
                };
                _qrSuccess[key] = CloneResult(result);
                while (_qrSuccess.Count > 8)
                {
                    _qrSuccess.Remove(_qrSuccess.Keys.First());
                }
                return result;
            }
            throw new NeteaseException($"网易云扫码登录返回了未知状态: {code}", code);
        }
    }

    private static QrStatusResult CloneResult(QrStatusResult source)
    {
        return new QrStatusResult
        {
            Status = source.Status,
            Nickname = source.Nickname,
            AvatarUrl = source.AvatarUrl,
            Cookie = source.Cookie,
            User = source.User is null
                ? null
                : new NeteaseAccount
                {
                    UserId = source.User.UserId,
                    Nickname = source.User.Nickname,
                    AvatarUrl = source.User.AvatarUrl,
                },
        };
    }

    private static NeteaseAccount ExtractQrUser(JsonElement data)
    {
        var merged = new Dictionary<string, JsonElement>(StringComparer.Ordinal);
        void MergeObject(JsonElement source)
        {
            if (source.ValueKind != JsonValueKind.Object) return;
            foreach (var property in source.EnumerateObject())
            {
                merged[property.Name] = property.Value;
            }
        }

        if (data.ValueKind == JsonValueKind.Object && data.TryGetProperty("data", out var nested))
        {
            MergeObject(nested);
        }
        MergeObject(data);
        if (merged.TryGetValue("account", out var account)) MergeObject(account);
        if (merged.TryGetValue("profile", out var profile)) MergeObject(profile);
        string First(params string[] names)
        {
            foreach (var name in names)
            {
                if (merged.TryGetValue(name, out var value) && IsTruthy(value))
                {
                    return ElementToPythonString(value);
                }
            }
            return "";
        }
        return new NeteaseAccount
        {
            UserId = First("userId", "user_id", "id"),
            Nickname = First("nickname", "name"),
            AvatarUrl = First("avatarUrl", "avatar_url", "avatar"),
        };
    }

    public NeteaseAccount? GetAccount()
    {
        lock (_lock)
        {
            JsonElement data;
            try
            {
                data = Web("/api/nuser/account/get", new Dictionary<string, object?>(), "GET", new[] { 200 });
            }
            catch (NeteaseException exception)
            {
                if (exception.Code is 301 or 302 or 401)
                {
                    _account = null;
                    return null;
                }
                try
                {
                    data = Web("/api/user/account", new Dictionary<string, object?>(), "POST", new[] { 200 });
                }
                catch (NeteaseException secondException)
                {
                    if (secondException.Code is 301 or 302 or 401)
                    {
                        _account = null;
                        return null;
                    }
                    throw;
                }
            }

            JsonElement? profile = null;
            if (data.TryGetProperty("profile", out var directProfile)
                && directProfile.ValueKind == JsonValueKind.Object)
            {
                profile = directProfile;
            }
            else if (data.TryGetProperty("data", out var nested)
                     && nested.ValueKind == JsonValueKind.Object
                     && nested.TryGetProperty("profile", out var nestedProfile)
                     && nestedProfile.ValueKind == JsonValueKind.Object)
            {
                profile = nestedProfile;
            }
            if (profile is null)
            {
                _account = null;
                return null;
            }

            var userId = TruthyString(profile.Value, "userId", "user_id", "id");
            if (userId.Length == 0)
            {
                _account = null;
                return null;
            }
            var account = new NeteaseAccount
            {
                UserId = userId,
                Nickname = TruthyString(profile.Value, "nickname", "name"),
                AvatarUrl = TruthyString(profile.Value, "avatarUrl", "avatar_url"),
            };
            _account = account;
            return new NeteaseAccount
            {
                UserId = account.UserId,
                Nickname = account.Nickname,
                AvatarUrl = account.AvatarUrl,
            };
        }
    }

    public bool IsLoggedIn()
    {
        lock (_lock)
        {
            var musicU = _cookies.TryGetValue("MUSIC_U", out var valueU) && !string.IsNullOrEmpty(valueU);
            var musicA = _cookies.TryGetValue("MUSIC_A", out var valueA) && !string.IsNullOrEmpty(valueA);
            return musicU || musicA || _account is not null;
        }
    }

    public void Logout()
    {
        lock (_lock)
        {
            _cookies.Clear();
            _account = null;
            _qrSuccess.Clear();
            SaveSession();
        }
    }

    private static double ParseDuration(JsonElement item)
    {
        var hasDt = item.TryGetProperty("dt", out var dtElement)
                    && dtElement.ValueKind != JsonValueKind.Null;
        JsonElement? raw = hasDt ? dtElement : null;
        if (!hasDt && item.TryGetProperty("duration", out var durationElement)
                     && durationElement.ValueKind != JsonValueKind.Null)
        {
            raw = durationElement;
        }
        double value = 0;
        if (raw is not null && IsTruthy(raw.Value))
        {
            if (raw.Value.ValueKind == JsonValueKind.Number)
            {
                if (!raw.Value.TryGetDouble(out value)) value = 0;
            }
            else if (raw.Value.ValueKind == JsonValueKind.String)
            {
                if (!double.TryParse(
                        raw.Value.GetString(),
                        NumberStyles.Float,
                        CultureInfo.InvariantCulture,
                        out value))
                {
                    value = 0;
                }
            }
        }
        if (value <= 0) return 0;
        if (hasDt || value > 10000) return value / 1000.0;
        return value;
    }

    private static SongInfo? ParseSong(JsonElement item)
    {
        if (item.ValueKind != JsonValueKind.Object) return null;
        if (!item.TryGetProperty("id", out var idElement)
            || idElement.ValueKind is JsonValueKind.Null or JsonValueKind.Undefined)
        {
            return null;
        }
        var sid = ElementToPythonString(idElement).Trim();
        if (sid.Length == 0) return null;
        var name = TruthyString(item, "name").Trim();

        JsonElement? artistsRaw = null;
        foreach (var key in new[] { "ar", "artists", "artist" })
        {
            if (item.TryGetProperty(key, out var candidate) && IsTruthy(candidate))
            {
                artistsRaw = candidate;
                break;
            }
        }
        var artistNames = new List<string>();
        if (artistsRaw is not null)
        {
            if (artistsRaw.Value.ValueKind == JsonValueKind.Array)
            {
                foreach (var artistItem in artistsRaw.Value.EnumerateArray())
                {
                    string? artistName = null;
                    if (artistItem.ValueKind == JsonValueKind.Object)
                    {
                        if (artistItem.TryGetProperty("name", out var nameElement) && IsTruthy(nameElement))
                        {
                            artistName = ElementToPythonString(nameElement).Trim();
                        }
                    }
                    else if (IsTruthy(artistItem))
                    {
                        artistName = ElementToPythonString(artistItem).Trim();
                    }
                    if (!string.IsNullOrEmpty(artistName)) artistNames.Add(artistName);
                }
            }
            else if (artistsRaw.Value.ValueKind == JsonValueKind.Object)
            {
                if (artistsRaw.Value.TryGetProperty("name", out var nameElement) && IsTruthy(nameElement))
                {
                    artistNames.Add(ElementToPythonString(nameElement).Trim());
                }
            }
            else
            {
                artistNames.Add(ElementToPythonString(artistsRaw.Value).Trim());
            }
        }
        var artist = string.Join(
            " / ",
            artistNames.Where(value => value.Length > 0).Distinct(StringComparer.Ordinal));

        JsonElement? album = null;
        if (item.TryGetProperty("al", out var alElement)
            && alElement.ValueKind == JsonValueKind.Object
            && IsTruthy(alElement))
        {
            album = alElement;
        }
        else if (item.TryGetProperty("album", out var albumElement)
                 && albumElement.ValueKind == JsonValueKind.Object)
        {
            album = albumElement;
        }
        var albumName = album is null ? "" : TruthyString(album.Value, "name");
        if (albumName.Length == 0) albumName = TruthyString(item, "albumName");
        var coverUrl = album is null ? "" : TruthyString(album.Value, "picUrl", "pic_url");
        if (coverUrl.Length == 0) coverUrl = TruthyString(item, "cover_url", "picUrl");

        return new SongInfo
        {
            Sid = sid,
            Name = name,
            Artist = artist,
            Duration = ParseDuration(item),
            Album = albumName,
            CoverUrl = coverUrl,
            Platform = "wy",
        };
    }

    public List<SongInfo> SearchSong(string keyword, int limit = 5)
    {
        keyword = (keyword ?? "").Trim();
        if (keyword.Length == 0 || limit <= 0) return new List<SongInfo>();
        var payload = new Dictionary<string, object?>
        {
            ["s"] = keyword,
            ["type"] = 1,
            ["limit"] = limit,
            ["offset"] = 0,
            ["total"] = true,
        };
        lock (_lock)
        {
            JsonElement data;
            try
            {
                data = Web("/api/cloudsearch/pc", payload, "POST", new[] { 200 });
            }
            catch (NeteaseException)
            {
                data = Weapi("/api/cloudsearch/pc", payload, new[] { 200 });
            }
            var result = data;
            if (data.TryGetProperty("result", out var nested) && nested.ValueKind == JsonValueKind.Object)
            {
                result = nested;
            }
            if (!result.TryGetProperty("songs", out var songs) || songs.ValueKind != JsonValueKind.Array)
            {
                return new List<SongInfo>();
            }
            var parsed = new List<SongInfo>();
            foreach (var item in songs.EnumerateArray())
            {
                if (parsed.Count >= limit) break;
                var song = ParseSong(item);
                if (song is not null) parsed.Add(song);
            }
            return parsed;
        }
    }

    private static string? ExtractSongUrl(JsonElement data)
    {
        if (!data.TryGetProperty("data", out var items)
            || items.ValueKind != JsonValueKind.Array
            || items.GetArrayLength() == 0)
        {
            return null;
        }
        var item = items[0];
        if (item.ValueKind != JsonValueKind.Object) return null;
        if (item.TryGetProperty("freeTrialInfo", out var trial)
            && trial.ValueKind != JsonValueKind.Null)
        {
            return null;
        }
        if (!item.TryGetProperty("url", out var urlElement)
            || urlElement.ValueKind != JsonValueKind.String)
        {
            return null;
        }
        var url = (urlElement.GetString() ?? "").Trim();
        if (url.Length == 0) return null;
        if (url.StartsWith("http://", StringComparison.Ordinal))
        {
            url = "https://" + url["http://".Length..];
        }
        return url;
    }

    public string? GetSongUrl(string songId, string? level = null)
    {
        var sid = (songId ?? "").Trim();
        if (sid.Length == 0) return null;
        string requested;
        if (level is null)
        {
            requested = (_store.Config.PlayQuality ?? "").Trim();
            if (requested.Length == 0) requested = "standard";
        }
        else
        {
            requested = level.Trim();
            if (requested.Length == 0) requested = "standard";
        }
        lock (_lock)
        {
            var qualities = new List<string> { requested };
            if (requested.Equals("standard", StringComparison.OrdinalIgnoreCase))
            {
                qualities.Add("exhigh");
                qualities.Add("higher");
            }
            foreach (var quality in qualities)
            {
                var url = TryGetSongUrl(sid, quality);
                if (!string.IsNullOrEmpty(url)) return url;
            }
            return null;
        }
    }

    private string? TryGetSongUrl(string sid, string quality)
    {
        var payload = new Dictionary<string, object?>
        {
            ["ids"] = $"[{sid}]",
            ["level"] = quality,
            ["encodeType"] = "mp3",
        };
        JsonElement? data = null;
        try
        {
            data = Eapi("/api/song/enhance/player/url/v1", payload, new[] { 0, 200 });
        }
        catch (NeteaseException)
        {
            data = null;
        }
        if (data is not null)
        {
            var url = ExtractSongUrl(data.Value);
            if (!string.IsNullOrEmpty(url)) return url;
        }
        try
        {
            data = Weapi("/api/song/enhance/player/url/v1", payload, new[] { 0, 200 });
        }
        catch (NeteaseException)
        {
            return null;
        }
        return data is null ? null : ExtractSongUrl(data.Value);
    }

    public bool ReportPlay(string songId, double durationMs, int? seconds = null, bool ended = false)
    {
        if (!PlayReportAllowed()) return false;
        var sid = (songId ?? "").Trim();
        lock (_lock)
        {
            if (sid.Length == 0
                || !_cookies.TryGetValue("MUSIC_U", out var musicU)
                || string.IsNullOrEmpty(musicU))
            {
                return false;
            }
            var quality = (_store.Config.PlayQuality ?? "").Trim();
            if (quality.Length == 0) quality = "standard";
            var payload = NcblEncoder.BuildUploadPayload(
                new Dictionary<string, string>(_cookies),
                _deviceId,
                sid,
                durationMs,
                quality,
                seconds,
                ended);
            foreach (var origin in new[] { "https://clientlog3.music.163.com", NeteaseCrypto.Site })
            {
                var url = origin + "/api/clientlog/encrypt/upload?multiupload=true";
                try
                {
                    var raw = SendRequest(
                        HttpMethod.Post,
                        url,
                        payload.Headers,
                        payload.Body,
                        contentType: null,
                        timeoutSeconds: 8);
                    if (raw.StatusCode != 200) continue;
                    JsonElement data;
                    try
                    {
                        data = DecodeResponse(raw.Text);
                    }
                    catch (NeteaseException)
                    {
                        continue;
                    }
                    int? code = data.TryGetProperty("code", out var codeElement)
                        ? AsIntOrNull(codeElement)
                        : null;
                    if (code == 200 && SuccessFilesContains(data, payload.Name)) return true;
                }
                catch
                {
                    continue;
                }
            }
            return false;
        }
    }

    private static bool SuccessFilesContains(JsonElement data, string fileName)
    {
        if (data.ValueKind != JsonValueKind.Object) return false;
        if (!data.TryGetProperty("data", out var nested) || nested.ValueKind != JsonValueKind.Object)
        {
            return false;
        }
        if (!nested.TryGetProperty("successfiles", out var files) || files.ValueKind != JsonValueKind.Array)
        {
            return false;
        }
        foreach (var file in files.EnumerateArray())
        {
            if (file.ValueKind == JsonValueKind.String && file.GetString() == fileName) return true;
        }
        return false;
    }

    private static string? NormalizeIntegerId(string raw)
    {
        var sid = raw.Trim();
        if (sid.Length == 0) return null;
        var start = sid[0] is '+' or '-' ? 1 : 0;
        if (start == sid.Length) return null;
        for (var index = start; index < sid.Length; index++)
        {
            if (sid[index] is < '0' or > '9') return null;
        }
        if (!BigInteger.TryParse(sid, NumberStyles.AllowLeadingSign, CultureInfo.InvariantCulture, out var value))
        {
            return null;
        }
        return value.ToString(CultureInfo.InvariantCulture);
    }

    public List<SongInfo> GetSongDetail(IEnumerable<string> songIds)
    {
        var normalized = new List<string>();
        var seen = new HashSet<string>(StringComparer.Ordinal);
        foreach (var raw in songIds ?? Enumerable.Empty<string>())
        {
            var sid = (raw ?? "").Trim();
            if (sid.Length > 0 && seen.Add(sid)) normalized.Add(sid);
        }
        if (normalized.Count == 0) return new List<SongInfo>();

        lock (_lock)
        {
            var found = new Dictionary<string, SongInfo>(StringComparer.Ordinal);
            for (var start = 0; start < normalized.Count; start += 400)
            {
                var batch = normalized.Skip(start).Take(400).ToList();
                var numeric = new List<string>();
                foreach (var sid in batch)
                {
                    var value = NormalizeIntegerId(sid);
                    if (value is not null) numeric.Add(value);
                }
                if (numeric.Count == 0) continue;
                var cValue = "[" + string.Join(", ", numeric.Select(id => $"{{\"id\": {id}}}")) + "]";
                var idsValue = "[" + string.Join(", ", numeric) + "]";
                JsonElement? data = null;
                NeteaseException? lastError = null;

                try
                {
                    data = Web(
                        "/api/song/detail",
                        new Dictionary<string, object?> { ["c"] = cValue },
                        "POST",
                        new[] { 200 });
                }
                catch (NeteaseException exception)
                {
                    lastError = exception;
                    // 实测 /api/song/detail 的 POST c 参数会返回 400“参数错误”，
                    // 该端点使用 ids 参数可正常返回；保留 c 形式以兼容旧版接口。
                    if (exception.Code == 400)
                    {
                        try
                        {
                            data = Web(
                                "/api/song/detail",
                                new Dictionary<string, object?> { ["ids"] = idsValue },
                                "POST",
                                new[] { 200 });
                        }
                        catch (NeteaseException idsException)
                        {
                            lastError = idsException;
                        }
                    }
                }

                if (data is null)
                {
                    try
                    {
                        data = Weapi(
                            "/api/song/detail",
                            new Dictionary<string, object?> { ["c"] = cValue },
                            new[] { 200 });
                    }
                    catch (NeteaseException exception)
                    {
                        lastError = exception;
                    }
                }

                if (data is null)
                {
                    try
                    {
                        data = Eapi(
                            "/api/v3/song/detail",
                            new Dictionary<string, object?> { ["c"] = cValue },
                            new[] { 200 });
                    }
                    catch (NeteaseException exception)
                    {
                        lastError = exception;
                    }
                }

                if (data is null)
                {
                    try
                    {
                        data = Weapi(
                            "/api/v3/song/detail",
                            new Dictionary<string, object?> { ["c"] = cValue },
                            new[] { 200 });
                    }
                    catch (NeteaseException exception)
                    {
                        throw new NeteaseException(
                            exception.Message,
                            exception.Code,
                            lastError ?? exception);
                    }
                }

                JsonElement? songs = null;
                if (data.Value.TryGetProperty("songs", out var directSongs)
                    && directSongs.ValueKind == JsonValueKind.Array)
                {
                    songs = directSongs;
                }
                else if (data.Value.TryGetProperty("data", out var nested)
                         && nested.ValueKind == JsonValueKind.Object
                         && nested.TryGetProperty("songs", out var nestedSongs)
                         && nestedSongs.ValueKind == JsonValueKind.Array)
                {
                    songs = nestedSongs;
                }
                if (songs is null) continue;
                foreach (var item in songs.Value.EnumerateArray())
                {
                    var song = ParseSong(item);
                    if (song is not null) found[song.Sid] = song;
                }
            }
            return normalized.Where(sid => found.ContainsKey(sid)).Select(sid => found[sid]).ToList();
        }
    }

    private List<SongInfo> ParsePlaylistTracks(JsonElement playlist, int limit)
    {
        var rawTracks = playlist.TryGetProperty("tracks", out var tracksElement)
                        && tracksElement.ValueKind == JsonValueKind.Array
            ? tracksElement
            : default;
        var rawTrackItems = rawTracks.ValueKind == JsonValueKind.Array
            ? rawTracks.EnumerateArray().ToList()
            : new List<JsonElement>();

        var trackIds = new List<string>();
        if (playlist.TryGetProperty("trackIds", out var trackIdsElement)
            && trackIdsElement.ValueKind == JsonValueKind.Array)
        {
            foreach (var entry in trackIdsElement.EnumerateArray())
            {
                JsonElement value;
                if (entry.ValueKind == JsonValueKind.Object)
                {
                    if (!entry.TryGetProperty("id", out value)) continue;
                }
                else
                {
                    value = entry;
                }
                var sid = ElementIdOrNull(value);
                if (sid is not null) trackIds.Add(sid);
            }
        }

        var orderedIds = new List<string>();
        if (trackIds.Count > 0)
        {
            orderedIds = trackIds.Take(limit).ToList();
        }
        else
        {
            foreach (var item in rawTrackItems)
            {
                if (item.ValueKind != JsonValueKind.Object) continue;
                if (!item.TryGetProperty("id", out var idElement)) continue;
                var sid = ElementIdOrNull(idElement);
                if (sid is not null) orderedIds.Add(sid);
            }
            orderedIds = orderedIds.Take(limit).ToList();
        }

        var tracksMap = new Dictionary<string, SongInfo>(StringComparer.Ordinal);
        foreach (var item in rawTrackItems)
        {
            var song = ParseSong(item);
            if (song is not null) tracksMap[song.Sid] = song;
        }

        var missing = orderedIds.Where(sid => !tracksMap.ContainsKey(sid)).ToList();
        if (missing.Count > 0)
        {
            try
            {
                foreach (var song in GetSongDetail(missing))
                {
                    tracksMap[song.Sid] = song;
                }
            }
            catch (NeteaseException)
            {
            }
        }

        var result = orderedIds.Where(sid => tracksMap.ContainsKey(sid))
            .Select(sid => tracksMap[sid])
            .ToList();
        if (result.Count == 0 && orderedIds.Count == 0)
        {
            foreach (var item in rawTrackItems.Take(limit))
            {
                var song = ParseSong(item);
                if (song is not null) result.Add(song);
            }
        }
        return result;
    }

    public List<SongInfo> GetPlaylistTracks(string playlistId, int limit = 200)
    {
        var pid = (playlistId ?? "").Trim();
        if (pid.Length == 0 || limit <= 0) return new List<SongInfo>();
        lock (_lock)
        {
            JsonElement? detailData = null;
            NeteaseException? lastError = null;
            try
            {
                detailData = Web(
                    "/api/v6/playlist/detail",
                    new Dictionary<string, object?> { ["id"] = pid, ["n"] = 1000 },
                    "GET",
                    new[] { 200 });
            }
            catch (NeteaseException exception)
            {
                lastError = exception;
            }

            if (detailData is not null)
            {
                JsonElement? playlist = null;
                if (detailData.Value.TryGetProperty("playlist", out var directPlaylist)
                    && directPlaylist.ValueKind == JsonValueKind.Object)
                {
                    playlist = directPlaylist;
                }
                else if (detailData.Value.TryGetProperty("tracks", out _)
                         || detailData.Value.TryGetProperty("trackIds", out _))
                {
                    playlist = detailData.Value;
                }
                if (playlist is not null)
                {
                    var result = ParsePlaylistTracks(playlist.Value, limit);
                    if (result.Count > 0) return result;
                    var hasTracks = playlist.Value.TryGetProperty("tracks", out var tracksValue)
                                    && IsTruthy(tracksValue);
                    var hasTrackIds = playlist.Value.TryGetProperty("trackIds", out var trackIdsValue)
                                      && IsTruthy(trackIdsValue);
                    if (!hasTracks && !hasTrackIds) return new List<SongInfo>();
                }
            }

            JsonElement fallback;
            try
            {
                fallback = Weapi(
                    "/api/playlist/track/all",
                    new Dictionary<string, object?>
                    {
                        ["id"] = pid,
                        ["limit"] = limit,
                        ["offset"] = 0,
                    },
                    new[] { 200 });
            }
            catch (NeteaseException exception)
            {
                if (detailData is not null) return new List<SongInfo>();
                throw new NeteaseException(
                    exception.Message,
                    exception.Code,
                    lastError is null ? exception : lastError);
            }

            JsonElement? songs = null;
            if (fallback.TryGetProperty("songs", out var directSongs)
                && directSongs.ValueKind == JsonValueKind.Array)
            {
                songs = directSongs;
            }
            else if (fallback.TryGetProperty("playlist", out var playlistElement)
                     && playlistElement.ValueKind == JsonValueKind.Object
                     && playlistElement.TryGetProperty("tracks", out var playlistTracks)
                     && playlistTracks.ValueKind == JsonValueKind.Array)
            {
                songs = playlistTracks;
            }
            if (songs is null) return new List<SongInfo>();
            var parsed = new List<SongInfo>();
            foreach (var item in songs.Value.EnumerateArray())
            {
                if (parsed.Count >= limit) break;
                var song = ParseSong(item);
                if (song is not null) parsed.Add(song);
            }
            return parsed;
        }
    }

    public string GetLyric(string songId)
    {
        var sid = (songId ?? "").Trim();
        if (sid.Length == 0) return "";
        var payload = new Dictionary<string, object?>
        {
            ["id"] = sid,
            ["lv"] = -1,
            ["kv"] = -1,
        };
        lock (_lock)
        {
            foreach (var useWeapi in new[] { true, false })
            {
                try
                {
                    var data = useWeapi
                        ? Weapi("/api/song/lyric", payload, new[] { 200 })
                        : Web("/api/song/lyric", payload, "GET", new[] { 200 });
                    if (data.TryGetProperty("lrc", out var lrc)
                        && lrc.ValueKind == JsonValueKind.Object
                        && lrc.TryGetProperty("lyric", out var lyric)
                        && lyric.ValueKind == JsonValueKind.String)
                    {
                        return lyric.GetString() ?? "";
                    }
                }
                catch
                {
                }
            }
        }
        return "";
    }
}
