using System.Text.Json.Serialization;

namespace BiliOrderSong.Core.Models;

public sealed class SongInfo
{
    [JsonPropertyName("sid")]
    public string Sid { get; set; } = "";

    [JsonPropertyName("name")]
    public string Name { get; set; } = "";

    [JsonPropertyName("artist")]
    public string Artist { get; set; } = "";

    [JsonPropertyName("duration")]
    public double Duration { get; set; }

    [JsonPropertyName("album")]
    public string Album { get; set; } = "";

    [JsonPropertyName("cover_url")]
    public string CoverUrl { get; set; } = "";

    [JsonPropertyName("platform")]
    public string Platform { get; set; } = "wy";

    public SongInfo Clone() => new()
    {
        Sid = Sid, Name = Name, Artist = Artist, Duration = Duration,
        Album = Album, CoverUrl = CoverUrl, Platform = Platform
    };
}
