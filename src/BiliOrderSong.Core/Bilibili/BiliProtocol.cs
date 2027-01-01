using System.Buffers.Binary;
using System.Globalization;
using System.IO.Compression;
using System.Text;
using System.Text.Json;
using BiliOrderSong.Core.Models;

namespace BiliOrderSong.Core.Bilibili;

public sealed class BiliProtocolException : Exception
{
    public BiliProtocolException(string message) : base(message)
    {
    }

    public BiliProtocolException(string message, Exception innerException) : base(message, innerException)
    {
    }
}

public readonly record struct BiliProtocolPacket(int Operation, int Version, byte[] Body);

public static class BiliProtocol
{
    public const int HeaderSize = 16;
    public const int MaxPacketSize = 64 * 1024 * 1024;

    public const int OpHeartbeat = 2;
    public const int OpHeartbeatReply = 3;
    public const int OpDanmakuMessage = 5;
    public const int OpAuth = 7;
    public const int OpAuthReply = 8;

    public const int ProtocolVersionRaw = 0;
    public const int ProtocolVersionAuth = 1;
    public const int ProtocolVersionCompressed = 2;
    public const int ProtocolVersionBrotli = 3;

    public static byte[] PackPacket(
        byte[]? body,
        int operation,
        int protocolVersion = ProtocolVersionAuth,
        int sequence = 1)
    {
        body ??= Array.Empty<byte>();
        var totalLength = checked(HeaderSize + body.Length);
        var packet = new byte[totalLength];
        BinaryPrimitives.WriteUInt32BigEndian(packet.AsSpan(0, 4), (uint)totalLength);
        BinaryPrimitives.WriteUInt16BigEndian(packet.AsSpan(4, 2), HeaderSize);
        BinaryPrimitives.WriteUInt16BigEndian(packet.AsSpan(6, 2), checked((ushort)protocolVersion));
        BinaryPrimitives.WriteUInt32BigEndian(packet.AsSpan(8, 4), checked((uint)operation));
        BinaryPrimitives.WriteUInt32BigEndian(packet.AsSpan(12, 4), checked((uint)sequence));
        body.CopyTo(packet, HeaderSize);
        return packet;
    }

    public static byte[] PackPacket(
        string? body,
        int operation,
        int protocolVersion = ProtocolVersionAuth,
        int sequence = 1)
    {
        return PackPacket(body is null ? null : Encoding.UTF8.GetBytes(body), operation, protocolVersion, sequence);
    }

    public static (
        uint TotalLength,
        ushort HeaderLength,
        ushort Version,
        uint Operation,
        uint Sequence) UnpackHeader(ReadOnlySpan<byte> header)
    {
        if (header.Length < HeaderSize)
        {
            throw new BiliProtocolException($"包头长度不足：需要 {HeaderSize} 字节，实际 {header.Length} 字节");
        }
        return (
            BinaryPrimitives.ReadUInt32BigEndian(header[..4]),
            BinaryPrimitives.ReadUInt16BigEndian(header.Slice(4, 2)),
            BinaryPrimitives.ReadUInt16BigEndian(header.Slice(6, 2)),
            BinaryPrimitives.ReadUInt32BigEndian(header.Slice(8, 4)),
            BinaryPrimitives.ReadUInt32BigEndian(header.Slice(12, 4)));
    }

    public static byte[] DecompressBody(byte[] body)
    {
        try
        {
            using var input = new MemoryStream(body, writable: false);
            using var brotli = new BrotliStream(input, CompressionMode.Decompress);
            using var output = new MemoryStream();
            brotli.CopyTo(output);
            return output.ToArray();
        }
        catch (Exception brotliError)
        {
            try
            {
                using var input = new MemoryStream(body, writable: false);
                using var zlib = new ZLibStream(input, CompressionMode.Decompress);
                using var output = new MemoryStream();
                zlib.CopyTo(output);
                return output.ToArray();
            }
            catch (Exception zlibError)
            {
                throw new BiliProtocolException(
                    $"弹幕包体解压失败：brotli={brotliError.Message}；zlib={zlibError.Message}",
                    zlibError);
            }
        }
    }

