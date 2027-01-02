using NAudio.Wave;
using NAudio.Wave.SampleProviders;
using NAudio.MediaFoundation;
using System.Text;

namespace BiliOrderSong.Core.Playback;

public sealed class AudioPlayer : IAudioPlayer
{
    public event Action<bool, bool>? StateChanged;
    public event Action<double, double>? PositionChanged;
    public event Action? PlaybackFinished;
    public event Action<string>? ErrorOccurred;

    private readonly object _lock = new();
    private WaveOutEvent? _output;
    private WaveStream? _reader;
    private VolumeSampleProvider? _volumeProvider;
    private double _readerTotalSeconds;
    private Timer? _pollTimer;
    private Timer? _watchdogTimer;
    private string _activeUrl = "";
    private bool _manualStop;
    private bool _pauseRequested;
    private bool _hasStartedPlayback;
    private int _playSeq;
    private int _volume = 80;
    private bool _disposed;
    private bool _lastPlaying;
    private bool _lastPaused;
    private bool _mixerVolumeNormalized;

    public AudioPlayer()
    {
        try { MediaFoundationApi.Startup(); } catch { }
    }

    public void PlayUrl(string url, double durationHintSec = 0)
    {
        if (_disposed) return;
        try { MediaFoundationApi.Startup(); } catch { }
        int seq;
        lock (_lock)
        {
            _playSeq++;
            seq = _playSeq;
            _manualStop = true;
            _pauseRequested = false;
            _hasStartedPlayback = false;
            _watchdogTimer?.Dispose();
            _watchdogTimer = null;
            StopInternalLocked();
            _activeUrl = url;
        }

        Task.Run(() =>
        {
            try
            {
                // For remote streams, download to a local temp cache file first for reliable seek/pause/end detection.
                // If URL is already a local file path or file:// URI, play directly.
                string source = ResolveToPlayablePath(url);
                lock (_lock)
                {
                    if (seq != _playSeq || _disposed) return;
                    _manualStop = false;
                    _pauseRequested = false;
                    _hasStartedPlayback = false;
                    StartSourceLocked(source, durationHintSec, seq);
                }
            }
            catch (Exception ex)
            {
                lock (_lock)
                {
                    if (seq != _playSeq) return;
                }
                ErrorOccurred?.Invoke(ex.Message);
            }
        });
    }

    public static string ResolveToPlayablePath(string url)
    {
        if (url.StartsWith("file://", StringComparison.OrdinalIgnoreCase))
            return new Uri(url).LocalPath;
        if (File.Exists(url)) return Path.GetFullPath(url);
        if (url.StartsWith("http://", StringComparison.OrdinalIgnoreCase) ||
            url.StartsWith("https://", StringComparison.OrdinalIgnoreCase))
        {
            var cacheDir = Path.Combine(Path.GetTempPath(), "BiliOrderSong_AudioStreamCache");
            Directory.CreateDirectory(cacheDir);
            string ext = ".mp3";
            var pathPart = url.Split('?')[0];
            if (pathPart.EndsWith(".m4a", StringComparison.OrdinalIgnoreCase) ||
                pathPart.EndsWith(".m4s", StringComparison.OrdinalIgnoreCase)) ext = ".m4a";
            else if (pathPart.EndsWith(".flac", StringComparison.OrdinalIgnoreCase)) ext = ".flac";
            string hash = Convert.ToHexString(System.Security.Cryptography.MD5.HashData(Encoding.UTF8.GetBytes(url)))[..16].ToLowerInvariant();
            string target = Path.Combine(cacheDir, hash + ext);
            if (File.Exists(target) && new FileInfo(target).Length > 1024) return target;
            string tmp = target + ".tmp";
            using (var http = new HttpClient(new HttpClientHandler
            {
                AutomaticDecompression = System.Net.DecompressionMethods.None
            }) { Timeout = TimeSpan.FromSeconds(45) })
            {
                http.DefaultRequestHeaders.TryAddWithoutValidation("User-Agent", "Mozilla/5.0 (Windows NT 10.0; Win64; x64)");
                using var resp = http.GetAsync(url, HttpCompletionOption.ResponseHeadersRead).GetAwaiter().GetResult();
                resp.EnsureSuccessStatusCode();
                var enc = resp.Content.Headers.ContentDisposition?.FileName;
                using var input = resp.Content.ReadAsStreamAsync().GetAwaiter().GetResult();
                using (var fs = File.Create(tmp))
                {
                    input.CopyTo(fs, 65536);
                }
            }
            File.Move(tmp, target, true);
            // Trim cache to last 40 files
            var files = new DirectoryInfo(cacheDir).GetFiles("*.*").OrderByDescending(f => f.LastWriteTimeUtc).Skip(40);
            foreach (var f in files) { try { f.Delete(); } catch { } }
            return target;
        }
        return url;
    }

