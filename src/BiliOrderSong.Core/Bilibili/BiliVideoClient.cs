using System.Globalization;
using System.Text;
using System.Text.Json;
using System.Text.RegularExpressions;

namespace BiliOrderSong.Core.Bilibili;

public sealed class BiliVideoException : Exception
{
    public BiliVideoException(string message) : base(message)
    {
    }

    public BiliVideoException(string message, Exception innerException) : base(message, innerException)
    {
    }
}

public sealed class BiliAudioInfo
{
    public string Url { get; set; } = "";
    public string BackupUrl { get; set; } = "";
    public List<string> BackupUrls { get; set; } = new();
    public long Id { get; set; }
    public int Bandwidth { get; set; }
}

public class BiliVideoClient : IBiliVideoClient
{
    private const string ViewUrl = "https://api.bilibili.com/x/web-interface/view";
    private const string PlayUrl = "https://api.bilibili.com/x/player/playurl";
    private const string NavUrl = "https://api.bilibili.com/x/web-interface/nav";
    private const string BvTable = "fZodR9XQDSUm21yCkr6zBqiveYah8bt4xsWpHnJE7jL5VG3guMTKNPAwcF";
    private const long BvXor = 177451812;
    private const long BvAdd = 8728348608;

    private static readonly int[] BvPositions = { 11, 10, 3, 8, 4, 6 };
    private static readonly Regex BvRegex = new(
        @"(?<![A-Za-z0-9_])BV1[A-Za-z0-9]{9}(?![A-Za-z0-9_])",
        RegexOptions.Compiled | RegexOptions.CultureInvariant);
    private static readonly Regex AvRegex = new(
        @"(?<![A-Za-z0-9_])av(\d+)(?![A-Za-z0-9_])",
        RegexOptions.Compiled | RegexOptions.CultureInvariant | RegexOptions.IgnoreCase);
    private static readonly Regex PIndexRegex = new(
        @"(?<![A-Za-z0-9_])[?&]?p=(\d+)(?![A-Za-z0-9_])",
        RegexOptions.Compiled | RegexOptions.CultureInvariant | RegexOptions.IgnoreCase);
    private static readonly Regex ShortLinkRegex = new(
        @"(?:https?://)?(?:www\.)?b23\.tv/[A-Za-z0-9._~?=&%/-]+",
        RegexOptions.Compiled | RegexOptions.CultureInvariant | RegexOptions.IgnoreCase);
    private static readonly Lazy<HttpClient> ShortLinkHttp = new(() =>
    {
        var client = new HttpClient(new HttpClientHandler
        {
            AllowAutoRedirect = true,
            UseCookies = false
        })
        {
            Timeout = TimeSpan.FromSeconds(10)
        };
        client.DefaultRequestHeaders.TryAddWithoutValidation("User-Agent", BiliWebCommon.UserAgentWeb);
        client.DefaultRequestHeaders.TryAddWithoutValidation("Referer", BiliWebCommon.Referer);
        return client;
    });

    private readonly IBiliWebLoginClient? _biliLogin;
    private readonly HttpClient _http;

    public BiliVideoClient(IBiliWebLoginClient? biliLogin = null, HttpMessageHandler? handler = null)
    {
        _biliLogin = biliLogin;
        _http = new HttpClient(handler ?? new HttpClientHandler { UseCookies = false }, disposeHandler: false)
        {
            Timeout = TimeSpan.FromSeconds(15)
        };
    }

    public static string? ExtractBvid(string? text)
    {
        var raw = text ?? "";
        if (raw.Trim().Length == 0)
        {
            return null;
        }

        var direct = ExtractDirectBvid(raw);
        if (direct is not null)
        {
            return direct;
        }

        var shortLink = ShortLinkRegex.Match(raw);
        if (!shortLink.Success)
        {
            return null;
        }

        var url = shortLink.Value;
        if (!url.StartsWith("http://", StringComparison.OrdinalIgnoreCase) &&
            !url.StartsWith("https://", StringComparison.OrdinalIgnoreCase))
        {
            url = "https://" + url;
        }
        try
        {
            using var request = new HttpRequestMessage(HttpMethod.Get, url);
            using var response = ShortLinkHttp.Value.Send(request, HttpCompletionOption.ResponseHeadersRead);
            var finalUri = response.RequestMessage?.RequestUri?.ToString() ?? "";
            return ExtractDirectBvid(finalUri);
        }
        catch
        {
            return null;
        }
    }

