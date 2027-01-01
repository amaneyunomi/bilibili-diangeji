using System.Collections.ObjectModel;
using BiliOrderSong.Core.Bilibili;
using BiliOrderSong.Core.Config;
using BiliOrderSong.Core.Models;
using BiliOrderSong.Core.Netease;
using BiliOrderSong.Core.Playback;

namespace BiliOrderSong.Core.Playback
{
    public interface IAudioPlayer : IDisposable
    {
        event Action<bool, bool>? StateChanged;
        event Action<double, double>? PositionChanged;
        event Action? PlaybackFinished;
        event Action<string>? ErrorOccurred;

        bool IsPlaying();
        bool IsPaused();
        double PositionSec();
        double DurationSec();
        int Volume();
        void PlayUrl(string url, double durationHintSec = 0);
        void Pause();
        void Resume();
        void Stop();
        void Seek(double positionSec);
        void SetVolume(int volume);
    }
}

namespace BiliOrderSong.Core.Netease
{
    public sealed class NeteaseAccount
    {
        public string UserId { get; set; } = "";
        public string Nickname { get; set; } = "";
        public string AvatarUrl { get; set; } = "";
    }

    public sealed class QrStatusResult
    {
        public string Status { get; set; } = ""; // waiting, scanned, expired, success
        public string Nickname { get; set; } = "";
        public string AvatarUrl { get; set; } = "";
        public NeteaseAccount? User { get; set; }
        public string Cookie { get; set; } = "";
    }

    public interface INeteaseClient
    {
        string GetQrKey();
        string GetQrUrl(string key);
        QrStatusResult CheckQrLogin(string key);
        NeteaseAccount? GetAccount();
        bool IsLoggedIn();
        void Logout();
        List<SongInfo> SearchSong(string keyword, int limit = 5);
        string? GetSongUrl(string songId, string? level = null);
        bool ReportPlay(string songId, double durationMs, int? seconds = null, bool ended = false);
        List<SongInfo> GetSongDetail(IEnumerable<string> songIds);
        List<SongInfo> GetPlaylistTracks(string playlistId, int limit = 200);
        string GetLyric(string songId);
    }
}

namespace BiliOrderSong.Core.Bilibili
{
    public interface IBiliWebLoginClient
    {
        Dictionary<string, string> GetQr(); // returns {auth_code, url, qrcode_key?}
        Dictionary<string, object?> PollQr(string authCode); // keys: status(waiting/scanned/expired/success/confirmed), nickname, avatar_url, mid, url, cookies
        Dictionary<string, string> GetCookies();
        bool IsLoggedIn();
        Dictionary<string, string>? GetAccount(bool force = false);
        void Logout();
        string GetBuvid3();
        string GetMyLiveRoomId();
    }

    public sealed class BiliVideoInfo
    {
        public string Bvid { get; set; } = "";
        public long Cid { get; set; }
        public int P { get; set; } = 1;
        public string Title { get; set; } = "";
        public string OwnerName { get; set; } = "";
        public double Duration { get; set; }
        public string Pic { get; set; } = "";
        public string Artist => string.IsNullOrWhiteSpace(OwnerName) ? "B站UP主" : OwnerName;
        public string CoverUrl => Pic;
    }

    public interface IBiliVideoClient
    {
        BiliVideoInfo Resolve(string text);
        string DownloadAudioLocal(BiliVideoInfo info, string cacheDir, string cookieHeader);
    }

    public interface IBiliDanmakuSource : IDisposable
    {
        event Action<DanmakuMessage>? MessageReceived;
        event Action<string, string>? StatusChanged;
        event Action<string>? LogEmitted;
        bool IsRunning { get; }
        (string State, string Detail) LastStatus { get; }
        void Start();
        void Stop();
    }
}

namespace BiliOrderSong.Core.Obs
{
    public interface IObsOverlayServer : IDisposable
    {
        bool IsRunning { get; }
        string OverlayUrl();
        string DanmakuOverlayUrl();
        void Start();
        void Stop();
        void BroadcastState(Dictionary<string, object?> state);
        void BroadcastNotice(string text, string level = "info");
        void BroadcastDanmaku(DanmakuMessage msg, Dictionary<string, object?>? style = null);
    }
}