    private void StartSourceLocked(string source, double durationHintSec, int seq)
    {
        try
        {
            // Apply software volume in memory on PCM samples instead of WaveOutEvent.Volume (waveOutSetVolume).
            // waveOutSetVolume modifies the Windows Volume Mixer per-app session; sample scaling never touches it.
            WaveStream reader;
            try { reader = new AudioFileReader(source); }
            catch
            {
                var mf = new MediaFoundationReader(source);
                mf.CurrentTime = TimeSpan.Zero;
                reader = mf;
            }
            reader.CurrentTime = TimeSpan.Zero;
            _reader = reader;
            _readerTotalSeconds = reader.TotalTime.TotalSeconds;
            var volumeProvider = new VolumeSampleProvider(reader.ToSampleProvider())
            {
                Volume = (float)Math.Clamp(_volume, 0, 100) / 100f
            };
            _volumeProvider = volumeProvider;

            var output = new WaveOutEvent { DesiredLatency = 120 };
            // Keep WaveOutEvent.Volume at default 1.0 so waveOutSetVolume is never called.
            output.Init(volumeProvider);
            _output = output;
            RestoreMixerVolumeOnce();

            output.PlaybackStopped += (s, e) =>
            {
                lock (_lock)
                {
                    if (seq != _playSeq || _manualStop || _disposed) return;
                    if (!_hasStartedPlayback && e.Exception != null)
                    {
                        _ = Task.Run(() => ErrorOccurred?.Invoke(e.Exception.Message));
                        return;
                    }
                    _manualStop = true;
                }
                StopPolling();
                _ = Task.Delay(150).ContinueWith(_ =>
                {
                    lock (_lock)
                    {
                        if (seq != _playSeq || _disposed) return;
                    }
                    PlaybackFinished?.Invoke();
                });
            };

            output.Play();
            _pollTimer?.Dispose();
            _pollTimer = new Timer(_ => OnPollTick(seq), null, 250, 400);
            _watchdogTimer?.Dispose();
            _watchdogTimer = new Timer(_ =>
            {
                lock (_lock)
                {
                    if (seq != _playSeq || _manualStop || _hasStartedPlayback || _disposed) return;
                }
                ErrorOccurred?.Invoke("音频加载超时，自动尝试下一首");
            }, null, 25000, System.Threading.Timeout.Infinite);
        }
        catch (Exception ex)
        {
            _ = Task.Run(() => ErrorOccurred?.Invoke("音频解码失败: " + ex.Message));
        }
    }

    private void OnPollTick(int seq)
    {
        double pos = 0, dur = 0;
        bool playing = false, paused = false;
        lock (_lock)
        {
            if (seq != _playSeq || _disposed || _reader == null || _output == null) return;
            try
            {
                pos = _reader.CurrentTime.TotalSeconds;
                dur = _reader.TotalTime.TotalSeconds;
                if (dur <= 0) dur = _readerTotalSeconds;
            }
            catch { }
            if (_output.PlaybackState == PlaybackState.Playing)
            {
                playing = true;
                if (!_hasStartedPlayback)
                {
                    _hasStartedPlayback = true;
                    _watchdogTimer?.Dispose();
                    _watchdogTimer = null;
                }
                if (_pauseRequested)
                {
                    _output.Pause();
                    paused = true;
                    playing = false;
                }
            }
            else if (_output.PlaybackState == PlaybackState.Paused)
            {
                paused = true;
            }
            if (playing != _lastPlaying || paused != _lastPaused)
            {
                _lastPlaying = playing;
                _lastPaused = paused;
                _ = Task.Run(() => StateChanged?.Invoke(playing, paused));
            }
        }
        PositionChanged?.Invoke(pos, dur);
    }