    public static int ExtractPIndex(string? text)
    {
        var raw = text ?? "";
        if (raw.Length == 0)
        {
            return 1;
        }
        var match = PIndexRegex.Match(raw);
        if (!match.Success ||
            !int.TryParse(match.Groups[1].Value, NumberStyles.None, CultureInfo.InvariantCulture, out var value))
        {
            return 1;
        }
        return value >= 1 ? value : 1;
    }

    public static string AvToBv(long aid)
    {
        if (aid < 0)
        {
            throw new ArgumentOutOfRangeException(nameof(aid), "无效的 AV 号");
        }
        var value = (aid ^ BvXor) + BvAdd;
        var chars = "BV1  4 1 7  ".ToCharArray();
        for (var index = 0; index < BvPositions.Length; index++)
        {
            var position = BvPositions[index];
            var divisor = Pow58(index);
            chars[position] = BvTable[(int)((value / divisor) % 58)];
        }
        return new string(chars);
    }

    public static string AvToBv(string aid)
    {
        if (!long.TryParse(aid, NumberStyles.None, CultureInfo.InvariantCulture, out var value))
        {
            throw new ArgumentException($"无效的 AV 号：{aid}", nameof(aid));
        }
        return AvToBv(value);
    }

    public static long BvToAv(string bvid)
    {
        var candidate = (bvid ?? "").Trim();
        if (candidate.Length != 12 ||
            !candidate.StartsWith("BV1", StringComparison.Ordinal) ||
            !BvRegex.IsMatch(candidate))
        {
            throw new ArgumentException($"无效的 BV 号：{bvid}", nameof(bvid));
        }

        long value = 0;
        for (var index = 0; index < BvPositions.Length; index++)
        {
            var tableIndex = BvTable.IndexOf(candidate[BvPositions[index]]);
            if (tableIndex < 0)
            {
                throw new ArgumentException($"无效的 BV 号：{bvid}", nameof(bvid));
            }
            value += tableIndex * Pow58(index);
        }
        return (value - BvAdd) ^ BvXor;
    }

    public BiliVideoInfo Resolve(string text)
    {
        var bvid = ExtractBvid(text);
        if (bvid is null)
        {
            throw new BiliVideoException("请发送有效的 B 站视频 BV 号，例如：点播 BV1xx411c7mD");
        }
        return GetVideoInfo(bvid, ExtractPIndex(text));
    }

