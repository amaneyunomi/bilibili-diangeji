using System.Buffers.Binary;
using System.Globalization;
using System.Numerics;
using System.Security.Cryptography;
using System.Text;
using BiliOrderSong.Core.Netease;

namespace BiliOrderSong.Core.Crypto;

public static class NcblEncoder
{
    private static readonly BigInteger Mod = BigInteger.Parse(
        "0FD90BD466FF9BC8A3FEC2FBCF263B90D5C564879FA5D7AAB89B31C1D5CB4139",
        NumberStyles.AllowHexSpecifier);

    private const string EapiUserAgent =
        "Mozilla/5.0 (Windows NT 10.0; WOW64) AppleWebKit/537.36 " +
        "(KHTML, like Gecko) Safari/537.36 Chrome/91.0.4472.164 " +
        "NeteaseMusicDesktop/3.1.17.204416";

    public static byte[] EncodeNcbl(
        byte[] meta,
        byte[] body,
        byte[] key,
        byte[] uuid,
        int seq)
    {
        if (uuid.Length != 16) throw new ArgumentException("uuid 必须为 16 字节", nameof(uuid));
        var length = body.Length;
        if (length + 10 > 32768 || meta.Length > 65461)
        {
            throw new ArgumentException("Record too large");
        }

        var packed = ZstdRawFrame(body);
        var keyBytes = new byte[32];
        Array.Copy(key, keyBytes, Math.Min(key.Length, 32));
        keyBytes[0] = Math.Min(keyBytes[0], (byte)162);
        var keyInteger = new BigInteger(keyBytes, isUnsigned: true, isBigEndian: true);
        var value = keyInteger;
        for (var round = 0; round < 16; round++)
        {
            value = (value * value) % Mod;
        }
        var wrappedInteger = (value * keyInteger) % Mod;
        var wrapped = ToFixedBigEndian(wrappedInteger, 32);

        var nonce = uuid.AsSpan(0, 12).ToArray();
        var counter = BinaryPrimitives.ReadUInt32LittleEndian(uuid.AsSpan(12, 4)) >> 2;
        var encryptedMeta = ChaCha20Xor(wrapped, nonce, counter, meta);
        var encryptedBody = ChaCha20Xor(keyBytes, nonce, counter, packed);

        using var stream = new MemoryStream(meta.Length + packed.Length + 128);
        WriteAscii(stream, "NCBL");
        WriteLe(stream, 3, 4);
        WriteLe(stream, 74 + meta.Length, 2);
        stream.Write(uuid, 0, 16);
        stream.Write(wrapped, 0, 32);
        WriteLe(stream, seq, 4);
        WriteLe(stream, seq, 4);
        WriteLe(stream, packed.Length + 6, 4);
        WriteLe(stream, 0x4343, 2);
        WriteLe(stream, meta.Length, 2);
        stream.Write(encryptedMeta, 0, encryptedMeta.Length);
        WriteLe(stream, packed.Length, 2);
        WriteLe(stream, seq, 4);
        stream.Write(encryptedBody, 0, encryptedBody.Length);
        return stream.ToArray();
    }

