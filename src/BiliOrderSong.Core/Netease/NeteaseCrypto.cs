using System.Numerics;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using BiliOrderSong.Core.Crypto;

namespace BiliOrderSong.Core.Netease;

public static class NeteaseCrypto
{
    public const string Site = "https://music.163.com";
    public const string EapiBase = "https://interfacepc.music.163.com";
    public const string EapiKey = "e82ckenh8dichen8";
    public const string WeapiPresetKey = "0CoJUm6Qyw8W8jud";
    public const string WeapiIv = "0102030405060708";
    public const int WeapiExponent = 65537;
    public const string EapiSeparator = "-36cd479b6b5-";

    public const string WeapiModulusHex =
        "e0b509f6259df8642dbc35662901477df22677ec152b5ff68ace615bb7b72515" +
        "2b3ab17a876aea8a5aa76d2e417629ec4ee341f56135fccf695280104e0312ecb" +
        "da92557c93870114af6c9d05c4f7f0c3685b7a46bee255932575cce10b424d81" +
        "3cfe4875d3e82047b97ddef52741d546b8e289dc6935b3ece0462db0a22b8e7";

    public const string WeapiAlphabet =
        "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789";

    private static readonly BigInteger WeapiModulus = ParsePositiveHex(WeapiModulusHex);
    private static readonly UTF8Encoding Utf8NoBom = new(false);

    public static byte[] AesCbcEncrypt(byte[] data, byte[] key, byte[]? iv = null)
    {
        using var aes = Aes.Create();
        aes.KeySize = 128;
        aes.Mode = CipherMode.CBC;
        aes.Padding = PaddingMode.PKCS7;
        aes.Key = key;
        aes.IV = iv ?? Encoding.ASCII.GetBytes(WeapiIv);
        using var encryptor = aes.CreateEncryptor();
        return encryptor.TransformFinalBlock(data, 0, data.Length);
    }

    public static byte[] AesCbcDecrypt(byte[] data, byte[] key, byte[]? iv = null)
    {
        using var aes = Aes.Create();
        aes.KeySize = 128;
        aes.Mode = CipherMode.CBC;
        aes.Padding = PaddingMode.PKCS7;
        aes.Key = key;
        aes.IV = iv ?? Encoding.ASCII.GetBytes(WeapiIv);
        using var decryptor = aes.CreateDecryptor();
        return decryptor.TransformFinalBlock(data, 0, data.Length);
    }

    public static byte[] AesEcbEncrypt(byte[] data, byte[] key)
    {
        using var aes = Aes.Create();
        aes.KeySize = 128;
        aes.Mode = CipherMode.ECB;
        aes.Padding = PaddingMode.PKCS7;
        aes.Key = key;
        using var encryptor = aes.CreateEncryptor();
        return encryptor.TransformFinalBlock(data, 0, data.Length);
    }

    public static byte[] AesEcbDecrypt(byte[] data, byte[] key)
    {
        using var aes = Aes.Create();
        aes.KeySize = 128;
        aes.Mode = CipherMode.ECB;
        aes.Padding = PaddingMode.PKCS7;
        aes.Key = key;
        using var decryptor = aes.CreateDecryptor();
        return decryptor.TransformFinalBlock(data, 0, data.Length);
    }

    public static string RsaEncrypt(string key) => RsaEncrypt(Encoding.UTF8.GetBytes(key));

    public static string RsaEncrypt(byte[] key)
    {
        if (key.Length == 0) throw new ArgumentException("RSA 密钥不能为空", nameof(key));
        var reversed = new byte[key.Length];
        for (var index = 0; index < key.Length; index++)
        {
            reversed[index] = key[key.Length - 1 - index];
        }
        var reversedHex = Convert.ToHexString(reversed);
        var keyInteger = BigInteger.Parse(
            "0" + reversedHex,
            System.Globalization.NumberStyles.AllowHexSpecifier);
        var encrypted = BigInteger.ModPow(keyInteger, WeapiExponent, WeapiModulus);
        var encryptedHex = encrypted.ToString("x").TrimStart('0');
        if (encryptedHex.Length == 0) encryptedHex = "0";
        return encryptedHex.PadLeft(256, '0');
    }

    public static string Md5Hex(string text)
    {
        var hash = MD5.HashData(Encoding.UTF8.GetBytes(text));
        return Convert.ToHexString(hash).ToLowerInvariant();
    }

    public static string EapiDigest(string path, string text)
    {
        return Md5Hex($"nobody{path}use{text}md5forencrypt");
    }

    public static string EapiPlain(string path, string text)
    {
        return $"{path}{EapiSeparator}{text}{EapiSeparator}{EapiDigest(path, text)}";
    }

    public static string EapiEncrypt(
        string path,
        IEnumerable<KeyValuePair<string, object?>>? data = null,
        IEnumerable<KeyValuePair<string, object?>>? header = null,
        IEnumerable<string>? numericKeys = null)
    {
        var payload = new List<KeyValuePair<string, object?>>();
        if (data is not null) payload.AddRange(data);
        if (header is not null)
        {
            SetOrAdd(payload, "header", header.ToList());
        }
        SetOrAdd(payload, "e_r", false);
        var text = EncodeFields(payload, numericKeys);
        var plain = EapiPlain(path, text);
        var encrypted = AesEcbEncrypt(Encoding.UTF8.GetBytes(plain), Encoding.ASCII.GetBytes(EapiKey));
        return Convert.ToHexString(encrypted);
    }