    public BiliVideoInfo GetVideoInfo(string bvid, int p = 1)
    {
        if (string.IsNullOrWhiteSpace(bvid))
        {
            throw new BiliVideoException("B 站视频 BV 号不能为空");
        }
        if (p < 1)
        {
            throw new BiliVideoException("分 P 序号必须大于等于 1");
        }

        var payload = GetJson(
            ViewUrl,
            new Dictionary<string, string> { ["bvid"] = bvid });
        var root = payload.RootElement;
        var code = BiliWebCommon.GetInt64(root, "code", long.MinValue);
        if (code != 0)
        {
            var message = BiliMessage(root, "未知错误");
            throw new BiliVideoException($"获取视频信息失败：{message}（code={code}）");
        }

        var data = BiliWebCommon.GetObject(root, "data");
        if (data.ValueKind != JsonValueKind.Object)
        {
            throw new BiliVideoException("获取视频信息失败：返回数据为空");
        }

        var pages = BiliWebCommon.GetArray(data, "pages");
        long? cid = null;
        if (BiliWebCommon.TryGetProperty(data, "cid", out var cidElement) &&
            cidElement.ValueKind is not (JsonValueKind.Null or JsonValueKind.Undefined))
        {
            cid = BiliWebCommon.ElementToInt64(cidElement);
        }
        double? duration = null;
        if (BiliWebCommon.TryGetProperty(data, "duration", out var durationElement) &&
            durationElement.ValueKind is not (JsonValueKind.Null or JsonValueKind.Undefined))
        {
            duration = BiliWebCommon.ElementToDouble(durationElement);
        }

        if (pages.ValueKind == JsonValueKind.Array && pages.GetArrayLength() > 0)
        {
            var count = pages.GetArrayLength();
            if (p > count)
            {
                throw new BiliVideoException($"该视频只有 {count} 分 P");
            }
            var selected = pages[p - 1];
            if (BiliWebCommon.TryGetProperty(selected, "cid", out var selectedCid) &&
                selectedCid.ValueKind is not (JsonValueKind.Null or JsonValueKind.Undefined))
            {
                cid = BiliWebCommon.ElementToInt64(selectedCid);
            }
            if (BiliWebCommon.TryGetProperty(selected, "duration", out var selectedDuration) &&
                selectedDuration.ValueKind is not (JsonValueKind.Null or JsonValueKind.Undefined) &&
                (count > 1 || duration is null))
            {
                duration = BiliWebCommon.ElementToDouble(selectedDuration);
            }
        }
        else if (p > 1)
        {
            throw new BiliVideoException("该视频只有 1 分 P");
        }

        if (cid is null)
        {
            throw new BiliVideoException("获取视频信息失败：缺少分 P cid");
        }

        var owner = BiliWebCommon.GetObject(data, "owner");
        return new BiliVideoInfo
        {
            Bvid = BiliWebCommon.GetString(data, "bvid", bvid),
            Cid = cid.Value,
            P = p,
            Title = BiliWebCommon.GetString(data, "title"),
            OwnerName = BiliWebCommon.GetString(owner, "name"),
            Duration = duration ?? 0,
            Pic = BiliWebCommon.EnsureHttps(BiliWebCommon.GetString(data, "pic"))
        };
    }

    public BiliAudioInfo GetAudioUrl(string bvid, long cid, int p = 1)
    {
        if (string.IsNullOrWhiteSpace(bvid) || cid <= 0)
        {
            throw new BiliVideoException("获取音频流参数无效");
        }

        var baseParameters = new Dictionary<string, string>(StringComparer.Ordinal)
        {
            ["bvid"] = bvid,
            ["cid"] = cid.ToString(CultureInfo.InvariantCulture),
            ["qn"] = "64",
            ["fnval"] = "16",
            ["fnver"] = "0",
            ["fourk"] = "1"
        };

        var wbiKeys = GetWbiKeys();
        Dictionary<string, string> requestParameters;
        if (wbiKeys is not null)
        {
            requestParameters = BiliWebCommon.WbiSign(
                baseParameters.ToDictionary(pair => pair.Key, pair => (object?)pair.Value, StringComparer.Ordinal),
                wbiKeys.Value.ImgKey,
                wbiKeys.Value.SubKey);
        }
        else
        {
            requestParameters = new Dictionary<string, string>(baseParameters, StringComparer.Ordinal);
        }

        using var payload = GetJson(PlayUrl, requestParameters);
        if (BiliWebCommon.GetInt64(payload.RootElement, "code", long.MinValue) == -352 && wbiKeys is not null)
        {
            payload.Dispose();
            var retry = GetJson(PlayUrl, baseParameters);
            var retryAudio = ParseDashAudio(retry.RootElement);
            if (retryAudio is not null)
            {
                retry.Dispose();
                return retryAudio;
            }
            retry.Dispose();
        }
        else
        {
            var dashAudio = ParseDashAudio(payload.RootElement);
            if (dashAudio is not null)
            {
                return dashAudio;
            }
        }

        var legacyParameters = new Dictionary<string, string>(baseParameters, StringComparer.Ordinal)
        {
            ["fnval"] = "0"
        };
        using var legacyPayload = GetJson(PlayUrl, legacyParameters);
        var legacyAudio = ParseDurlAudio(legacyPayload.RootElement);
        if (legacyAudio is not null)
        {
            return legacyAudio;
        }

        throw new BiliVideoException("未能获取音频流，可能需要登录或该视频无播放权限");
    }