    public static (string Line, Dictionary<string, object?> Record) BuildPlayRecord(
        string songId,
        double durationMs,
        string quality = "exhigh",
        int fee = 0,
        int? seconds = null,
        bool ended = false,
        long? timestampMs = null)
    {
        var level = string.IsNullOrEmpty(quality) ? "exhigh" : quality;
        var sid = songId;
        var start = seconds is null;
        var milliseconds = timestampMs ?? DateTimeOffset.UtcNow.ToUnixTimeMilliseconds();
        var reference = $"[F:63][{milliseconds}#{(start ? "933" : "616")}#3.1.17#204416#c9156c3][e][2]";
        var indexes = start ? new[] { 18, 12, 0, 5, 0 } : new[] { 87, 81, 75, 69, 63 };
        var referenceList = indexes.Select(index => $"[F:26][s][{index}][_ai]").ToList();
        if (start)
        {
            referenceList[2] = reference +
                "[8][cell_pc_main_tab_entrance:6|page_pc_main_tab][我喜欢的音乐:spm::|:::]";
        }
        var bitrate = level switch
        {
            "standard" => 128,
            "higher" => 192,
            "exhigh" => 320,
            _ => 999,
        };
        var resourceSeconds = Math.Max(0L, (long)Math.Truncate((durationMs / 1000.0)));
        var addRefer = reference + (start
            ? $"[23][cell_pc_songlist_song:2|page_pc_songlist_songflow|page_mine_like_music][{sid}:song:x:x|:::|{sid}:list::]"
            : $"[92][btn_pc_cover_play|cell_pc_songlist_song:6|page_pc_songlist_songflow|page_mine_like_music][:::|{sid}:song:x:x|{sid}:list::]");

        var record = new Dictionary<string, object?>
        {
            ["mode"] = "circulation",
            ["download"] = 0,
            ["alg"] = "",
            ["status"] = "front",
            ["id"] = sid,
            ["bitrate"] = bitrate,
            ["type"] = "song",
            ["is_listentogether"] = 0,
            ["source"] = "list",
            ["is_heart"] = 0,
            ["resource_ratio"] = "",
            ["resource_time"] = resourceSeconds,
            ["musiceffect_id"] = start ? "" : "1001",
            ["app_mode"] = start ? 2 : 1,
            ["bitrate_level"] = level,
            ["_addrefer"] = addRefer,
            ["_multirefers"] = referenceList,
            ["vipType"] = "",
            ["fee"] = fee,
            ["file"] = 4,
            ["rightSource"] = 0,
            ["sourceId"] = sid,
            ["sourcetype"] = "track",
            ["libra_abt"] = "",
            ["channel"] = "netease",
            ["curStartChannel"] = "",
        };
        if (!start)
        {
            var secondsValue = Math.Max(0, seconds!.Value);
            record["time"] = secondsValue;
            record["realtime"] = secondsValue;
            record["end"] = ended ? "playend" : "ui";
            record["lyriceffect"] = "default";
            record["displayMode"] = "classic";
        }
        var json = PythonJson.Serialize(record, ensureAscii: false, sortKeys: true);
        var line = $"{milliseconds / 1000}\u0001{(start ? "_plv" : "_pld")}\u0001{json}\n";
        return (line, record);
    }

