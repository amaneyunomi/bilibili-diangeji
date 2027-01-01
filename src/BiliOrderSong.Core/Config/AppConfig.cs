using System.Text.Json;
using System.Text.Json.Serialization;

namespace BiliOrderSong.Core.Config;

public sealed class AppConfig
{
    [JsonPropertyName("danmaku_mode")] public string DanmakuMode { get; set; } = "web";
    [JsonPropertyName("bili_live_room_id")] public string BiliLiveRoomId { get; set; } = "";
    [JsonPropertyName("access_key_id")] public string AccessKeyId { get; set; } = "";
    [JsonPropertyName("access_key_secred")] public string AccessKeySecred { get; set; } = "";
    [JsonPropertyName("app_id")] public long AppId { get; set; } = 1711708120386L;
    [JsonPropertyName("room_code")] public string RoomCode { get; set; } = "";
    [JsonPropertyName("admin_uids")] public List<string> AdminUids { get; set; } = new();
    [JsonPropertyName("user_max_order")] public int UserMaxOrder { get; set; } = 3;
    [JsonPropertyName("global_max_order")] public int GlobalMaxOrder { get; set; } = 20;
    [JsonPropertyName("order_max_duration")] public int OrderMaxDuration { get; set; } = 600;
    [JsonPropertyName("over_limit_skip")] public int OverLimitSkip { get; set; } = 0;
    [JsonPropertyName("command_order")] public string CommandOrder { get; set; } = "点歌";
    [JsonPropertyName("command_bili_video")] public string CommandBiliVideo { get; set; } = "点播";
    [JsonPropertyName("command_skip")] public string CommandSkip { get; set; } = "切歌";
    [JsonPropertyName("command_pause")] public string CommandPause { get; set; } = "暂停";
    [JsonPropertyName("command_resume")] public string CommandResume { get; set; } = "播放";
    [JsonPropertyName("idle_playlist_id")] public string IdlePlaylistId { get; set; } = "";
    [JsonPropertyName("idle_play_random")] public bool IdlePlayRandom { get; set; } = false;
    [JsonPropertyName("play_quality")] public string PlayQuality { get; set; } = "standard";
    [JsonPropertyName("netease_scrobble")] public bool NeteaseScrobble { get; set; } = false;
    [JsonPropertyName("auto_check_update")] public bool AutoCheckUpdate { get; set; } = true;
    [JsonPropertyName("update_mirror")] public string UpdateMirror { get; set; } = "自动选择";
    [JsonPropertyName("volume")] public int Volume { get; set; } = 80;
    [JsonPropertyName("user_blacklist")] public List<Dictionary<string, string>> UserBlacklist { get; set; } = new();
    [JsonPropertyName("song_blacklist")] public List<Dictionary<string, string>> SongBlacklist { get; set; } = new();
    [JsonPropertyName("obs_host")] public string ObsHost { get; set; } = "127.0.0.1";
    [JsonPropertyName("obs_port")] public int ObsPort { get; set; } = 8000;
    [JsonPropertyName("obs_enabled")] public bool ObsEnabled { get; set; } = true;
    [JsonPropertyName("overlay_max_items")] public int OverlayMaxItems { get; set; } = 8;
    [JsonPropertyName("dm_style")] public string DmStyle { get; set; } = "minimal";
    [JsonPropertyName("dm_font_size")] public int DmFontSize { get; set; } = 16;
    [JsonPropertyName("dm_name_color")] public string DmNameColor { get; set; } = "#ffe600";
    [JsonPropertyName("dm_text_color")] public string DmTextColor { get; set; } = "#ffffff";
    [JsonPropertyName("dm_bg_color")] public string DmBgColor { get; set; } = "#555555";
    [JsonPropertyName("dm_bg_opacity")] public int DmBgOpacity { get; set; } = 55;
    [JsonPropertyName("dm_stroke")] public bool DmStroke { get; set; } = true;
    [JsonPropertyName("dm_header_auto_hide")] public bool DmHeaderAutoHide { get; set; } = false;
    [JsonPropertyName("dm_duration")] public int DmDuration { get; set; } = 25;
    [JsonPropertyName("dm_overlay_geometry")] public string DmOverlayGeometry { get; set; } = "";
    [JsonPropertyName("dm_overlay_stay_on_top")] public bool DmOverlayStayOnTop { get; set; } = true;
    [JsonPropertyName("dm_overlay_locked")] public bool DmOverlayLocked { get; set; } = false;
    [JsonPropertyName("dm_overlay_click_through")] public bool DmOverlayClickThrough { get; set; } = false;
}