    public static string EapiDecrypt(string paramsHex)
    {
        var raw = Convert.FromHexString(paramsHex.Trim());
        var decrypted = AesEcbDecrypt(raw, Encoding.ASCII.GetBytes(EapiKey));
        return Encoding.UTF8.GetString(decrypted);
    }

    public static (string Path, JsonElement Payload) EapiDecryptPayload(string paramsHex)
    {
        var plain = EapiDecrypt(paramsHex);
        var parts = plain.Split(EapiSeparator);
        if (parts.Length != 3) throw new InvalidOperationException("EAPI 明文结构无效");
        using var document = JsonDocument.Parse(parts[1]);
        return (parts[0], document.RootElement.Clone());
    }

    public static Dictionary<string, string> WeapiEncrypt(
        IEnumerable<KeyValuePair<string, object?>> data,
        string? secretKey = null,
        IEnumerable<string>? numericKeys = null)
    {
        byte[] keyBytes;
        if (secretKey is null)
        {
            keyBytes = Encoding.ASCII.GetBytes(RandomAlphabetString(16));
        }
        else
        {
            keyBytes = Encoding.UTF8.GetBytes(secretKey);
        }
        if (keyBytes.Length != 16) throw new ArgumentException("WEAPI 第二层 AES 密钥必须为 16 字节", nameof(secretKey));

        var text = EncodeFields(data, numericKeys);
        var firstLayer = AesCbcEncrypt(
            Encoding.UTF8.GetBytes(text),
            Encoding.ASCII.GetBytes(WeapiPresetKey),
            Encoding.ASCII.GetBytes(WeapiIv));
        var firstLayerBase64 = Convert.ToBase64String(firstLayer);
        var paramsBytes = AesCbcEncrypt(
            Encoding.ASCII.GetBytes(firstLayerBase64),
            keyBytes,
            Encoding.ASCII.GetBytes(WeapiIv));
        return new Dictionary<string, string>
        {
            ["params"] = Convert.ToBase64String(paramsBytes),
            ["encSecKey"] = RsaEncrypt(keyBytes),
        };
    }

    public static JsonElement WeapiDecrypt(string paramsBase64, string secretKey)
    {
        var text = WeapiDecryptText(paramsBase64, secretKey);
        using var document = JsonDocument.Parse(text);
        return document.RootElement.Clone();
    }

    public static string WeapiDecryptText(string paramsBase64, string secretKey)
    {
        var keyBytes = Encoding.UTF8.GetBytes(secretKey);
        var firstLayer = AesCbcDecrypt(
            Convert.FromBase64String(paramsBase64),
            keyBytes,
            Encoding.ASCII.GetBytes(WeapiIv));
        var firstLayerText = Encoding.ASCII.GetString(firstLayer);
        var plain = AesCbcDecrypt(
            Convert.FromBase64String(firstLayerText),
            Encoding.ASCII.GetBytes(WeapiPresetKey),
            Encoding.ASCII.GetBytes(WeapiIv));
        return Utf8NoBom.GetString(plain);
    }

    public static string EncodeFields(
        IEnumerable<KeyValuePair<string, object?>> data,
        IEnumerable<string>? numericKeys = null)
    {
        var numeric = numericKeys is null
            ? new HashSet<string>(StringComparer.Ordinal)
            : new HashSet<string>(numericKeys, StringComparer.Ordinal);
        if (numeric.Count == 0)
        {
            return PythonJson.Serialize(data, ensureAscii: true);
        }

        var builder = new StringBuilder();
        builder.Append('{');
        var first = true;
        foreach (var entry in data)
        {
            if (!first) builder.Append(',');
            first = false;
            builder.Append(PythonJson.Serialize(entry.Key, ensureAscii: true));
            builder.Append(':');
            if (numeric.Contains(entry.Key))
            {
                var digits = NumericFieldText(entry.Value, entry.Key);
                builder.Append(digits);
            }
            else
            {
                builder.Append(PythonJson.Serialize(entry.Value, ensureAscii: true));
            }
        }
        builder.Append('}');
        return builder.ToString();
    }

    private static string NumericFieldText(object? value, string key)
    {
        string text;
        switch (value)
        {
            case string stringValue:
                text = stringValue;
                break;
            case sbyte or byte or short or ushort or int or uint or long or ulong:
                text = Convert.ToString(value, System.Globalization.CultureInfo.InvariantCulture) ?? "";
                break;
            case BigInteger bigInteger:
                text = bigInteger.ToString(System.Globalization.CultureInfo.InvariantCulture);
                break;
            case JsonElement { ValueKind: JsonValueKind.Number } element:
                text = element.GetRawText();
                break;
            default:
                throw new ArgumentException($"字段 {key} 不是有效的非负整数", nameof(value));
        }
        if (text.Length == 0 || !text.All(character => character is >= '0' and <= '9'))
        {
            throw new ArgumentException($"字段 {key} 不是有效的非负整数", nameof(value));
        }
        return text;
    }

    private static void SetOrAdd(
        List<KeyValuePair<string, object?>> items,
        string key,
        object? value)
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

    private static string RandomAlphabetString(int length)
    {
        var builder = new StringBuilder(length);
        for (var index = 0; index < length; index++)
        {
            builder.Append(WeapiAlphabet[RandomNumberGenerator.GetInt32(WeapiAlphabet.Length)]);
        }
        return builder.ToString();
    }

    private static BigInteger ParsePositiveHex(string hex)
    {
        return BigInteger.Parse("0" + hex, System.Globalization.NumberStyles.AllowHexSpecifier);
    }
}
