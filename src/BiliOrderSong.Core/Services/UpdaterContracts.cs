namespace BiliOrderSong.Core.Update
{
    public sealed class MirrorOption
    {
        public string Key { get; set; } = "";
        public string Label { get; set; } = "";
        public string Url { get; set; } = "";
        public bool SupportsApi { get; set; }
        public override string ToString() => Label;
    }

    public sealed class ReleaseAsset
    {
        public string Name { get; set; } = "";
        public string Url { get; set; } = "";
        public long Size { get; set; }
    }

    public sealed class ReleaseInfo
    {
        public string Tag { get; set; } = "";
        public string Name { get; set; } = "";
        public string Notes { get; set; } = "";
        public string HtmlUrl { get; set; } = "";
        public List<ReleaseAsset> Assets { get; set; } = new();
        public int? VersionCode { get; set; }
        public string MirrorKey { get; set; } = "";
    }

    public interface IUpdaterService
    {
        IReadOnlyList<MirrorOption> MirrorOptions { get; }
        string DefaultMirrorChoice { get; }
        string NormalizeMirrorChoice(string? choice);
        string DescribeMirrorChoice(string? choice);
        Task<ReleaseInfo?> FetchLatestReleaseAsync(string mirror, CancellationToken ct = default);
        bool IsUpdateAvailable(ReleaseInfo? release);
        ReleaseAsset? PickAsset(ReleaseInfo? release, bool preferZip);
        Task<string> DownloadAssetAsync(ReleaseAsset asset, string destDir, string mirror,
            Action<long, long, double>? progressWithSpeed, CancellationToken ct = default);
        bool StartApplyUpdateAndExit(string downloadedPath);
        string CleanReleaseNotes(string? notes);
    }
}