    public static (byte[] Body, string Name, Dictionary<string, string> Headers) BuildUploadPayload(
        IReadOnlyDictionary<string, string> cookies,
        string deviceId,
        string songId,
        double durationMs,
        string quality = "standard",
        int? seconds = null,
        bool ended = false)
    {
        var milliseconds = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds();
        var randomHex = Convert.ToHexString(RandomNumberGenerator.GetBytes(3)).ToLowerInvariant();
        string CookieOrDefault(string name, string fallback)
        {
            return cookies.TryGetValue(name, out var found) && !string.IsNullOrEmpty(found) ? found : fallback;
        }

        var meta = new Dictionary<string, object?>
        {
            ["JSESSIONID-WYYY"] = cookies.TryGetValue("JSESSIONID-WYYY", out var jsession) ? jsession : "",
            ["MUSIC_U"] = cookies.TryGetValue("MUSIC_U", out var musicU) ? musicU : "",
            ["NMTID"] = cookies.TryGetValue("NMTID", out var nmtid) ? nmtid : "",
            ["WEVNSM"] = "1.0.0",
            ["WNMCID"] = CookieOrDefault("WNMCID", $"{randomHex}.{milliseconds}.01.0"),
            ["__csrf"] = cookies.TryGetValue("__csrf", out var csrf) ? csrf : "",
            ["_iuqxldmzr_"] = "33",
            ["_ntes_nnid"] = cookies.TryGetValue("_ntes_nnid", out var nnid) ? nnid : ",",
            ["_ntes_nuid"] = cookies.TryGetValue("_ntes_nuid", out var nuid) ? nuid : "",
            ["appver"] = "3.1.17.204416",
            ["channel"] = "netease",
            ["clientSign"] = "",
            ["deviceId"] = deviceId,
            ["mode"] = "",
            ["ntes_kaola_ad"] = "1",
            ["os"] = "pc",
            ["osver"] = "Microsoft-Windows-10-Professional-build-19045-64bit",
        };

        var cookieParts = new List<string>();
        foreach (var entry in meta)
        {
            var value = Convert.ToString(entry.Value, CultureInfo.InvariantCulture) ?? "";
            cookieParts.Add(entry.Key == "__csrf"
                ? $"{entry.Key}={value}; __remember_me=true"
                : $"{entry.Key}={value}");
        }
        var headers = new Dictionary<string, string>
        {
            ["Cookie"] = string.Join("; ", cookieParts),
            ["User-Agent"] = EapiUserAgent,
            ["Referer"] = "https://music.163.com/di",
            ["Accept-Language"] = "zh-CN,zh;q=0.8",
        };

        var uuid = RandomNumberGenerator.GetBytes(16);
        uuid[6] = (byte)((uuid[6] & 0x0F) | 0x40);
        uuid[8] = (byte)((uuid[8] & 0x3F) | 0x80);
        var line = BuildPlayRecord(songId, durationMs, quality, 0, seconds, ended, milliseconds).Line;
        var metaJson = PythonJson.Serialize(meta, ensureAscii: true);
        var seqBytes = RandomNumberGenerator.GetBytes(2);
        var seq = BinaryPrimitives.ReadUInt16LittleEndian(seqBytes);
        var recordBytes = EncodeNcbl(
            Encoding.UTF8.GetBytes(metaJson),
            Encoding.UTF8.GetBytes(line),
            RandomNumberGenerator.GetBytes(32),
            uuid,
            seq);

        var boundary = Convert.ToHexString(RandomNumberGenerator.GetBytes(16)).ToLowerInvariant();
        var name = $"op_{RandomNumberGenerator.GetInt32(10000, 100000)}_0_{RandomNumberGenerator.GetInt32(int.MaxValue) + 1}";
        var prefix = $"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; " +
                     $"filename=\"{name}\"\r\nContent-Type: multipart/form-data\r\n\r\n";
        var suffix = $"\r\n--{boundary}--\r\n";
        using var stream = new MemoryStream();
        var prefixBytes = Encoding.UTF8.GetBytes(prefix);
        stream.Write(prefixBytes, 0, prefixBytes.Length);
        stream.Write(recordBytes, 0, recordBytes.Length);
        var suffixBytes = Encoding.UTF8.GetBytes(suffix);
        stream.Write(suffixBytes, 0, suffixBytes.Length);
        headers["Content-Type"] = $"multipart/form-data; boundary={boundary}";
        return (stream.ToArray(), name, headers);
    }

    public static byte[] ChaCha20Xor(
        byte[] key,
        byte[] nonce,
        uint initialCounter,
        byte[] data)
    {
        var output = new byte[data.Length];
        var block = new byte[64];
        var counter = initialCounter;
        var offset = 0;
        while (offset < data.Length)
        {
            ChaCha20Block(key, nonce, counter, block);
            var take = Math.Min(64, data.Length - offset);
            for (var index = 0; index < take; index++)
            {
                output[offset + index] = (byte)(data[offset + index] ^ block[index]);
            }
            offset += take;
            counter++;
        }
        return output;
    }

