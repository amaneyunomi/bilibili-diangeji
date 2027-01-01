using System.Globalization;
using System.Text.RegularExpressions;
using System.Windows;
using System.Windows.Media;
using System.Windows.Threading;

namespace BiliOrderSong.Helpers;

public static class UiHelpers
{
    private static readonly Regex HexColorRegex = new(
        @"^#?(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$",
        RegexOptions.Compiled);

    public static string FormatTime(double seconds)
    {
        if (double.IsNaN(seconds) || double.IsInfinity(seconds) || seconds < 0)
        {
            seconds = 0;
        }

        var total = (int)Math.Floor(seconds);
        var hours = total / 3600;
        var minutes = (total % 3600) / 60;
        var secs = total % 60;
        return hours > 0
            ? $"{hours:00}:{minutes:00}:{secs:00}"
            : $"{minutes:00}:{secs:00}";
    }

    public static string NormalizeHexColor(string? value, string fallback = "#ffffff")
    {
        var text = (value ?? "").Trim();
        if (HexColorRegex.IsMatch(text))
        {
            return "#" + text.TrimStart('#').ToLowerInvariant();
        }

        var fb = (fallback ?? "#ffffff").Trim();
        return HexColorRegex.IsMatch(fb)
            ? "#" + fb.TrimStart('#').ToLowerInvariant()
            : "#ffffff";
    }

    public static bool TryParseColor(string? value, out Color color)
    {
        color = Colors.White;
        var text = (value ?? "").Trim();
        if (!HexColorRegex.IsMatch(text))
        {
            return false;
        }

        var hex = text.TrimStart('#');
        if (hex.Length == 3)
        {
            hex = string.Concat(hex[0], hex[0], hex[1], hex[1], hex[2], hex[2]);
        }

        try
        {
            color = (Color)ColorConverter.ConvertFromString("#" + hex);
            return true;
        }
        catch
        {
            return false;
        }
    }

    public static SolidColorBrush CreateBrush(string? color, string fallback = "#ffffff", double opacity = 1.0)
    {
        if (!TryParseColor(color, out var parsed) && !TryParseColor(fallback, out parsed))
        {
            parsed = Colors.White;
        }

        var alpha = (byte)Math.Round(Math.Clamp(opacity, 0.0, 1.0) * 255);
        var brush = new SolidColorBrush(Color.FromArgb(alpha, parsed.R, parsed.G, parsed.B));
        brush.Freeze();
        return brush;
    }

    public static string FormatSpeed(double bytesPerSecond)
    {
        if (double.IsNaN(bytesPerSecond) || double.IsInfinity(bytesPerSecond) || bytesPerSecond <= 0)
        {
            return "0 KB/s";
        }

        if (bytesPerSecond >= 1024 * 1024)
        {
            return string.Format(CultureInfo.InvariantCulture, "{0:F2} MB/s", bytesPerSecond / 1024 / 1024);
        }

        return string.Format(CultureInfo.InvariantCulture, "{0:F0} KB/s", bytesPerSecond / 1024);
    }

    public static string? GetString(IReadOnlyDictionary<string, object?>? data, params string[] keys)
    {
        if (data == null)
        {
            return null;
        }

        foreach (var key in keys)
        {
            if (data.TryGetValue(key, out var value) && value != null)
            {
                var text = Convert.ToString(value, CultureInfo.InvariantCulture);
                if (!string.IsNullOrWhiteSpace(text))
                {
                    return text;
                }
            }
        }

        return null;
    }

    public static bool GetBool(IReadOnlyDictionary<string, object?>? data, params string[] keys)
    {
        if (data == null)
        {
            return false;
        }

        foreach (var key in keys)
        {
            if (!data.TryGetValue(key, out var value) || value == null)
            {
                continue;
            }

            if (value is bool b)
            {
                if (b) return true;
                continue;
            }

            var text = Convert.ToString(value, CultureInfo.InvariantCulture);
            if (bool.TryParse(text, out var parsed) && parsed)
            {
                return true;
            }

            if (!string.IsNullOrWhiteSpace(text) && text is not "0" && !text.Equals("false", StringComparison.OrdinalIgnoreCase))
            {
                return true;
            }
        }

        return false;
    }

    public static string? ExtractPlaylistId(string? input)
    {
        var raw = (input ?? "").Trim();
        if (raw.Length == 0)
        {
            return "";
        }

        if (raw.All(char.IsDigit))
        {
            return raw;
        }

        var queryMatch = Regex.Match(raw, @"[?&]id=(\d+)", RegexOptions.IgnoreCase);
        if (queryMatch.Success)
        {
            return queryMatch.Groups[1].Value;
        }

        var pathMatch = Regex.Match(raw, @"/playlist/(\d+)", RegexOptions.IgnoreCase);
        return pathMatch.Success ? pathMatch.Groups[1].Value : null;
    }

    public static void RunOnUi(Dispatcher? dispatcher, Action action)
    {
        if (dispatcher == null || dispatcher.HasShutdownStarted || dispatcher.HasShutdownFinished)
        {
            return;
        }

        if (dispatcher.CheckAccess())
        {
            action();
        }
        else
        {
            try
            {
                dispatcher.BeginInvoke(action);
            }
            catch
            {
                // The window may already be closing while a background event is being delivered.
            }
        }
    }
}
