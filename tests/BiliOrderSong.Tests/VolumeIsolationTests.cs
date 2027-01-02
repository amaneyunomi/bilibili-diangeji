using NAudio.CoreAudioApi;
using NAudio.Wave;
using NAudio.Wave.SampleProviders;
using BiliOrderSong.Core.Playback;
using Xunit;

namespace BiliOrderSong.Tests;

public class VolumeIsolationTests
{
    [Fact]
    public void SoftwareVolume_DoesNotChangeWindowsVolumeReading()
    {
        if (!OperatingSystem.IsWindows()) return;
        string wavPath = Path.Combine(Path.GetTempPath(), "bos_volume_test_" + Guid.NewGuid().ToString("N")[..6] + ".wav");
        try
        {
            using (var writer = new WaveFileWriter(wavPath, new WaveFormat(44100, 16, 2)))
            {
                var samples = new float[44100 * 4];
                for (int i = 0; i < samples.Length; i++)
                    samples[i] = (float)(0.4 * Math.Sin(2 * Math.PI * 440 * i / 44100.0));
                writer.WriteSamples(samples, 0, samples.Length);
            }

            using var player = new AudioPlayer();
            player.PlayUrl(wavPath);
            Thread.Sleep(1500);
            Assert.True(player.IsPlaying(), "player should be playing test audio");

            float? mixerBefore = TryReadWindowsSessionVolume();
            Assert.True(mixerBefore.HasValue, "Windows volume mixer session should be present while playing");

            player.SetVolume(15);
            Assert.Equal(15, player.Volume());
            Thread.Sleep(800);
            player.SetVolume(95);
            Assert.Equal(95, player.Volume());
            Thread.Sleep(800);
            float? mixerAfter = TryReadWindowsSessionVolumeValue();

            player.Stop();
            Assert.True(mixerAfter.HasValue, "session volume after not readable");
            Assert.Equal(mixerBefore.Value, mixerAfter!.Value, 3);
        }
        finally
        {
            try { File.Delete(wavPath); } catch { }
        }
    }

    private static float? TryReadWindowsSessionVolume()
    {
        try
        {
            using var enumerator = new MMDeviceEnumerator();
            using var device = enumerator.GetDefaultAudioEndpoint(DataFlow.Render, Role.Multimedia);
            var manager = device.AudioSessionManager;
            manager.RefreshSessions();
            int pid = Environment.ProcessId;
            var sessions = manager.Sessions;
            for (int i = 0; i < sessions.Count; i++)
            {
                var session = sessions[i];
                if (session.GetProcessID == pid)
                    return session.SimpleAudioVolume.Volume;
            }
            return null;
        }
        catch { return null; }
    }
    private static float? TryReadWindowsSessionVolumeValue() => TryReadWindowsSessionVolume();

    [Fact]
    public void VolumeSampleProvider_ScalesSamplesInMemory()
    {
        var path = Path.Combine(Path.GetTempPath(), "bos_vol_scale_" + Guid.NewGuid().ToString("N")[..6] + ".wav");
        try
        {
            using (var writer = new WaveFileWriter(path, new WaveFormat(44100, 16, 1)))
                writer.WriteSamples(Enumerable.Repeat(0.5f, 44100).ToArray(), 0, 44100);
            using var reader = new AudioFileReader(path);
            var vp = new VolumeSampleProvider(reader.ToSampleProvider()) { Volume = 0.2f };
            var buf = new float[4096];
            int read = vp.Read(buf, 0, buf.Length);
            Assert.True(read > 0);
            Assert.Equal(0.1f, buf[10], 2);
        }
        finally { try { File.Delete(path); } catch { } }
    }

    [Fact]
    public void ObsOverlay_HidesTopStatusBar()
    {
        var coreAsm = typeof(BiliOrderSong.Core.Obs.ObsOverlayServer).Assembly;
        using var stream = coreAsm.GetManifestResourceStream("BiliOrderSong.Core.Obs.static.overlay.html")!;
        Assert.NotNull(stream);
        using var reader = new StreamReader(stream);
        string html = reader.ReadToEnd();
        Assert.Contains(".topbar {\n    display: none !important;", html.Replace("\r\n", "\n"));
    }
}