    public string DownloadAudioLocal(BiliVideoInfo info, string cacheDir, string cookieHeader)
    {
        ArgumentNullException.ThrowIfNull(info);
        if (string.IsNullOrWhiteSpace(info.Bvid))
        {
            throw new BiliVideoException("B 站视频 BV 号不能为空");
        }
        if (string.IsNullOrWhiteSpace(cacheDir))
        {
            throw new ArgumentException("缓存目录不能为空", nameof(cacheDir));
        }

        Directory.CreateDirectory(cacheDir);
        var target = Path.Combine(cacheDir, info.Bvid + ".m4a");
        if (File.Exists(target) && new FileInfo(target).Length > 0)
        {
            CleanupCache(cacheDir, target);
            return target;
        }

        if (info.Cid <= 0)
        {
            var resolved = GetVideoInfo(info.Bvid, info.P);
            info.Cid = resolved.Cid;
            info.P = resolved.P;
            if (string.IsNullOrWhiteSpace(info.Title))
            {
                info.Title = resolved.Title;
            }
            if (string.IsNullOrWhiteSpace(info.OwnerName))
            {
                info.OwnerName = resolved.OwnerName;
            }
            if (info.Duration <= 0)
            {
                info.Duration = resolved.Duration;
            }
            if (string.IsNullOrWhiteSpace(info.Pic))
            {
                info.Pic = resolved.Pic;
            }
        }

        var audio = GetAudioUrl(info.Bvid, info.Cid, info.P);
        var candidates = new List<string>();
        if (!string.IsNullOrWhiteSpace(audio.Url))
        {
            candidates.Add(audio.Url);
        }
        if (!string.IsNullOrWhiteSpace(audio.BackupUrl))
        {
            candidates.Add(audio.BackupUrl);
        }
        foreach (var backup in audio.BackupUrls)
        {
            if (!string.IsNullOrWhiteSpace(backup))
            {
                candidates.Add(backup);
            }
        }
        candidates = candidates.Distinct(StringComparer.Ordinal).ToList();
        if (candidates.Count == 0)
        {
            throw new BiliVideoException("未能获取音频流下载地址");
        }

        var effectiveCookie = !string.IsNullOrWhiteSpace(cookieHeader)
            ? cookieHeader.Trim()
            : BuildCookieHeader();
        var temporary = $"{target}.{Guid.NewGuid():N}.tmp";
        var errors = new List<string>();
        try
        {
            foreach (var candidate in candidates)
            {
                try
                {
                    DownloadCandidate(candidate, temporary, effectiveCookie);
                    File.Move(temporary, target, overwrite: true);
                    CleanupCache(cacheDir, target);
                    return target;
                }
                catch (Exception exception)
                {
                    errors.Add($"{candidate}：{exception.Message}");
                    TryDelete(temporary);
                }
            }
        }
        finally
        {
            TryDelete(temporary);
        }

        throw new BiliVideoException("下载 B 站音频失败：" + string.Join("；", errors));
    }

    private void DownloadCandidate(string url, string temporary, string cookie)
    {
        using var request = new HttpRequestMessage(HttpMethod.Get, url);
        request.Headers.TryAddWithoutValidation("User-Agent", BiliWebCommon.UserAgentWeb);
        request.Headers.TryAddWithoutValidation("Referer", BiliWebCommon.Referer);
        request.Headers.TryAddWithoutValidation("Origin", "https://www.bilibili.com");
        request.Headers.TryAddWithoutValidation("Accept", "*/*");
        if (cookie.Length > 0)
        {
            request.Headers.TryAddWithoutValidation("Cookie", cookie);
        }
        using var response = _http.Send(request, HttpCompletionOption.ResponseHeadersRead);
        response.EnsureSuccessStatusCode();
        using var input = response.Content.ReadAsStream();
        using var output = new FileStream(
            temporary,
            FileMode.Create,
            FileAccess.Write,
            FileShare.None,
            bufferSize: 81920,
            FileOptions.SequentialScan);
        input.CopyTo(output);
        output.Flush(flushToDisk: true);
        if (output.Length <= 0)
        {
            throw new IOException("下载的音频文件为空");
        }
    }