    public static JsonElement ParseAuthReply(ReadOnlySpan<byte> body)
    {
        var text = Encoding.UTF8.GetString(body).Trim();
        JsonDocument document;
        try
        {
            document = JsonDocument.Parse(text);
        }
        catch (Exception exception)
        {
            throw new BiliProtocolException($"鉴权响应解析失败：{exception.Message}", exception);
        }

        using (document)
        {
            var root = document.RootElement;
            if (root.ValueKind != JsonValueKind.Object)
            {
                throw new BiliProtocolException("鉴权响应格式错误：不是 JSON 对象");
            }
            if (!BiliWebCommon.TryGetProperty(root, "code", out var codeElement))
            {
                throw new BiliProtocolException("弹幕鉴权失败（code=）：未知错误");
            }
            var code = BiliWebCommon.ElementToString(codeElement);
            if (code != "0")
            {
                var message = BiliWebCommon.GetString(root, "message");
                if (message.Length == 0)
                {
                    message = BiliWebCommon.GetString(root, "msg");
                }
                if (message.Length == 0)
                {
                    message = "未知错误";
                }
                throw new BiliProtocolException($"弹幕鉴权失败（code={code}）：{message}");
            }
            return root.Clone();
        }
    }

    public static List<BiliProtocolPacket> UnpackPackets(ReadOnlySpan<byte> data)
    {
        return new BiliPacketBuffer().Feed(data);
    }

    public static DanmakuMessage? ParseDanmaku(
        ReadOnlySpan<byte> body,
        IEnumerable<string>? adminUids = null)
    {
        var text = Encoding.UTF8.GetString(body).Trim();
        if (text.Length == 0)
        {
            return null;
        }
        try
        {
            using var document = JsonDocument.Parse(text);
            return BiliDanmakuParser.ExtractDanmaku(document.RootElement, adminUids);
        }
        catch (JsonException)
        {
            return null;
        }
    }

    public static DanmakuMessage? ExtractDanmaku(
        string json,
        IEnumerable<string>? adminUids = null)
    {
        return ParseDanmaku(Encoding.UTF8.GetBytes(json), adminUids);
    }

    internal static List<BiliProtocolPacket> ParseCompletePackets(byte[] data, int depth = 0)
    {
        if (depth > 16)
        {
            throw new BiliProtocolException("弹幕压缩包嵌套层级过深");
        }

        var packets = new List<BiliProtocolPacket>();
        var offset = 0;
        while (offset < data.Length)
        {
            if (data.Length - offset < HeaderSize)
            {
                throw new BiliProtocolException(
                    $"数据包不完整：剩余 {data.Length - offset} 字节，不足 {HeaderSize} 字节包头");
            }
            var header = UnpackHeader(data.AsSpan(offset, HeaderSize));
            ValidateLengths(header.TotalLength, header.HeaderLength);
            if (offset + header.TotalLength > data.Length)
            {
                throw new BiliProtocolException(
                    $"内层数据包不完整：需要 {header.TotalLength} 字节，实际剩余 {data.Length - offset} 字节");
            }
            var body = data.AsSpan(offset + header.HeaderLength, (int)header.TotalLength - header.HeaderLength).ToArray();
            if (IsCompressedVersion(header.Version))
            {
                packets.AddRange(ParseCompletePackets(DecompressBody(body), depth + 1));
            }
            else
            {
                packets.Add(new BiliProtocolPacket((int)header.Operation, header.Version, body));
            }
            offset += (int)header.TotalLength;
        }
        return packets;
    }

    internal static void ValidateLengths(uint packetLength, ushort headerLength)
    {
        if (headerLength < HeaderSize)
        {
            throw new BiliProtocolException($"非法包头长度：{headerLength}");
        }
        if (packetLength < headerLength)
        {
            throw new BiliProtocolException($"非法数据包长度：总长 {packetLength} 小于包头长度 {headerLength}");
        }
        if (packetLength > MaxPacketSize)
        {
            throw new BiliProtocolException($"数据包过大：{packetLength} 字节");
        }
    }

    internal static bool IsCompressedVersion(int version)
    {
        return version is ProtocolVersionCompressed or ProtocolVersionBrotli;
    }
}

public sealed class BiliPacketBuffer
{
    private byte[] _buffer = new byte[4096];
    private int _length;

    public int PendingBytes => _length;

    public void Clear()
    {
        _length = 0;
    }

