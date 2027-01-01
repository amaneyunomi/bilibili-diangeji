using System.Text.Json.Serialization;

namespace BiliOrderSong.Core.Models;

public sealed class DanmakuMessage
{
    [JsonPropertyName("uid")]
    public string Uid { get; set; } = "";

    [JsonPropertyName("uname")]
    public string Uname { get; set; } = "";

    [JsonPropertyName("msg")]
    public string Msg { get; set; } = "";

    [JsonPropertyName("is_admin")]
    public bool IsAdmin { get; set; }

    [JsonPropertyName("timestamp")]
    public double Timestamp { get; set; } = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds() / 1000.0;

    [JsonPropertyName("kind")]
    public string Kind { get; set; } = "danmaku";

    [JsonPropertyName("price")]
    public double Price { get; set; }

    [JsonPropertyName("gift_num")]
    public int GiftNum { get; set; }

    [JsonPropertyName("gift_name")]
    public string GiftName { get; set; } = "";

    [JsonPropertyName("guard_level")]
    public int GuardLevel { get; set; }

    [JsonPropertyName("medal_name")]
    public string MedalName { get; set; } = "";

    [JsonPropertyName("medal_level")]
    public int MedalLevel { get; set; }

    [JsonPropertyName("medal_color")]
    public string MedalColor { get; set; } = "";

    [JsonPropertyName("user_level")]
    public int UserLevel { get; set; }

    [JsonPropertyName("is_vip")]
    public bool IsVip { get; set; }

    [JsonPropertyName("is_room_admin")]
    public bool IsRoomAdmin { get; set; }

    [JsonPropertyName("color")]
    public string Color { get; set; } = "";
}