    private void StopInternalLocked()
    {
        StopPolling();
        try { _output?.Stop(); } catch { }
        try { _output?.Dispose(); } catch { }
        try { _reader?.Dispose(); } catch { }
        _output = null;
        _reader = null;
        _volumeProvider = null;
        _lastPlaying = false;
        _lastPaused = false;
    }

    private void StopPolling()
    {
        _pollTimer?.Dispose();
        _pollTimer = null;
        _watchdogTimer?.Dispose();
        _watchdogTimer = null;
    }

    public void Pause()
    {
        int seq;
        lock (_lock)
        {
            _pauseRequested = true;
            seq = _playSeq;
            try { _output?.Pause(); } catch { }
        }
        // Enforce pause after buffering too
        Task.Delay(200).ContinueWith(_ =>
        {
            lock (_lock)
            {
                if (seq != _playSeq || !_pauseRequested || _disposed) return;
                try { _output?.Pause(); } catch { }
            }
            OnPollTick(seq);
        });
        Task.Delay(600).ContinueWith(_ =>
        {
            lock (_lock)
            {
                if (seq != _playSeq || !_pauseRequested || _disposed) return;
                try { _output?.Pause(); } catch { }
            }
            OnPollTick(seq);
        });
    }

    public void Resume()
    {
        lock (_lock)
        {
            _pauseRequested = false;
            if (string.IsNullOrEmpty(_activeUrl) || _manualStop || _output == null || _disposed) return;
            if (_output.PlaybackState != PlaybackState.Playing)
            {
                try { _output.Play(); } catch { }
            }
        }
    }

    public void Stop()
    {
        lock (_lock)
        {
            _playSeq++;
            _manualStop = true;
            _pauseRequested = false;
            _hasStartedPlayback = false;
            _activeUrl = "";
            StopInternalLocked();
        }
        StateChanged?.Invoke(false, false);
        PositionChanged?.Invoke(0, 0);
    }

    private void RestoreMixerVolumeOnce()
    {
        if (_mixerVolumeNormalized || !OperatingSystem.IsWindows()) return;
        _mixerVolumeNormalized = true;
        try
        {
            using var enumerator = new NAudio.CoreAudioApi.MMDeviceEnumerator();
            using var device = enumerator.GetDefaultAudioEndpoint(NAudio.CoreAudioApi.DataFlow.Render, NAudio.CoreAudioApi.Role.Multimedia);
            var sessions = device.AudioSessionManager.Sessions;
            int pid = Environment.ProcessId;
            for (int i = 0; i < sessions.Count; i++)
            {
                var session = sessions[i];
                if (session.GetProcessID == (uint)pid)
                    session.SimpleAudioVolume.Volume = 1.0f;
            }
        }
        catch { }
    }

    public void Seek(double positionSec)
    {
        lock (_lock)
        {
            if (_reader == null) return;
            var target = Math.Max(0, positionSec);
            var max = _reader.TotalTime.TotalSeconds > 0 ? _reader.TotalTime.TotalSeconds : target;
            try { _reader.CurrentTime = TimeSpan.FromSeconds(Math.Min(target, max)); } catch { }
        }
    }

    public void SetVolume(int volume)
    {
        lock (_lock)
        {
            _volume = Math.Clamp(volume, 0, 100);
            if (_volumeProvider != null) _volumeProvider.Volume = _volume / 100f;
        }
    }

    public int Volume() { lock (_lock) return _volume; }
    public bool IsPlaying()
    {
        lock (_lock) return !_disposed && _output?.PlaybackState == PlaybackState.Playing && !_pauseRequested;
    }
    public bool IsPaused()
    {
        lock (_lock) return !_disposed && (_output?.PlaybackState == PlaybackState.Paused || (_pauseRequested && _output != null));
    }
    public double PositionSec()
    {
        lock (_lock) return _reader?.CurrentTime.TotalSeconds ?? 0;
    }
    public double DurationSec()
    {
        lock (_lock) return _reader?.TotalTime.TotalSeconds ?? 0;
    }

    public void Dispose()
    {
        lock (_lock)
        {
            if (_disposed) return;
            _disposed = true;
            _playSeq++;
            _manualStop = true;
            StopInternalLocked();
        }
    }
}