    public List<BiliProtocolPacket> Feed(ReadOnlySpan<byte> data)
    {
        if (data.Length > 0)
        {
            Append(data);
        }

        var packets = new List<BiliProtocolPacket>();
        var offset = 0;
        try
        {
            while (_length - offset >= BiliProtocol.HeaderSize)
            {
                var header = BiliProtocol.UnpackHeader(_buffer.AsSpan(offset, BiliProtocol.HeaderSize));
                BiliProtocol.ValidateLengths(header.TotalLength, header.HeaderLength);
                if (_length - offset < header.TotalLength)
                {
                    break;
                }

                var body = _buffer.AsSpan(
                    offset + header.HeaderLength,
                    (int)header.TotalLength - header.HeaderLength).ToArray();
                offset += (int)header.TotalLength;
                if (BiliProtocol.IsCompressedVersion(header.Version))
                {
                    packets.AddRange(BiliProtocol.ParseCompletePackets(BiliProtocol.DecompressBody(body)));
                }
                else
                {
                    packets.Add(new BiliProtocolPacket((int)header.Operation, header.Version, body));
                }
            }
        }
        finally
        {
            if (offset > 0)
            {
                var remaining = _length - offset;
                if (remaining > 0)
                {
                    Buffer.BlockCopy(_buffer, offset, _buffer, 0, remaining);
                }
                _length = remaining;
            }
        }
        return packets;
    }

    private void Append(ReadOnlySpan<byte> data)
    {
        var required = _length + data.Length;
        if (required > _buffer.Length)
        {
            var capacity = _buffer.Length;
            while (capacity < required)
            {
                capacity = checked(capacity * 2);
            }
            Array.Resize(ref _buffer, capacity);
        }
        data.CopyTo(_buffer.AsSpan(_length));
        _length = required;
    }
}

public static class BiliDanmakuParser
{
    private static readonly Dictionary<int, string> GuardNames = new()
    {
        [1] = "总督",
        [2] = "提督",
        [3] = "舰长"
    };

    public static DanmakuMessage? ExtractDanmaku(
        JsonElement payload,
        IEnumerable<string>? adminUids = null)
    {
        if (payload.ValueKind != JsonValueKind.Object)
        {
            return null;
        }
        var command = BiliWebCommon.GetString(payload, "cmd");
        var admins = NormalizeAdminUids(adminUids);

        if (command.StartsWith("LIVE_OPEN_PLATFORM_DM", StringComparison.Ordinal))
        {
            return ExtractOpenPlatformDanmaku(payload, admins);
        }
        if (command.StartsWith("DANMU_MSG", StringComparison.Ordinal))
        {
            return ExtractLegacyDanmaku(payload, admins);
        }
        if (command == "SUPER_CHAT_MESSAGE" ||
            command.StartsWith("SUPER_CHAT_MESSAGE:", StringComparison.Ordinal))
        {
            return ExtractSuperChat(payload, admins);
        }
        if (command == "SEND_GIFT" || command.StartsWith("SEND_GIFT:", StringComparison.Ordinal))
        {
            return ExtractGift(payload, admins);
        }
        if (command.StartsWith("GUARD_BUY", StringComparison.Ordinal) ||
            command.StartsWith("USER_TOAST_MSG", StringComparison.Ordinal))
        {
            return ExtractGuard(payload, admins);
        }
        if (command == "INTERACT_WORD" || command.StartsWith("INTERACT_WORD:", StringComparison.Ordinal))
        {
            return ExtractInteract(payload, admins);
        }
        if (command.StartsWith("LIVE_OPEN_PLATFORM_GIFT", StringComparison.Ordinal))
        {
            return ExtractOpenPlatformGift(payload, admins);
        }
        return null;
    }

    private static DanmakuMessage? ExtractOpenPlatformDanmaku(JsonElement payload, HashSet<string> admins)
    {
        var data = BiliWebCommon.GetObject(payload, "data");
        if (data.ValueKind != JsonValueKind.Object)
        {
            return null;
        }
        var userInfo = BiliWebCommon.GetObject(data, "user_info");
        var rawUid = FirstPresent(data, "open_id", "uid") ?? FirstPresent(userInfo, "uid");
        var uid = rawUid is null ? "" : BiliWebCommon.ElementToString(rawUid.Value);
        var uname = FirstText(data, "uname", "user_name");
        if (uname.Length == 0)
        {
            uname = FirstText(userInfo, "uname");
        }
        var rawMessage = FirstPresent(data, "msg", "message");
        var message = rawMessage is null ? "" : BiliWebCommon.ElementToString(rawMessage.Value);
        if (message.Length == 0)
        {
            return null;
        }

        var medal = ExtractMedal(data, userInfo);
        var guardLevel = ParseGuardLevel(data, userInfo);
        var isRoomAdmin = ExtractRoomAdmin(uid, admins, data, userInfo);
        var isAdminFlag = BiliWebCommon.GetBool(data, "is_admin_flag");
        return BuildMessage(
            uid: uid,
            uname: uname,
            message: message,
            timestamp: ExtractTimestamp(payload, data),
            isAdmin: isRoomAdmin || isAdminFlag,
            isRoomAdmin: isRoomAdmin,
            guardLevel: guardLevel,
            medal: medal,
            userLevel: ExtractUserLevel(data, userInfo),
            isVip: ExtractIsVip(data, userInfo),
            color: NormalizeColor(FirstPresent(data, "color", "danmaku_color"), whiteAsEmpty: true));
    }

