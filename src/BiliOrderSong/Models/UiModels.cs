using System.ComponentModel;
using System.Globalization;
using System.Runtime.CompilerServices;
using System.Windows.Media;
using BiliOrderSong.Core.Models;
using BiliOrderSong.Helpers;

namespace BiliOrderSong.Models;

public sealed class QueueRow
{
    public int Index { get; init; }
    public OrderItem Source { get; init; } = new();
    public string OrderId => Source.OrderId;
    public string Uid => Source.Uid;
    public string Uname => Source.Uname;
    public bool IsIdle => Source.IsIdle;
    public string SongName { get; init; } = "";
    public string Artist { get; init; } = "";
    public string Orderer { get; init; } = "";
    public string DurationText { get; init; } = "";

    public static QueueRow From(OrderItem item, int index)
    {
        var tag = item.Song.Platform == "bili" ? "[B站视频] " : "";
        return new QueueRow
        {
            Index = index + 1,
            Source = item,
            SongName = tag + (string.IsNullOrWhiteSpace(item.Song.Name) ? "未知歌曲" : item.Song.Name),
            Artist = string.IsNullOrWhiteSpace(item.Song.Artist) ? "未知歌手" : item.Song.Artist,
            Orderer = item.IsIdle ? "空闲歌单" : (string.IsNullOrWhiteSpace(item.Uname) ? "未知观众" : item.Uname),
            DurationText = UiHelpers.FormatTime(item.Song.Duration)
        };
    }
}

public sealed record DanmakuStyleSnapshot(
    int FontSize,
    string NameColor,
    string TextColor,
    string BgColor,
    int BgOpacity,
    bool Stroke);

public sealed class DanmakuDisplayItem : INotifyPropertyChanged
{
    private double _fontSize;
    private Brush _nicknameBrush = Brushes.White;
    private Brush _messageBrush = Brushes.White;
    private Brush _backgroundBrush = Brushes.Transparent;
    private bool _stroke;

    public DanmakuDisplayItem(DanmakuMessage message, DateTime receivedAt, bool isSystem = false)
    {
        Message = message;
        ReceivedAt = receivedAt;
        IsSystem = isSystem || string.Equals(message.Kind, "system", StringComparison.OrdinalIgnoreCase);
        IsAdmin = !IsSystem && (message.IsAdmin || message.IsRoomAdmin);

        if (IsSystem)
        {
            NameText = "";
            ContentText = message.Msg ?? "";
        }
        else
        {
            var uname = string.IsNullOrWhiteSpace(message.Uname) ? "匿名观众" : message.Uname.Trim();
            var kind = (message.Kind ?? "danmaku").Trim().ToLowerInvariant();
            var tag = kind switch
            {
                "gift" => "[礼物] ",
                "super_chat" or "superchat" or "sc" => "[SC] ",
                "guard" => "[大航海] ",
                "enter" => "[进场] ",
                "follow" => "[关注] ",
                _ => ""
            };
            if (IsAdmin)
            {
                tag = "[管理员] " + tag;
            }

            NameText = $"{tag}{uname}：";
            ContentText = BuildContent(message, kind);
        }
    }

    public DanmakuMessage Message { get; }
    public DateTime ReceivedAt { get; }
    public bool IsSystem { get; }
    public bool IsAdmin { get; }
    public string NameText { get; }
    public string ContentText { get; }
    public bool IsExpiring { get; set; }

    public double FontSize
    {
        get => _fontSize;
        private set => SetField(ref _fontSize, value);
    }

    public Brush NicknameBrush
    {
        get => _nicknameBrush;
        private set => SetField(ref _nicknameBrush, value);
    }

    public Brush MessageBrush
    {
        get => _messageBrush;
        private set => SetField(ref _messageBrush, value);
    }

    public Brush BackgroundBrush
    {
        get => _backgroundBrush;
        private set => SetField(ref _backgroundBrush, value);
    }

    public bool Stroke
    {
        get => _stroke;
        private set => SetField(ref _stroke, value);
    }

    public event PropertyChangedEventHandler? PropertyChanged;

    public void ApplyStyle(DanmakuStyleSnapshot style)
    {
        FontSize = Math.Clamp(style.FontSize, 10, 36);
        MessageBrush = UiHelpers.CreateBrush(style.TextColor, "#ffffff");
        BackgroundBrush = UiHelpers.CreateBrush(style.BgColor, "#000000", style.BgOpacity / 100.0);
        Stroke = style.Stroke;

        if (IsSystem)
        {
            NicknameBrush = UiHelpers.CreateBrush("#f5a623", "#f5a623");
            MessageBrush = UiHelpers.CreateBrush("#f5a623", "#f5a623");
        }
        else if (IsAdmin)
        {
            NicknameBrush = UiHelpers.CreateBrush("#ff7373", "#ff7373");
        }
        else
        {
            NicknameBrush = UiHelpers.CreateBrush(style.NameColor, "#ffe600");
        }
    }

    private static string BuildContent(DanmakuMessage message, string kind)
    {
        var text = (message.Msg ?? "").Trim();
        if (kind is "super_chat" or "superchat" or "sc")
        {
            var prefix = message.Price > 0
                ? $"[¥{message.Price.ToString("0.##", CultureInfo.InvariantCulture)}] "
                : "";
            return prefix + (text.Length > 0 ? text : "醒目留言");
        }

        if (kind == "gift")
        {
            var gift = string.IsNullOrWhiteSpace(message.GiftName) ? "礼物" : message.GiftName;
            var count = Math.Max(1, message.GiftNum);
            return text.Length > 0
                ? $"{text} 送出 {gift} ×{count}"
                : $"送出 {gift} ×{count}";
        }

        if (kind == "guard")
        {
            if (text.Length > 0) return text;
            return message.GuardLevel switch
            {
                1 => "开通了总督",
                2 => "开通了提督",
                _ => "开通了舰长"
            };
        }

        if (kind == "enter")
        {
            return text.Length > 0 ? text : "进入直播间";
        }

        if (kind == "follow")
        {
            return text.Length > 0 ? text : "关注了主播";
        }

        return text;
    }

    private void SetField<T>(ref T field, T value, [CallerMemberName] string? propertyName = null)
    {
        if (EqualityComparer<T>.Default.Equals(field, value))
        {
            return;
        }

        field = value;
        PropertyChanged?.Invoke(this, new PropertyChangedEventArgs(propertyName));
    }
}