    private Dictionary<string, string> GetHeaders()
    {
        var headers = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase)
        {
            ["User-Agent"] = BiliWebCommon.UserAgentWeb,
            ["Referer"] = BiliWebCommon.Referer
        };
        var cookie = BuildCookieHeader();
        if (cookie.Length > 0)
        {
            headers["Cookie"] = cookie;
        }
        return headers;
    }

    private string BuildCookieHeader()
    {
        if (_biliLogin is null)
        {
            return "";
        }
        try
        {
            var cookies = _biliLogin.GetCookies();
            return cookies is null || cookies.Count == 0
                ? ""
                : string.Join("; ", cookies.Select(pair => $"{pair.Key}={pair.Value}"));
        }
        catch
        {
            return "";
        }
    }

    private (string ImgKey, string SubKey)? GetWbiKeys()
    {
        try
        {
            using var payload = GetJson(NavUrl, null);
            var data = BiliWebCommon.GetObject(payload.RootElement, "data");
            var wbiImage = BiliWebCommon.GetObject(data, "wbi_img");
            var imgKey = BiliWebCommon.ExtractWbiKey(BiliWebCommon.GetString(wbiImage, "img_url"));
            var subKey = BiliWebCommon.ExtractWbiKey(BiliWebCommon.GetString(wbiImage, "sub_url"));
            return imgKey.Length > 0 && subKey.Length > 0 ? (imgKey, subKey) : null;
        }
        catch
        {
            return null;
        }
    }

    private JsonDocument GetJson(string url, IReadOnlyDictionary<string, string>? parameters)
    {
        var fullUrl = url;
        if (parameters is not null && parameters.Count > 0)
        {
            fullUrl += "?" + BiliWebCommon.BuildQuery(parameters, false);
        }

        using var request = new HttpRequestMessage(HttpMethod.Get, fullUrl);
        foreach (var pair in GetHeaders())
        {
            request.Headers.TryAddWithoutValidation(pair.Key, pair.Value);
        }

        HttpResponseMessage response;
        try
        {
            response = _http.Send(request);
        }
        catch (Exception exception)
        {
            throw new BiliVideoException($"请求 B 站接口失败：{exception.Message}", exception);
        }

        using (response)
        {
            var body = response.Content.ReadAsStringAsync().GetAwaiter().GetResult();
            try
            {
                var document = JsonDocument.Parse(body);
                if (document.RootElement.ValueKind != JsonValueKind.Object)
                {
                    document.Dispose();
                    throw new BiliVideoException("B 站接口返回格式异常");
                }
                return document;
            }
            catch (JsonException exception)
            {
                var snippet = body.Length > 120 ? body[..120] : body;
                throw new BiliVideoException(
                    $"B 站接口返回非 JSON 响应（HTTP {(int)response.StatusCode}）：{snippet}",
                    exception);
            }
        }
    }

    private static BiliAudioInfo? ParseDashAudio(JsonElement root)
    {
        var data = BiliWebCommon.GetObject(root, "data");
        var dash = BiliWebCommon.GetObject(data, "dash");
        var audio = BiliWebCommon.GetArray(dash, "audio");
        if (audio.ValueKind != JsonValueKind.Array)
        {
            return null;
        }

        var tracks = new List<JsonElement>();
        foreach (var item in audio.EnumerateArray())
        {
            var url = BiliWebCommon.GetString(item, "base_url");
            if (url.Length == 0)
            {
                url = BiliWebCommon.GetString(item, "baseUrl");
            }
            if (url.Length > 0)
            {
                tracks.Add(item);
            }
        }
        if (tracks.Count == 0)
        {
            return null;
        }

        var mp4aTracks = tracks
            .Where(item => BiliWebCommon.GetString(item, "codecs").Contains("mp4a.40", StringComparison.OrdinalIgnoreCase))
            .ToList();
        var candidates = mp4aTracks.Count > 0 ? mp4aTracks : tracks;
        var selected = candidates
            .OrderByDescending(item => BiliWebCommon.GetInt64(item, "bandwidth"))
            .First();
        var selectedUrl = BiliWebCommon.GetString(selected, "base_url");
        if (selectedUrl.Length == 0)
        {
            selectedUrl = BiliWebCommon.GetString(selected, "baseUrl");
        }
        var backups = ExtractBackupUrls(selected);
        return new BiliAudioInfo
        {
            Url = BiliWebCommon.EnsureHttps(selectedUrl),
            BackupUrl = backups.FirstOrDefault() ?? "",
            BackupUrls = backups,
            Id = BiliWebCommon.GetInt64(selected, "id"),
            Bandwidth = (int)Math.Clamp(BiliWebCommon.GetInt64(selected, "bandwidth"), 0, int.MaxValue)
        };
    }

    private static BiliAudioInfo? ParseDurlAudio(JsonElement root)
    {
        var data = BiliWebCommon.GetObject(root, "data");
        var durl = BiliWebCommon.GetArray(data, "durl");
        if (durl.ValueKind != JsonValueKind.Array || durl.GetArrayLength() == 0)
        {
            return null;
        }
        var first = durl[0];
        var url = BiliWebCommon.EnsureHttps(BiliWebCommon.GetString(first, "url"));
        if (url.Length == 0)
        {
            return null;
        }
        var backups = ExtractBackupUrls(first);
        return new BiliAudioInfo
        {
            Url = url,
            BackupUrl = backups.FirstOrDefault() ?? "",
            BackupUrls = backups
        };
    }

    private static List<string> ExtractBackupUrls(JsonElement item)
    {
        var result = new List<string>();
        if (!BiliWebCommon.TryGetProperty(item, "backup_url", out var backup) &&
            !BiliWebCommon.TryGetProperty(item, "backupUrl", out backup))
        {
            return result;
        }
        if (backup.ValueKind == JsonValueKind.Array)
        {
            foreach (var value in backup.EnumerateArray())
            {
                var url = BiliWebCommon.EnsureHttps(BiliWebCommon.ElementToString(value));
                if (url.Length > 0)
                {
                    result.Add(url);
                }
            }
        }
        else if (backup.ValueKind == JsonValueKind.String)
        {
            var url = BiliWebCommon.EnsureHttps(backup.GetString());
            if (url.Length > 0)
            {
                result.Add(url);
            }
        }
        return result;
    }

    private static string? ExtractDirectBvid(string text)
    {
        var match = BvRegex.Match(text);
        if (match.Success)
        {
            return match.Value;
        }
        var avMatch = AvRegex.Match(text);
        if (avMatch.Success &&
            long.TryParse(avMatch.Groups[1].Value, NumberStyles.None, CultureInfo.InvariantCulture, out var aid) &&
            aid >= 0)
        {
            return AvToBv(aid);
        }
        return null;
    }

    private static long Pow58(int exponent)
    {
        long value = 1;
        for (var index = 0; index < exponent; index++)
        {
            value *= 58;
        }
        return value;
    }

    private static string BiliMessage(JsonElement root, string fallback)
    {
        var message = BiliWebCommon.GetString(root, "message");
        if (message.Length == 0)
        {
            message = BiliWebCommon.GetString(root, "msg");
        }
        return message.Length > 0 ? message : fallback;
    }

    private static void CleanupCache(string cacheDir, string currentPath)
    {
        try
        {
            var files = Directory.EnumerateFiles(cacheDir, "*.m4a")
                .Select(path => new FileInfo(path))
                .OrderBy(info => info.LastWriteTimeUtc)
                .ThenBy(info => info.Name, StringComparer.OrdinalIgnoreCase)
                .ToList();
            while (files.Count > 20)
            {
                var file = files[0];
                files.RemoveAt(0);
                if (string.Equals(
                        Path.GetFullPath(file.FullName),
                        Path.GetFullPath(currentPath),
                        StringComparison.OrdinalIgnoreCase))
                {
                    continue;
                }
                try
                {
                    file.Delete();
                }
                catch
                {
                }
            }
        }
        catch
        {
        }
    }

    private static void TryDelete(string path)
    {
        try
        {
            if (File.Exists(path))
            {
                File.Delete(path);
            }
        }
        catch
        {
        }
    }
}