    private static DanmakuMessage? ExtractLegacyDanmaku(JsonElement payload, HashSet<string> admins)
    {
        var info = BiliWebCommon.GetArray(payload, "info");
        if (info.ValueKind != JsonValueKind.Array || info.GetArrayLength() < 3)
        {
            return null;
        }
        var message = BiliWebCommon.ElementToString(info[1]);
        if (message.Length == 0)
        {
            return null;
        }
        var user = info[2];
        if (user.ValueKind != JsonValueKind.Array || user.GetArrayLength() < 2)
        {
            return null;
        }
        var uid = BiliWebCommon.ElementToString(user[0]);
        var uname = BiliWebCommon.ElementToString(user[1]);
        var isRoomAdmin = admins.Contains(uid) ||
            (user.GetArrayLength() > 2 && BiliWebCommon.ElementToBool(user[2]));
        var guardLevel = info.GetArrayLength() > 7 ? NormalizeGuardLevel(info[7]) : 0;
        var medal = info.GetArrayLength() > 3
            ? ParseMedal(info[3])
            : ("", 0, "");
        var userLevel = 0L;
        if (info.GetArrayLength() > 4)
        {
            var rawLevel = info[4];
            userLevel = rawLevel.ValueKind == JsonValueKind.Array
                ? (rawLevel.GetArrayLength() > 0 ? BiliWebCommon.ElementToInt64(rawLevel[0]) : 0)
                : BiliWebCommon.ElementToInt64(rawLevel);
        }
        var isVip = false;
        if (user.GetArrayLength() > 3)
        {
            var rawVip = user[3];
            if (rawVip.ValueKind is JsonValueKind.True or JsonValueKind.False or
                JsonValueKind.Number or JsonValueKind.String)
            {
                isVip = BiliWebCommon.ElementToBool(rawVip);
            }
        }
        var color = "";
        JsonElement? fallbackTimestamp = null;
        if (info[0].ValueKind == JsonValueKind.Array)
        {
            var zero = info[0];
            if (zero.GetArrayLength() > 3)
            {
                color = NormalizeColor(zero[3], whiteAsEmpty: true);
            }
            if (zero.GetArrayLength() > 4)
            {
                fallbackTimestamp = zero[4];
            }
        }
        return BuildMessage(
            uid: uid,
            uname: uname,
            message: message,
            timestamp: ExtractTimestamp(payload, fallback: fallbackTimestamp),
            isAdmin: isRoomAdmin,
            isRoomAdmin: isRoomAdmin,
            guardLevel: guardLevel,
            medal: medal,
            userLevel: userLevel,
            isVip: isVip,
            color: color);
    }

    private static DanmakuMessage? ExtractSuperChat(JsonElement payload, HashSet<string> admins)
    {
        var data = BiliWebCommon.GetObject(payload, "data");
        if (data.ValueKind != JsonValueKind.Object)
        {
            return null;
        }
        var userInfo = BiliWebCommon.GetObject(data, "user_info");
        var uidValue = FirstPresent(data, "uid");
        if (uidValue is null)
        {
            uidValue = FirstPresent(userInfo, "uid");
        }
        var uid = uidValue is null ? "" : BiliWebCommon.ElementToString(uidValue.Value);
        var uname = FirstText(userInfo, "uname");
        if (uname.Length == 0)
        {
            uname = FirstText(data, "uname", "user_name");
        }
        if (uname.Length == 0)
        {
            return null;
        }
        var message = FirstText(data, "message", "msg", "message_trans");
        var medal = ExtractMedal(data, userInfo);
        var guardLevel = ParseGuardLevel(data, userInfo);
        var isRoomAdmin = ExtractRoomAdmin(uid, admins, data, userInfo);
        return BuildMessage(
            uid: uid,
            uname: uname,
            message: message,
            timestamp: ExtractTimestamp(payload, data),
            kind: "super_chat",
            isAdmin: isRoomAdmin,
            isRoomAdmin: isRoomAdmin,
            guardLevel: guardLevel,
            price: BiliWebCommon.GetDouble(data, "price"),
            medal: medal,
            userLevel: ExtractUserLevel(data, userInfo),
            isVip: ExtractIsVip(data, userInfo));
    }

