using System.Text.Json.Serialization;

namespace BiliOrderSong.Core.Models;

public sealed class OrderItem
{
    [JsonPropertyName("order_id")]
    public string OrderId { get; set; } = Guid.NewGuid().ToString("N")[..12];

    [JsonPropertyName("uid")]
    public string Uid { get; set; } = "0";

    [JsonPropertyName("uname")]
    public string Uname { get; set; } = "";

    [JsonPropertyName("is_idle")]
    public bool IsIdle => Uid == "0";

    [JsonPropertyName("created_at")]
    public double CreatedAt { get; set; } = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds() / 1000.0;

    [JsonPropertyName("song")]
    public SongInfo Song { get; set; } = new();
}