public sealed class ConfigStore
{
    private readonly object _lock = new();
    private static readonly JsonSerializerOptions JsonOpts = new()
    {
        WriteIndented = true,
        Encoder = System.Text.Encodings.Web.JavaScriptEncoder.UnsafeRelaxedJsonEscaping,
        PropertyNameCaseInsensitive = true
    };

    public string DataDir { get; }
    public string ConfigPath => Path.Combine(DataDir, "config.json");
    public AppConfig Config { get; private set; }

    public static string DefaultDataDir()
    {
        var overrideDir = Environment.GetEnvironmentVariable("BILI_ORDER_DATA_DIR");
        if (!string.IsNullOrWhiteSpace(overrideDir)) return overrideDir;
        var appData = Environment.GetFolderPath(Environment.SpecialFolder.ApplicationData);
        return Path.Combine(appData, "BiliOrderSong");
    }

    public ConfigStore(string? dataDir = null)
    {
        DataDir = dataDir ?? DefaultDataDir();
        Directory.CreateDirectory(DataDir);
        Config = Load();
    }

    public AppConfig Load()
    {
        lock (_lock)
        {
            AppConfig cfg = new();
            try
            {
                if (File.Exists(ConfigPath))
                {
                    var json = File.ReadAllText(ConfigPath);
                    using var doc = JsonDocument.Parse(json);
                    var root = doc.RootElement;
                    cfg = DeserializeCompat(root);
                }
            }
            catch
            {
                cfg = new AppConfig();
            }
            Normalize(cfg);
            Config = cfg;
            return cfg;
        }
    }

    private static AppConfig DeserializeCompat(JsonElement root)
    {
        var cfg = new AppConfig();
        foreach (var prop in typeof(AppConfig).GetProperties())
        {
            var attr = prop.GetCustomAttributes(typeof(JsonPropertyNameAttribute), true)
                .Cast<JsonPropertyNameAttribute>().FirstOrDefault();
            var key = attr?.Name ?? prop.Name;
            if (!root.TryGetProperty(key, out var el)) continue;
            try
            {
                if (prop.PropertyType == typeof(string))
                {
                    prop.SetValue(cfg, el.ValueKind == JsonValueKind.String ? el.GetString() : el.ToString());
                }
                else if (prop.PropertyType == typeof(int))
                {
                    if (el.ValueKind == JsonValueKind.Number && el.TryGetInt32(out var iv)) prop.SetValue(cfg, iv);
                    else if (el.ValueKind == JsonValueKind.String && int.TryParse(el.GetString(), out var sv)) prop.SetValue(cfg, sv);
                }
                else if (prop.PropertyType == typeof(long))
                {
                    if (el.ValueKind == JsonValueKind.Number && el.TryGetInt64(out var lv)) prop.SetValue(cfg, lv);
                    else if (el.ValueKind == JsonValueKind.String && long.TryParse(el.GetString(), out var sl)) prop.SetValue(cfg, sl);
                }
                else if (prop.PropertyType == typeof(bool))
                {
                    if (el.ValueKind is JsonValueKind.True or JsonValueKind.False) prop.SetValue(cfg, el.GetBoolean());
                    else if (el.ValueKind == JsonValueKind.String) prop.SetValue(cfg, el.GetString()?.ToLowerInvariant() is "true" or "1");
                }
                else if (prop.Name == nameof(AppConfig.AdminUids))
                {
                    if (el.ValueKind == JsonValueKind.String)
                        prop.SetValue(cfg, (el.GetString() ?? "").Replace("，", ",").Replace(" ", ",").Split(',')
                            .Select(s => s.Trim()).Where(s => s.Length > 0).ToList());
                    else if (el.ValueKind == JsonValueKind.Array)
                        prop.SetValue(cfg, el.EnumerateArray().Select(x => x.ToString().Trim()).Where(s => s.Length > 0).ToList());
                }
                else if (prop.PropertyType.IsGenericType && prop.GetValue(cfg) != null)
                {
                    if (el.ValueKind == JsonValueKind.Array)
                        prop.SetValue(cfg, JsonSerializer.Deserialize(el.GetRawText(), prop.PropertyType, JsonOpts));
                }
            }
            catch { }
        }
        return cfg;
    }