    private static DanmakuMessage? ExtractGift(JsonElement payload, HashSet<string> admins)
    {
        var data = BiliWebCommon.GetObject(payload, "data");
        if (data.ValueKind != JsonValueKind.Object)
        {
            return null;
        }
        var userInfo = BiliWebCommon.GetObject(data, "user_info");
        var uidValue = FirstPresent(data, "uid") ?? FirstPresent(userInfo, "uid");
        var uid = uidValue is null ? "" : BiliWebCommon.ElementToString(uidValue.Value);
        var uname = FirstText(data, "uname", "username");
        if (uname.Length == 0)
        {
            uname = FirstText(userInfo, "uname");
        }
        var giftName = FirstText(data, "giftName", "gift_name", "gift");
        if (uname.Length == 0 || giftName.Length == 0)
        {
            return null;
        }
        var giftNum = (int)Math.Clamp(
            FirstPresent(data, "num", "gift_num") is { } num ? BiliWebCommon.ElementToInt64(num, 1) : 1,
            0,
            int.MaxValue);
        var totalCoin = BiliWebCommon.GetDouble(data, "total_coin");
        var unitPrice = BiliWebCommon.GetDouble(data, "price");
        var price = totalCoin > 0
            ? totalCoin / 1000.0
            : unitPrice > 0
                ? unitPrice * Math.Max(giftNum, 1) / 1000.0
                : 0;
        var medal = ExtractMedal(data, userInfo);
        var guardLevel = ParseGuardLevel(data, userInfo);
        var isRoomAdmin = ExtractRoomAdmin(uid, admins, data, userInfo);
        return BuildMessage(
            uid: uid,
            uname: uname,
            message: "",
            timestamp: ExtractTimestamp(payload, data),
            kind: "gift",
            isAdmin: isRoomAdmin,
            isRoomAdmin: isRoomAdmin,
            guardLevel: guardLevel,
            price: price,
            giftNum: giftNum,
            giftName: giftName,
            medal: medal,
            userLevel: ExtractUserLevel(data, userInfo),
            isVip: ExtractIsVip(data, userInfo));
    }

    private static DanmakuMessage? ExtractGuard(JsonElement payload, HashSet<string> admins)
    {
        var data = BiliWebCommon.GetObject(payload, "data");
        if (data.ValueKind != JsonValueKind.Object)
        {
            return null;
        }
        var userInfo = BiliWebCommon.GetObject(data, "user_info");
        var uidValue = FirstPresent(data, "uid") ?? FirstPresent(userInfo, "uid");
        var uid = uidValue is null ? "" : BiliWebCommon.ElementToString(uidValue.Value);
        var uname = FirstText(data, "username", "uname");
        if (uname.Length == 0)
        {
            uname = FirstText(userInfo, "uname");
        }
        if (uname.Length == 0)
        {
            return null;
        }
        var guardLevel = ParseGuardLevel(data, userInfo);
        var giftName = GuardNames.GetValueOrDefault(guardLevel, "");
        if (giftName.Length == 0)
        {
            giftName = FirstText(data, "gift_name", "giftName", "role_name");
        }
        var giftNum = (int)Math.Clamp(
            FirstPresent(data, "num", "gift_num") is { } num ? BiliWebCommon.ElementToInt64(num, 1) : 1,
            0,
            int.MaxValue);
        var rawPrice = FirstPresent(data, "price", "total_coin");
        var price = Math.Max(0, rawPrice is null ? 0 : BiliWebCommon.ElementToDouble(rawPrice.Value)) / 1000.0;
        var medal = ExtractMedal(data, userInfo);
        var isRoomAdmin = ExtractRoomAdmin(uid, admins, data, userInfo);
        return BuildMessage(
            uid: uid,
            uname: uname,
            message: "",
            timestamp: ExtractTimestamp(payload, data),
            kind: "guard",
            isAdmin: isRoomAdmin,
            isRoomAdmin: isRoomAdmin,
            guardLevel: guardLevel,
            price: price,
            giftNum: giftNum,
            giftName: giftName,
            medal: medal,
            userLevel: ExtractUserLevel(data, userInfo),
            isVip: ExtractIsVip(data, userInfo));
    }

