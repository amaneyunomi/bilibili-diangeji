using System.Collections;
using System.Globalization;
using System.Numerics;
using System.Text;
using System.Text.Json;

namespace BiliOrderSong.Core.Crypto;

/// <summary>
/// Small JSON writer that mirrors Python's json.dumps defaults closely enough
/// for Netease request signing (ensure_ascii, key sorting, compact output).
/// </summary>
public static class PythonJson
{
    public static string Serialize(object? value, bool ensureAscii = true, bool sortKeys = false)
    {
        var builder = new StringBuilder();
        WriteValue(builder, value, ensureAscii, sortKeys);
        return builder.ToString();
    }

    private static void WriteValue(StringBuilder builder, object? value, bool ensureAscii, bool sortKeys)
    {
        switch (value)
        {
            case null:
                builder.Append("null");
                return;
            case bool boolean:
                builder.Append(boolean ? "true" : "false");
                return;
            case string text:
                WriteString(builder, text, ensureAscii);
                return;
            case char character:
                WriteString(builder, character.ToString(), ensureAscii);
                return;
            case sbyte or byte or short or ushort or int or uint or long or ulong:
                builder.Append(Convert.ToString(value, CultureInfo.InvariantCulture));
                return;
            case BigInteger bigInteger:
                builder.Append(bigInteger.ToString(CultureInfo.InvariantCulture));
                return;
            case float single:
                WriteDouble(builder, single);
                return;
            case double number:
                WriteDouble(builder, number);
                return;
            case decimal decimalNumber:
                builder.Append(decimalNumber.ToString(CultureInfo.InvariantCulture));
                return;
            case JsonElement element:
                WriteElement(builder, element, ensureAscii, sortKeys);
                return;
            case IEnumerable<KeyValuePair<string, object?>> pairs:
                WritePairs(builder, pairs, ensureAscii, sortKeys);
                return;
            case IDictionary dictionary:
                WriteDictionary(builder, dictionary, ensureAscii, sortKeys);
                return;
            case IEnumerable enumerable:
                WriteArray(builder, enumerable, ensureAscii, sortKeys);
                return;
            default:
                WriteString(builder, Convert.ToString(value, CultureInfo.InvariantCulture) ?? "", ensureAscii);
                return;
        }
    }

    private static void WriteElement(StringBuilder builder, JsonElement element, bool ensureAscii, bool sortKeys)
    {
        switch (element.ValueKind)
        {
            case JsonValueKind.Object:
                var properties = element.EnumerateObject().ToList();
                if (sortKeys)
                {
                    properties.Sort((left, right) => string.CompareOrdinal(left.Name, right.Name));
                }
                builder.Append('{');
                for (var index = 0; index < properties.Count; index++)
                {
                    if (index > 0) builder.Append(',');
                    WriteString(builder, properties[index].Name, ensureAscii);
                    builder.Append(':');
                    WriteElement(builder, properties[index].Value, ensureAscii, sortKeys);
                }
                builder.Append('}');
                return;
            case JsonValueKind.Array:
                builder.Append('[');
                var first = true;
                foreach (var item in element.EnumerateArray())
                {
                    if (!first) builder.Append(',');
                    first = false;
                    WriteElement(builder, item, ensureAscii, sortKeys);
                }
                builder.Append(']');
                return;
            case JsonValueKind.String:
                WriteString(builder, element.GetString() ?? "", ensureAscii);
                return;
            case JsonValueKind.Number:
                builder.Append(element.GetRawText());
                return;
            case JsonValueKind.True:
                builder.Append("true");
                return;
            case JsonValueKind.False:
                builder.Append("false");
                return;
            default:
                builder.Append("null");
                return;
        }
    }

    private static void WritePairs(
        StringBuilder builder,
        IEnumerable<KeyValuePair<string, object?>> pairs,
        bool ensureAscii,
        bool sortKeys)
    {
        var items = pairs.ToList();
        if (sortKeys)
        {
            items.Sort((left, right) => string.CompareOrdinal(left.Key, right.Key));
        }
        builder.Append('{');
        for (var index = 0; index < items.Count; index++)
        {
            if (index > 0) builder.Append(',');
            WriteString(builder, items[index].Key, ensureAscii);
            builder.Append(':');
            WriteValue(builder, items[index].Value, ensureAscii, sortKeys);
        }
        builder.Append('}');
    }

    private static void WriteDictionary(
        StringBuilder builder,
        IDictionary dictionary,
        bool ensureAscii,
        bool sortKeys)
    {
        var items = new List<KeyValuePair<string, object?>>();
        foreach (DictionaryEntry entry in dictionary)
        {
            items.Add(new KeyValuePair<string, object?>(
                Convert.ToString(entry.Key, CultureInfo.InvariantCulture) ?? "",
                entry.Value));
        }
        WritePairs(builder, items, ensureAscii, sortKeys);
    }

    private static void WriteArray(
        StringBuilder builder,
        IEnumerable enumerable,
        bool ensureAscii,
        bool sortKeys)
    {
        builder.Append('[');
        var first = true;
        foreach (var item in enumerable)
        {
            if (!first) builder.Append(',');
            first = false;
            WriteValue(builder, item, ensureAscii, sortKeys);
        }
        builder.Append(']');
    }

    private static void WriteString(StringBuilder builder, string text, bool ensureAscii)
    {
        builder.Append('"');
        foreach (var rune in text.EnumerateRunes())
        {
            var codePoint = rune.Value;
            switch (codePoint)
            {
                case '"':
                    builder.Append("\\\"");
                    break;
                case '\\':
                    builder.Append("\\\\");
                    break;
                case '\b':
                    builder.Append("\\b");
                    break;
                case '\f':
                    builder.Append("\\f");
                    break;
                case '\n':
                    builder.Append("\\n");
                    break;
                case '\r':
                    builder.Append("\\r");
                    break;
                case '\t':
                    builder.Append("\\t");
                    break;
                default:
                    if (codePoint < 0x20 || (ensureAscii && codePoint >= 0x7F))
                    {
                        if (codePoint <= 0xFFFF)
                        {
                            AppendUnicodeEscape(builder, codePoint);
                        }
                        else
                        {
                            var adjusted = codePoint - 0x10000;
                            AppendUnicodeEscape(builder, 0xD800 + (adjusted >> 10));
                            AppendUnicodeEscape(builder, 0xDC00 + (adjusted & 0x3FF));
                        }
                    }
                    else
                    {
                        builder.Append(rune.ToString());
                    }
                    break;
            }
        }
        builder.Append('"');
    }

    private static void AppendUnicodeEscape(StringBuilder builder, int value)
    {
        builder.Append("\\u");
        builder.Append(value.ToString("x4", CultureInfo.InvariantCulture));
    }

    private static void WriteDouble(StringBuilder builder, double value)
    {
        if (double.IsNaN(value))
        {
            builder.Append("NaN");
            return;
        }
        if (double.IsPositiveInfinity(value))
        {
            builder.Append("Infinity");
            return;
        }
        if (double.IsNegativeInfinity(value))
        {
            builder.Append("-Infinity");
            return;
        }
        var text = value.ToString("R", CultureInfo.InvariantCulture);
        if (text.Contains('E'))
        {
            text = text.Replace("E+", "e+").Replace("E-", "e-").Replace("E", "e");
        }
        if (!text.Contains('.') && !text.Contains('e'))
        {
            text += ".0";
        }
        builder.Append(text);
    }
}