namespace BiliOrderSong.Core.Services
{
    public interface IOrderSongService : IDisposable
    {
        event Action<List<OrderItem>>? QueueChanged;
        event Action<OrderItem?>? NowPlayingChanged;
        event Action<string, string>? DanmakuStatusChanged;
        event Action<DanmakuMessage>? DanmakuMessageReceived;
        event Action<DanmakuMessage>? DanmakuFeedReceived;
        event Action<Dictionary<string, object?>>? LoginStatusChanged;
        event Action<Dictionary<string, object?>>? BiliLoginStatusChanged;
        event Action<int>? VolumeChanged;
        event Action<string, string>? NoticeEmitted;
        event Action<string>? LogAppended;
        event Action<string>? LyricLineChanged;
        event Action<double, double>? PositionChanged;

        ConfigStore Store { get; }
        AppConfig Config { get; }
        OrderItem? CurrentItem { get; }
        string LyricLine { get; }
        bool IsLoggedIn();
        bool BiliIsLoggedIn();
        bool DanmakuConnected();
        (string State, string Detail) DanmakuState();
        IAudioPlayer Player { get; }

        void Start();
        void Stop();
        void ConnectDanmaku();
        void DisconnectDanmaku();
        void HandleDanmakuMessage(DanmakuMessage msg);

        void ManualOrder(string keyword, string uid = "manual", string uname = "主播手动点歌");
        void SubmitOrder(string keyword, string uid, string uname, bool isAdmin = false);
        void SubmitBiliVideoOrder(string rawArg, string uid, string uname, bool isAdmin = false);
        void SkipCurrent();
        void Pause();
        void Resume();
        void PauseOrResume();
        int GetVolume();
        int SetVolume(int volume);
        void RemoveQueueItem(string orderId);
        void ClearQueue();
        void RefreshIdlePlaylist();

        Dictionary<string, string>? CheckLoginNow();
        Dictionary<string, string>? CheckBiliLoginNow();
        Dictionary<string, string>? GetBiliCookies();
        IBiliWebLoginClient BiliLogin { get; }
        INeteaseClient Netease { get; }

        string OverlayUrl();
        string DanmakuOverlayUrl();
        string ObsOverlayUrl();
        void RestartObs();
        Dictionary<string, object?> OverlayState();

        (List<Dictionary<string, object?>> Users, List<Dictionary<string, object?>> Songs) GetHistory();
        void AddUserBlacklist(string uid, string uname = "");
        void RemoveUserBlacklist(string uid);
        void AddSongBlacklist(string sid, string name = "");
        void RemoveSongBlacklist(string sid);
    }

    public static class CommandRules
    {
        public static string? ExtractSongId(string? text)
        {
            var raw = (text ?? "").Trim();
            if (raw.Length == 0) return null;
            if (System.Text.RegularExpressions.Regex.IsMatch(raw, @"^\d{4,20}$")) return raw;
            var m = System.Text.RegularExpressions.Regex.Match(raw, @"[?&#]id=(\d{4,20})(?:\D|$)");
            if (m.Success && System.Text.RegularExpressions.Regex.IsMatch(raw.ToLowerInvariant(),
                @"(?:music\.163\.com/(?:#/|m/)?song(?:[/?#&]|$)|(?:^|\s)id\s*=)"))
                return m.Groups[1].Value;
            m = System.Text.RegularExpressions.Regex.Match(raw, @"music\.163\.com/(?:#/)?song/(\d{4,20})",
                System.Text.RegularExpressions.RegexOptions.IgnoreCase);
            if (m.Success) return m.Groups[1].Value;
            m = System.Text.RegularExpressions.Regex.Match(raw, @"(?:^|\s)(?:id|歌曲id|songid)[:=：]\s*(\d{4,20})(?:\s|$)",
                System.Text.RegularExpressions.RegexOptions.IgnoreCase);
            return m.Success ? m.Groups[1].Value : null;
        }
    }
}