    public static void ChaCha20Block(
        ReadOnlySpan<byte> key,
        ReadOnlySpan<byte> nonce,
        uint counter,
        Span<byte> output)
    {
        if (key.Length < 32) throw new ArgumentException("ChaCha20 key 必须为 32 字节", nameof(key));
        if (nonce.Length < 12) throw new ArgumentException("ChaCha20 nonce 必须为 12 字节", nameof(nonce));
        if (output.Length < 64) throw new ArgumentException("ChaCha20 block 输出至少 64 字节", nameof(output));
        Span<uint> state = stackalloc uint[16];
        state[0] = 0x61707865;
        state[1] = 0x3320646E;
        state[2] = 0x79622D32;
        state[3] = 0x6B206574;
        for (var index = 0; index < 8; index++)
        {
            state[4 + index] = BinaryPrimitives.ReadUInt32LittleEndian(key.Slice(index * 4, 4));
        }
        state[12] = counter;
        state[13] = BinaryPrimitives.ReadUInt32LittleEndian(nonce.Slice(0, 4));
        state[14] = BinaryPrimitives.ReadUInt32LittleEndian(nonce.Slice(4, 4));
        state[15] = BinaryPrimitives.ReadUInt32LittleEndian(nonce.Slice(8, 4));

        Span<uint> working = stackalloc uint[16];
        state.CopyTo(working);
        for (var round = 0; round < 10; round++)
        {
            QuarterRound(working, 0, 4, 8, 12);
            QuarterRound(working, 1, 5, 9, 13);
            QuarterRound(working, 2, 6, 10, 14);
            QuarterRound(working, 3, 7, 11, 15);
            QuarterRound(working, 0, 5, 10, 15);
            QuarterRound(working, 1, 6, 11, 12);
            QuarterRound(working, 2, 7, 8, 13);
            QuarterRound(working, 3, 4, 9, 14);
        }
        for (var index = 0; index < 16; index++)
        {
            BinaryPrimitives.WriteUInt32LittleEndian(
                output.Slice(index * 4, 4),
                unchecked(working[index] + state[index]));
        }
    }

    private static void QuarterRound(Span<uint> state, int a, int b, int c, int d)
    {
        state[a] = unchecked(state[a] + state[b]); state[d] ^= state[a]; state[d] = RotateLeft(state[d], 16);
        state[c] = unchecked(state[c] + state[d]); state[b] ^= state[c]; state[b] = RotateLeft(state[b], 12);
        state[a] = unchecked(state[a] + state[b]); state[d] ^= state[a]; state[d] = RotateLeft(state[d], 8);
        state[c] = unchecked(state[c] + state[d]); state[b] ^= state[c]; state[b] = RotateLeft(state[b], 7);
    }

    private static uint RotateLeft(uint value, int bits) => (value << bits) | (value >> (32 - bits));

    private static byte[] ZstdRawFrame(byte[] data)
    {
        var length = data.Length;
        using var stream = new MemoryStream(length + 16);
        stream.Write(new byte[] { 0x28, 0xB5, 0x2F, 0xFD });
        if (length < 256)
        {
            WriteLe(stream, 32 + ((long)length << 8), 2);
        }
        else
        {
            WriteLe(stream, 96 + ((long)(length - 256) << 8), 3);
        }
        WriteLe(stream, ((long)length << 3) | 1, 3);
        stream.Write(data, 0, data.Length);
        return stream.ToArray();
    }

    private static byte[] ToFixedBigEndian(BigInteger value, int size)
    {
        var raw = value.ToByteArray(isUnsigned: true, isBigEndian: true);
        var result = new byte[size];
        Array.Copy(raw, 0, result, size - raw.Length, raw.Length);
        return result;
    }

    private static void WriteLe(Stream stream, long value, int size)
    {
        var bytes = new byte[size];
        var remaining = unchecked((ulong)value);
        for (var index = 0; index < size; index++)
        {
            bytes[index] = (byte)(remaining & 0xFF);
            remaining >>= 8;
        }
        stream.Write(bytes, 0, bytes.Length);
    }

    private static void WriteAscii(Stream stream, string text)
    {
        var bytes = Encoding.ASCII.GetBytes(text);
        stream.Write(bytes, 0, bytes.Length);
    }
}