    private static DanmakuMessage? ExtractInteract(JsonElement payload, HashSet<string> admins)
    {
        var data = BiliWebCommon.GetObject(payload, "data");
        if (data.ValueKind != JsonValueKind.Object)
        {
            return null;
        }
        var messageType = BiliWebCommon.GetInt64(data, "msg_type", -1);
        if (messageType is not (1 or 2))
        {
            return null;
        }
        var userInfo = BiliWebCommon.GetObject(data, "user_info");
        var uidValue = FirstPresent(data, "uid") ?? FirstPresent(userInfo, "uid");
        var uid = uidValue is null ? "" : BiliWebCommon.ElementToString(uidValue.Value);
        var uname = FirstText(data, "uname", "user_name");
        if (uname.Length == 0)
        {
            uname = FirstText(userInfo, "uname");
        }
        if (uname.Length == 0)
        {
            return null;
        }
        var isEnter = messageType == 1;
        var medal = ExtractMedal(data, userInfo);
        var guardLevel = ParseGuardLevel(data, userInfo);
        var isRoomAdmin = ExtractRoomAdmin(uid, admins, data, userInfo);
        return BuildMessage(
            uid: uid,
            uname: uname,
            message: isEnter ? "进入直播间" : "关注了直播间",
            timestamp: ExtractTimestamp(payload, data),
            kind: isEnter ? "enter" : "follow",
            isAdmin: isRoomAdmin,
            isRoomAdmin: isRoomAdmin,
            guardLevel: guardLevel,
            medal: medal,
            userLevel: ExtractUserLevel(data, userInfo),
            isVip: ExtractIsVip(data, userInfo));
    }

    private static DanmakuMessage? ExtractOpenPlatformGift(JsonElement payload, HashSet<string> admins)
    {
        var data = BiliWebCommon.GetObject(payload, "data");
        if (data.ValueKind != JsonValueKind.Object)
        {
            return null;
        }
        var userInfo = BiliWebCommon.GetObject(data, "user_info");
        var rawUidValue = FirstPresent(data, "open_id", "uid") ?? FirstPresent(userInfo, "uid");
        var rawUid = rawUidValue is null ? "" : BiliWebCommon.ElementToString(rawUidValue.Value);
        var uname = FirstText(data, "uname", "user_name");
        if (uname.Length == 0)
        {
            uname = FirstText(userInfo, "uname");
        }
        if (uname.Length == 0)
        {
            return null;
        }
        var giftName = FirstText(data, "gift_name", "giftName", "gift");
        var giftNum = (int)Math.Clamp(
            FirstPresent(data, "num", "gift_num") is { } num ? BiliWebCommon.ElementToInt64(num, 1) : 1,
            0,
            int.MaxValue);
        var rawPrice = FirstPresent(data, "price", "gift_value");
        if (rawPrice is null || BiliWebCommon.ElementToDouble(rawPrice.Value) <= 0)
        {
            rawPrice = FirstPresent(data, "gift_value");
        }
        var price = Math.Max(0, rawPrice is null ? 0 : BiliWebCommon.ElementToDouble(rawPrice.Value)) / 1000.0;
        var medal = ExtractMedal(data, userInfo);
        var guardLevel = ParseGuardLevel(data, userInfo);
        var isRoomAdmin = ExtractRoomAdmin(rawUid, admins, data, userInfo);
        return BuildMessage(
            uid: rawUid,
            uname: uname,
            message: "",
            timestamp: ExtractTimestamp(payload, data),
            kind: "gift",
            isAdmin: isRoomAdmin,
            isRoomAdmin: isRoomAdmin,
            guardLevel: guardLevel,
            price: price,
            giftNum: giftNum,
            giftName: giftName,
            medal: medal,
            userLevel: ExtractUserLevel(data, userInfo),
            isVip: ExtractIsVip(data, userInfo));
    }

    private static DanmakuMessage BuildMessage(
        string uid,
        string uname,
        string message,
        double timestamp,
        string kind = "danmaku",
        bool isAdmin = false,
        bool isRoomAdmin = false,
        int guardLevel = 0,
        double price = 0,
        int giftNum = 0,
        string giftName = "",
        (string Name, int Level, string Color) medal = default,
        long userLevel = 0,
        bool isVip = false,
        string color = "")
    {
        var normalizedGuard = NormalizeGuardLevel(guardLevel);
        return new DanmakuMessage
        {
            Uid = uid,
            Uname = uname,
            Msg = message,
            IsAdmin = isAdmin || isRoomAdmin || normalizedGuard != 0,
            Timestamp = timestamp,
            Kind = kind,
            Price = Math.Max(0, price),
            GiftNum = Math.Max(0, giftNum),
            GiftName = giftName,
            GuardLevel = normalizedGuard,
            MedalName = medal.Name ?? "",
            MedalLevel = Math.Max(0, medal.Level),
            MedalColor = medal.Color ?? "",
            UserLevel = (int)Math.Clamp(userLevel, 0, int.MaxValue),
            IsVip = isVip,
            IsRoomAdmin = isRoomAdmin,
            Color = color
        };
    }

