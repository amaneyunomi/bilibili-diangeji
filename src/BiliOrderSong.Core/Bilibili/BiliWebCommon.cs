using System.Globalization;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;

namespace BiliOrderSong.Core.Bilibili;

internal static class BiliWebCommon
{
    public const string AppKey = "dfca71928277209b";
    public const string AppSecret = "b5475a8825547a4fc26c7d518eaaa02e";
    public const string UserAgentWeb =
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 " +
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36";
    public const string UserAgentTv =
        "Mozilla/5.0 BiliDroid/2.0.1 (bbcallen@gmail.com) os/android model/android_hd " +
        "mobi_app/android_hd build/2001100 channel/master innerVer/2001100 osVer/15 network/2";
    public const string TraceId = "11111111111111111111111111111111:1111111111111111:0:0";
    public const string Referer = "https://www.bilibili.com/";

    private static readonly int[] MixinKeyEncTab =
    {
        46, 47, 18, 2, 53, 8, 23, 32, 15, 50, 10, 31, 58, 3, 45, 35,
        27, 43, 5, 49, 33, 9, 42, 19, 29, 28, 14, 39, 12, 38, 41, 13,
        37, 48, 7, 16, 24, 55, 40, 61, 26, 17, 44, 1, 52, 34, 22, 25,
        54, 21, 56, 59, 6, 63, 57, 62, 11, 36, 20, 9, 2
    };

    public static string GenerateBuvid()
    {
        Span<byte> bytes = stackalloc byte[16];
        RandomNumberGenerator.Fill(bytes);
        var md5 = Convert.ToHexString(MD5.HashData(bytes));
        return $"XY{md5[2]}{md5[12]}{md5[22]}{md5}";
    }

    public static Dictionary<string, string> AppSign(
        IReadOnlyDictionary<string, object?> parameters,
        long? timestamp = null,
        string appKey = AppKey,
        string appSecret = AppSecret)
    {
        var result = new Dictionary<string, string>(StringComparer.Ordinal);
        foreach (var pair in parameters)
        {
            result[pair.Key] = ToInvariantString(pair.Value);
        }
        result["appkey"] = appKey;
        result["ts"] = (timestamp ?? DateTimeOffset.UtcNow.ToUnixTimeSeconds()).ToString(CultureInfo.InvariantCulture);
        var query = result
            .OrderBy(pair => pair.Key, StringComparer.Ordinal)
            .Select(pair => $"{EncodeQueryComponent(pair.Key, false)}={EncodeQueryComponent(pair.Value, false)}");
        var raw = string.Join("&", query) + appSecret;
        result["sign"] = Convert.ToHexString(MD5.HashData(Encoding.UTF8.GetBytes(raw))).ToLowerInvariant();
        return result;
    }

    public static Dictionary<string, string> WbiSign(
        IReadOnlyDictionary<string, object?> parameters,
        string imgKey,
        string subKey,
        long? wts = null)
    {
        var source = imgKey + subKey;
        var mixinKey = new string(
            MixinKeyEncTab
                .Where(index => index < source.Length)
                .Select(index => source[index])
                .ToArray());
        if (mixinKey.Length > 32)
        {
            mixinKey = mixinKey[..32];
        }

        var signed = new Dictionary<string, string>(StringComparer.Ordinal);
        foreach (var pair in parameters)
        {
            signed[pair.Key] = RemoveWbiSpecialChars(ToInvariantString(pair.Value));
        }
        signed["wts"] = (wts ?? DateTimeOffset.UtcNow.ToUnixTimeSeconds()).ToString(CultureInfo.InvariantCulture);

        var query = signed
            .OrderBy(pair => pair.Key, StringComparer.Ordinal)
            .Select(pair => $"{EncodeQueryComponent(pair.Key, true)}={EncodeQueryComponent(pair.Value, true)}");
        var raw = string.Join("&", query) + mixinKey;
        signed["w_rid"] = Convert.ToHexString(MD5.HashData(Encoding.UTF8.GetBytes(raw))).ToLowerInvariant();
        return signed;
    }

    public static string ExtractWbiKey(string? url)
    {
        var value = (url ?? "").Split('?', '#')[0];
        var slash = value.LastIndexOf('/');
        var filename = slash >= 0 ? value[(slash + 1)..] : value;
        var dot = filename.IndexOf('.');
        return dot >= 0 ? filename[..dot] : filename;
    }

    public static string ToInvariantString(object? value)
    {
        return value switch
        {
            null => "",
            string text => text,
            bool flag => flag ? "True" : "False",
            IFormattable formattable => formattable.ToString(null, CultureInfo.InvariantCulture) ?? "",
            _ => value.ToString() ?? ""
        };
    }

    public static string EnsureHttps(string? url)
    {
        var value = (url ?? "").Trim();
        if (value.Length == 0)
        {
            return "";
        }
        if (value.StartsWith("//", StringComparison.Ordinal))
        {
            return "https:" + value;
        }
        if (value.StartsWith("http://", StringComparison.OrdinalIgnoreCase))
        {
            return "https://" + value[7..];
        }
        return value;
    }