    public static AppConfig Normalize(AppConfig cfg)
    {
        cfg.DanmakuMode = cfg.DanmakuMode?.Trim().ToLowerInvariant() == "open" ? "open" : "web";
        cfg.BiliLiveRoomId = (cfg.BiliLiveRoomId ?? "").Trim();
        cfg.UserMaxOrder = Math.Max(1, cfg.UserMaxOrder);
        cfg.GlobalMaxOrder = Math.Max(1, cfg.GlobalMaxOrder);
        cfg.OrderMaxDuration = Math.Max(0, cfg.OrderMaxDuration);
        cfg.OverLimitSkip = Math.Max(0, cfg.OverLimitSkip);
        cfg.Volume = Math.Clamp(cfg.Volume, 0, 100);
        if (cfg.ObsPort <= 0) cfg.ObsPort = 8000;
        cfg.DmStyle = "minimal";
        cfg.DmFontSize = Math.Clamp(cfg.DmFontSize, 10, 36);
        cfg.DmBgOpacity = Math.Clamp(cfg.DmBgOpacity, 0, 100);
        cfg.DmDuration = Math.Clamp(cfg.DmDuration, 0, 600);
        cfg.AdminUids ??= new List<string>();
        cfg.UserBlacklist ??= new List<Dictionary<string, string>>();
        cfg.SongBlacklist ??= new List<Dictionary<string, string>>();
        if (string.IsNullOrWhiteSpace(cfg.CommandOrder)) cfg.CommandOrder = "点歌";
        if (string.IsNullOrWhiteSpace(cfg.CommandBiliVideo)) cfg.CommandBiliVideo = "点播";
        if (string.IsNullOrWhiteSpace(cfg.CommandSkip)) cfg.CommandSkip = "切歌";
        if (string.IsNullOrWhiteSpace(cfg.CommandPause)) cfg.CommandPause = "暂停";
        if (string.IsNullOrWhiteSpace(cfg.CommandResume)) cfg.CommandResume = "播放";
        if (string.IsNullOrWhiteSpace(cfg.UpdateMirror)) cfg.UpdateMirror = "自动选择";
        return cfg;
    }

    public void Save()
    {
        lock (_lock)
        {
            Normalize(Config);
            var tmp = ConfigPath + ".tmp";
            File.WriteAllText(tmp, JsonSerializer.Serialize(Config, JsonOpts));
            File.Move(tmp, ConfigPath, true);
        }
    }

    public T ReadJson<T>(string filename, T fallback = default!)
    {
        try
        {
            var path = Path.Combine(DataDir, filename);
            if (!File.Exists(path)) return fallback;
            return JsonSerializer.Deserialize<T>(File.ReadAllText(path), JsonOpts) ?? fallback;
        }
        catch
        {
            return fallback;
        }
    }

    public void WriteJson<T>(string filename, T value)
    {
        lock (_lock)
        {
            var path = Path.Combine(DataDir, filename);
            var tmp = path + ".tmp";
            File.WriteAllText(tmp, JsonSerializer.Serialize(value, JsonOpts));
            File.Move(tmp, path, true);
        }
    }
}