    private static (string Name, int Level, string Color) ParseMedal(JsonElement raw)
    {
        if (raw.ValueKind == JsonValueKind.Object)
        {
            var name = FirstText(raw, "medal_name", "medalName", "name");
            var level = (int)Math.Clamp(
                FirstPresent(raw, "medal_level", "medalLevel", "level") is { } levelElement
                    ? BiliWebCommon.ElementToInt64(levelElement)
                    : 0,
                0,
                int.MaxValue);
            var color = NormalizeColor(FirstPresent(raw, "medal_color", "medalColor", "color"));
            return (name, level, color);
        }
        if (raw.ValueKind == JsonValueKind.Array)
        {
            var name = raw.GetArrayLength() > 1 ? BiliWebCommon.ElementToString(raw[1]).Trim() : "";
            var level = raw.GetArrayLength() > 0
                ? (int)Math.Clamp(BiliWebCommon.ElementToInt64(raw[0]), 0, int.MaxValue)
                : 0;
            var color = raw.GetArrayLength() > 4 ? NormalizeColor(raw[4]) : "";
            return (name, level, color);
        }
        return ("", 0, "");
    }

    private static (string Name, int Level, string Color) ExtractMedal(params JsonElement[] sources)
    {
        foreach (var source in sources)
        {
            if (source.ValueKind != JsonValueKind.Object)
            {
                continue;
            }
            foreach (var key in new[] { "medal_info", "fans_medal", "medal" })
            {
                if (BiliWebCommon.TryGetProperty(source, key, out var raw))
                {
                    var medal = ParseMedal(raw);
                    if (medal.Name.Length > 0 || medal.Level != 0 || medal.Color.Length > 0)
                    {
                        return medal;
                    }
                }
            }
            var name = FirstText(source, "medal_name", "medalName");
            var level = (int)Math.Clamp(
                FirstPresent(source, "medal_level", "medalLevel") is { } levelElement
                    ? BiliWebCommon.ElementToInt64(levelElement)
                    : 0,
                0,
                int.MaxValue);
            var color = NormalizeColor(FirstPresent(source, "medal_color", "medalColor"));
            if (name.Length > 0 || level != 0 || color.Length > 0)
            {
                return (name, level, color);
            }
        }
        return ("", 0, "");
    }

    private static long ExtractUserLevel(params JsonElement[] sources)
    {
        foreach (var source in sources)
        {
            if (source.ValueKind != JsonValueKind.Object)
            {
                continue;
            }
            foreach (var key in new[] { "user_level", "userLevel", "level", "wealth_level" })
            {
                var level = BiliWebCommon.GetInt64(source, key);
                if (level > 0)
                {
                    return level;
                }
            }
        }
        return 0;
    }

    private static bool ExtractIsVip(params JsonElement[] sources)
    {
        foreach (var source in sources)
        {
            if (source.ValueKind != JsonValueKind.Object)
            {
                continue;
            }
            foreach (var key in new[] { "is_vip", "isVip", "vip" })
            {
                if (BiliWebCommon.TryGetProperty(source, key, out var value))
                {
                    return BiliWebCommon.ElementToBool(value);
                }
            }
        }
        return false;
    }

    private static bool ExtractRoomAdmin(string uid, HashSet<string> admins, params JsonElement[] sources)
    {
        if (admins.Contains(uid.Trim()))
        {
            return true;
        }
        foreach (var source in sources)
        {
            if (source.ValueKind == JsonValueKind.Object &&
                (BiliWebCommon.GetBool(source, "is_room_admin") || BiliWebCommon.GetBool(source, "is_admin")))
            {
                return true;
            }
        }
        return false;
    }

    private static int ParseGuardLevel(params JsonElement[] sources)
    {
        foreach (var source in sources)
        {
            if (source.ValueKind == JsonValueKind.Object)
            {
                var level = NormalizeGuardLevel(BiliWebCommon.GetInt64(source, "guard_level"));
                if (level != 0)
                {
                    return level;
                }
            }
        }
        return 0;
    }