    public static string BuildQuery(
        IEnumerable<KeyValuePair<string, string>> parameters,
        bool plusForSpace)
    {
        return string.Join(
            "&",
            parameters.Select(pair =>
                $"{EncodeQueryComponent(pair.Key, plusForSpace)}={EncodeQueryComponent(pair.Value, plusForSpace)}"));
    }

    public static bool TryGetProperty(JsonElement element, string name, out JsonElement value)
    {
        if (element.ValueKind != JsonValueKind.Object)
        {
            value = default;
            return false;
        }
        if (element.TryGetProperty(name, out value))
        {
            return true;
        }
        foreach (var property in element.EnumerateObject())
        {
            if (string.Equals(property.Name, name, StringComparison.OrdinalIgnoreCase))
            {
                value = property.Value;
                return true;
            }
        }
        value = default;
        return false;
    }

    public static JsonElement GetObject(JsonElement element, string name)
    {
        return TryGetProperty(element, name, out var value) && value.ValueKind == JsonValueKind.Object
            ? value
            : default;
    }

    public static JsonElement GetArray(JsonElement element, string name)
    {
        return TryGetProperty(element, name, out var value) && value.ValueKind == JsonValueKind.Array
            ? value
            : default;
    }

    public static string GetString(JsonElement element, string name, string fallback = "")
    {
        if (!TryGetProperty(element, name, out var value))
        {
            return fallback;
        }
        return ElementToString(value).Trim();
    }

    public static long GetInt64(JsonElement element, string name, long fallback = 0)
    {
        if (!TryGetProperty(element, name, out var value))
        {
            return fallback;
        }
        return ElementToInt64(value, fallback);
    }

    public static double GetDouble(JsonElement element, string name, double fallback = 0)
    {
        if (!TryGetProperty(element, name, out var value))
        {
            return fallback;
        }
        return ElementToDouble(value, fallback);
    }

    public static bool GetBool(JsonElement element, string name)
    {
        return TryGetProperty(element, name, out var value) && ElementToBool(value);
    }

    public static string ElementToString(JsonElement value)
    {
        return value.ValueKind switch
        {
            JsonValueKind.String => value.GetString() ?? "",
            JsonValueKind.Number => value.GetRawText(),
            JsonValueKind.True => "true",
            JsonValueKind.False => "false",
            JsonValueKind.Null or JsonValueKind.Undefined => "",
            _ => value.GetRawText()
        };
    }

    public static long ElementToInt64(JsonElement value, long fallback = 0)
    {
        if (value.ValueKind == JsonValueKind.Number)
        {
            if (value.TryGetInt64(out var integer))
            {
                return integer;
            }
            if (value.TryGetDouble(out var number))
            {
                return (long)number;
            }
        }
        if (value.ValueKind == JsonValueKind.String)
        {
            if (long.TryParse(value.GetString(), NumberStyles.Integer, CultureInfo.InvariantCulture, out var integer))
            {
                return integer;
            }
            if (double.TryParse(value.GetString(), NumberStyles.Float, CultureInfo.InvariantCulture, out var number))
            {
                return (long)number;
            }
        }
        return fallback;
    }

    public static double ElementToDouble(JsonElement value, double fallback = 0)
    {
        if (value.ValueKind == JsonValueKind.Number && value.TryGetDouble(out var number))
        {
            return number;
        }
        if (value.ValueKind == JsonValueKind.String &&
            double.TryParse(value.GetString(), NumberStyles.Float, CultureInfo.InvariantCulture, out number))
        {
            return number;
        }
        return fallback;
    }

    public static bool ElementToBool(JsonElement value)
    {
        return value.ValueKind switch
        {
            JsonValueKind.True => true,
            JsonValueKind.False => false,
            JsonValueKind.Number => ElementToDouble(value) != 0,
            JsonValueKind.String => IsTruthyString(value.GetString()),
            JsonValueKind.Object => true,
            JsonValueKind.Array => value.GetArrayLength() > 0,
            _ => false
        };
    }

    public static string RemoveWbiSpecialChars(string value)
    {
        var builder = new StringBuilder(value.Length);
        foreach (var character in value)
        {
            if (character is not ('!' or '\'' or '(' or ')' or '*'))
            {
                builder.Append(character);
            }
        }
        return builder.ToString();
    }

    public static string EncodeQueryComponent(string value, bool plusForSpace)
    {
        var bytes = Encoding.UTF8.GetBytes(value);
        var builder = new StringBuilder(bytes.Length);
        foreach (var current in bytes)
        {
            if ((current >= 'A' && current <= 'Z') ||
                (current >= 'a' && current <= 'z') ||
                (current >= '0' && current <= '9') ||
                current is (byte)'_' or (byte)'.' or (byte)'-' or (byte)'~')
            {
                builder.Append((char)current);
            }
            else if (current == ' ' && plusForSpace)
            {
                builder.Append('+');
            }
            else
            {
                builder.Append('%');
                builder.Append(current.ToString("X2", CultureInfo.InvariantCulture));
            }
        }
        return builder.ToString();
    }

    private static bool IsTruthyString(string? value)
    {
        var normalized = (value ?? "").Trim().ToLowerInvariant();
        return normalized is "1" or "true" or "yes" or "on";
    }
}