    private static int NormalizeGuardLevel(JsonElement value)
    {
        return NormalizeGuardLevel(BiliWebCommon.ElementToInt64(value));
    }

    private static int NormalizeGuardLevel(long value)
    {
        return value is 1 or 2 or 3 ? (int)value : 0;
    }

    private static string NormalizeColor(JsonElement? value, bool whiteAsEmpty = false)
    {
        if (value is null)
        {
            return "";
        }
        var element = value.Value;
        if (element.ValueKind is JsonValueKind.Null or JsonValueKind.Undefined or JsonValueKind.True or JsonValueKind.False)
        {
            return "";
        }
        double numeric;
        if (element.ValueKind == JsonValueKind.String)
        {
            var text = (element.GetString() ?? "").Trim();
            if (text.Length == 0)
            {
                return "";
            }
            if (text.StartsWith('#'))
            {
                var digits = text[1..];
                if (digits.Length == 3)
                {
                    digits = string.Concat(digits.Select(character => new string(character, 2)));
                }
                if (digits.Length != 6 ||
                    !int.TryParse(digits, NumberStyles.HexNumber, CultureInfo.InvariantCulture, out var parsedHex))
                {
                    return "";
                }
                numeric = parsedHex;
            }
            else if (!double.TryParse(text, NumberStyles.Float, CultureInfo.InvariantCulture, out numeric))
            {
                return "";
            }
        }
        else if (element.ValueKind == JsonValueKind.Number)
        {
            if (!element.TryGetDouble(out numeric))
            {
                return "";
            }
        }
        else
        {
            return "";
        }

        var rgb = (int)numeric;
        if (rgb < 0 || rgb > 0xFFFFFF)
        {
            return "";
        }
        if (whiteAsEmpty && rgb == 0xFFFFFF)
        {
            return "";
        }
        return $"#{rgb:x6}";
    }

    private static double ExtractTimestamp(
        JsonElement payload,
        JsonElement? data = null,
        JsonElement? fallback = null)
    {
        foreach (var source in new[] { payload, data ?? default })
        {
            if (source.ValueKind != JsonValueKind.Object)
            {
                continue;
            }
            foreach (var key in new[] { "timestamp", "ts", "start_time" })
            {
                if (BiliWebCommon.TryGetProperty(source, key, out var value) &&
                    TimestampOrNone(value) is { } parsed)
                {
                    return parsed;
                }
            }
        }
        if (fallback is not null && TimestampOrNone(fallback.Value) is { } fallbackValue)
        {
            return fallbackValue;
        }
        return DateTimeOffset.UtcNow.ToUnixTimeMilliseconds() / 1000.0;
    }

    private static double? TimestampOrNone(JsonElement value)
    {
        double timestamp;
        if (value.ValueKind == JsonValueKind.Number && value.TryGetDouble(out timestamp))
        {
        }
        else if (value.ValueKind == JsonValueKind.String &&
                 double.TryParse(value.GetString(), NumberStyles.Float, CultureInfo.InvariantCulture, out timestamp))
        {
        }
        else
        {
            return null;
        }
        if (timestamp <= 0)
        {
            return null;
        }
        return timestamp > 1e12 ? timestamp / 1000.0 : timestamp;
    }

    private static JsonElement? FirstPresent(JsonElement source, params string[] names)
    {
        if (source.ValueKind != JsonValueKind.Object)
        {
            return null;
        }
        foreach (var name in names)
        {
            if (!BiliWebCommon.TryGetProperty(source, name, out var value) ||
                value.ValueKind is JsonValueKind.Null or JsonValueKind.Undefined)
            {
                continue;
            }
            if (value.ValueKind == JsonValueKind.String && BiliWebCommon.ElementToString(value).Length == 0)
            {
                continue;
            }
            return value;
        }
        return null;
    }

    private static string FirstText(JsonElement source, params string[] names)
    {
        var value = FirstPresent(source, names);
        return value is null ? "" : BiliWebCommon.ElementToString(value.Value).Trim();
    }

    private static HashSet<string> NormalizeAdminUids(IEnumerable<string>? adminUids)
    {
        var result = new HashSet<string>(StringComparer.Ordinal);
        if (adminUids is null)
        {
            return result;
        }
        foreach (var uid in adminUids)
        {
            var normalized = (uid ?? "").Trim();
            if (normalized.Length > 0)
            {
                result.Add(normalized);
            }
        }
        return result;
    }
}
