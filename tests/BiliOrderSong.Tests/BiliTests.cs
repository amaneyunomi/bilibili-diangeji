using System.Buffers.Binary;
using System.IO.Compression;
using System.Net;
using System.Net.Http;
using System.Text;
using System.Text.Json;
using BiliOrderSong.Core.Bilibili;
using BiliOrderSong.Core.Config;
using Xunit;

namespace BiliOrderSong.Tests;

public class BiliTests
{
    private static string NewTempDir()
    {
        var directory = Path.Combine(
            Path.GetTempPath(),
            "bilidgj_bili_test_" + Guid.NewGuid().ToString("N")[..10]);
        Directory.CreateDirectory(directory);
        return directory;
    }

    [Fact]
    public void AvBv_ConversionMatchesKnownVectorAndRoundTrips()
    {
        Assert.Equal(170001, BiliVideoClient.BvToAv("BV17x411w7KC"));
        Assert.Equal("BV17x411w7KC", BiliVideoClient.AvToBv(170001));
        Assert.Equal("BV17x411w7KC", BiliVideoClient.AvToBv("170001"));

        foreach (var aid in new long[] { 1, 114514, 170001, 88888888 })
        {
            Assert.Equal(aid, BiliVideoClient.BvToAv(BiliVideoClient.AvToBv(aid)));
        }

        Assert.Throws<ArgumentOutOfRangeException>(() => BiliVideoClient.AvToBv(-1));
        Assert.Throws<ArgumentException>(() => BiliVideoClient.BvToAv("BV0000000000"));
    }

    [Fact]
    public void ExtractBvid_SupportsLinksAvAndPageIndex()
    {
        Assert.Equal("BV17x411w7KC", BiliVideoClient.ExtractBvid("BV17x411w7KC"));
        Assert.Equal(
            "BV17x411w7KC",
            BiliVideoClient.ExtractBvid("https://www.bilibili.com/video/BV17x411w7KC?p=2"));
        Assert.Equal(
            "BV17x411w7KC",
            BiliVideoClient.ExtractBvid("https://b23.tv/BV17x411w7KC"));
        Assert.Equal("BV17x411w7KC", BiliVideoClient.ExtractBvid("点播BV17x411w7KC谢谢"));
        Assert.Equal("BV17x411w7KC", BiliVideoClient.ExtractBvid("点播 av170001"));
        Assert.Equal(
            "BV17x411w7KC",
            BiliVideoClient.ExtractBvid("https://www.bilibili.com/video/av170001?p=3"));
        Assert.Null(BiliVideoClient.ExtractBvid("bv17x411w7kc"));
        Assert.Null(BiliVideoClient.ExtractBvid("xBV17x411w7KC"));
        Assert.Null(BiliVideoClient.ExtractBvid("没有视频编号"));

        Assert.Equal(1, BiliVideoClient.ExtractPIndex("BV17x411w7KC"));
        Assert.Equal(2, BiliVideoClient.ExtractPIndex("BV17x411w7KC p=2"));
        Assert.Equal(
            3,
            BiliVideoClient.ExtractPIndex("https://www.bilibili.com/video/BV17x411w7KC?p=3&t=10"));
        Assert.Equal(2, BiliVideoClient.ExtractPIndex("点播p=2"));
        Assert.Equal(1, BiliVideoClient.ExtractPIndex("https://www.bilibili.com/video/BV17x411w7KC?p=0"));
        Assert.Equal(4, BiliVideoClient.ExtractPIndex("P=4"));
    }

    [Fact]
    public void WbiAndAppSign_MatchPythonReferenceVectors()
    {
        var signed = BiliWebLoginClient.WbiSign(
            new Dictionary<string, object?>
            {
                ["id"] = 123,
                ["msg"] = "a!b'c(d)*e"
            },
            "7cd084941338484aae1ad9425b84077c",
            "4932caff0ff746eab6042ad3e5f91fc8",
            wts: 1700000000);
        Assert.Equal("123", signed["id"]);
        Assert.Equal("abcde", signed["msg"]);
        Assert.Equal("1700000000", signed["wts"]);
        Assert.Equal("10fdad663622c899123a849e0c54ba20", signed["w_rid"]);

        var app = BiliWebLoginClient.AppSign(
            new Dictionary<string, object?>
            {
                ["local_id"] = "0",
                ["platform"] = "android",
                ["mobi_app"] = "android_hd"
            },
            timestamp: 1700000000);
        Assert.Equal("dd272e45c74b628f1fb818a56127c4f1", app["sign"]);
        Assert.Equal("1700000000", app["ts"]);
        Assert.Equal("dfca71928277209b", app["appkey"]);
    }

    [Fact]
    public void Protocol_PackUnpackHandlesHeaderFragmentationAndCompression()
    {
        var packet = BiliProtocol.PackPacket("{}", BiliProtocol.OpHeartbeat, 1, 1);
        Assert.Equal(18, packet.Length);
        Assert.Equal(
            "00000012001000010000000200000001",
            Convert.ToHexString(packet.AsSpan(0, 16)).ToLowerInvariant());
        var header = BiliProtocol.UnpackHeader(packet.AsSpan(0, BiliProtocol.HeaderSize));
        Assert.Equal(18u, header.TotalLength);
        Assert.Equal(16, header.HeaderLength);
        Assert.Equal(1, header.Version);
        Assert.Equal<uint>(BiliProtocol.OpHeartbeat, header.Operation);
        Assert.Equal(1u, header.Sequence);

        var first = BiliProtocol.PackPacket(Encoding.UTF8.GetBytes("first"), BiliProtocol.OpDanmakuMessage, 0, 1);
        var second = BiliProtocol.PackPacket(Encoding.UTF8.GetBytes("second"), BiliProtocol.OpDanmakuMessage, 0, 2);
        var buffer = new BiliPacketBuffer();
        var flattened = new List<BiliProtocolPacket>();
        foreach (var value in first.Concat(second))
        {
            flattened.AddRange(buffer.Feed(new[] { value }));
        }
        Assert.Equal(0, buffer.PendingBytes);
        Assert.Equal(2, flattened.Count);
        Assert.Equal("first", Encoding.UTF8.GetString(flattened[0].Body));
        Assert.Equal("second", Encoding.UTF8.GetString(flattened[1].Body));

        var innerOne = BiliProtocol.PackPacket(Encoding.UTF8.GetBytes("{\"n\":1}"), 5, 0, 1);
        var innerTwo = BiliProtocol.PackPacket(Encoding.UTF8.GetBytes("{\"n\":2}"), 5, 0, 1);
        var innerThree = BiliProtocol.PackPacket(Encoding.UTF8.GetBytes("{\"n\":3}"), 5, 0, 1);
        var innerFour = BiliProtocol.PackPacket(Encoding.UTF8.GetBytes("{\"n\":4}"), 5, 0, 1);
        var zlibOuter = BiliProtocol.PackPacket(ZlibCompress(innerOne), 5, 2, 1);
        var brotliOuter = BiliProtocol.PackPacket(BrotliCompress(innerTwo), 5, 3, 1);
        var nestedZlib = BiliProtocol.PackPacket(ZlibCompress(innerThree), 5, 2, 1);
        var nestedOuter = BiliProtocol.PackPacket(BrotliCompress(nestedZlib), 5, 2, 1);
        var brotliVersionTwo = BiliProtocol.PackPacket(BrotliCompress(innerFour), 5, 2, 1);
        var stream = zlibOuter.Concat(brotliOuter).Concat(nestedOuter).Concat(brotliVersionTwo).ToArray();

        var compressedBuffer = new BiliPacketBuffer();
        var decoded = new List<BiliProtocolPacket>();
        for (var offset = 0; offset < stream.Length; offset += 7)
        {
            decoded.AddRange(compressedBuffer.Feed(stream.AsSpan(offset, Math.Min(7, stream.Length - offset))));
        }
        Assert.Equal(0, compressedBuffer.PendingBytes);
        Assert.Equal(4, decoded.Count);
        Assert.Equal("{\"n\":1}", Encoding.UTF8.GetString(decoded[0].Body));
        Assert.Equal("{\"n\":2}", Encoding.UTF8.GetString(decoded[1].Body));
        Assert.Equal("{\"n\":3}", Encoding.UTF8.GetString(decoded[2].Body));
        Assert.Equal("{\"n\":4}", Encoding.UTF8.GetString(decoded[3].Body));
        Assert.All(decoded, item => Assert.Equal(BiliProtocol.OpDanmakuMessage, item.Operation));

        var invalidLength = BiliProtocol.PackPacket("{}", 5, 0, 1);
        BinaryPrimitives.WriteUInt32BigEndian(invalidLength.AsSpan(0, 4), 10);
        Assert.Throws<BiliProtocolException>(() => new BiliPacketBuffer().Feed(invalidLength));
        var invalidCompression = BiliProtocol.PackPacket(
            Encoding.UTF8.GetBytes("not-a-compressed-payload"),
            5,
            2,
            1);
        Assert.Throws<BiliProtocolException>(() => new BiliPacketBuffer().Feed(invalidCompression));
    }

    [Fact]
    public void DanmakuParser_MapsLegacyGiftAndSuperChatKinds()
    {
        const string legacyJson = """
            {
              "cmd": "DANMU_MSG:4:0:2:2:2:0",
              "info": [
                [0, 1, 25, 16777215, 1700000000000],
                "点歌 晴天",
                [12345, "观众甲", 1, 0],
                [6, "粉丝牌", 0, 0, 16711680],
                [12],
                [],
                0,
                3
              ]
            }
            """;
        var danmaku = BiliProtocol.ExtractDanmaku(legacyJson);
        Assert.NotNull(danmaku);
        Assert.Equal("danmaku", danmaku!.Kind);
        Assert.Equal("12345", danmaku.Uid);
        Assert.Equal("观众甲", danmaku.Uname);
        Assert.Equal("点歌 晴天", danmaku.Msg);
        Assert.True(danmaku.IsAdmin);
        Assert.True(danmaku.IsRoomAdmin);
        Assert.Equal(3, danmaku.GuardLevel);
        Assert.Equal("粉丝牌", danmaku.MedalName);
        Assert.Equal(6, danmaku.MedalLevel);
        Assert.Equal("#ff0000", danmaku.MedalColor);
        Assert.Equal(12, danmaku.UserLevel);
        Assert.Equal("", danmaku.Color);
        Assert.Equal(1700000000.0, danmaku.Timestamp);

        const string giftJson = """
            {
              "cmd": "SEND_GIFT",
              "data": {
                "uid": 9,
                "uname": "送礼甲",
                "giftName": "辣条",
                "num": 2,
                "total_coin": 200,
                "timestamp": 1700000000
              }
            }
            """;
        var gift = BiliProtocol.ExtractDanmaku(giftJson);
        Assert.NotNull(gift);
        Assert.Equal("gift", gift!.Kind);
        Assert.Equal("辣条", gift.GiftName);
        Assert.Equal(2, gift.GiftNum);
        Assert.Equal(0.2, gift.Price, 6);

        const string superChatJson = """
            {
              "cmd": "SUPER_CHAT_MESSAGE",
              "data": {
                "uid": 10,
                "user_info": {"uname": "醒目甲"},
                "message": "加油",
                "price": 30,
                "timestamp": 1700000001
              }
            }
            """;
        var superChat = BiliProtocol.ExtractDanmaku(superChatJson);
        Assert.NotNull(superChat);
        Assert.Equal("super_chat", superChat!.Kind);
        Assert.Equal(30, superChat.Price);
        Assert.Equal("加油", superChat.Msg);
    }

    [Fact]
    public void OpenApiAuth_MatchesOfficialSignatureVector()
    {
        var signatureString = BiliOpenApiAuth.BuildSignatureString(
            "xxxx",
            "fa6837e35b2f591865b288dfd859ce9d",
            "ad184c09-095f-91c3-0849-230dd3744045",
            1624594467);
        Assert.Equal(
            "x-bili-accesskeyid:xxxx\n" +
            "x-bili-content-md5:fa6837e35b2f591865b288dfd859ce9d\n" +
            "x-bili-signature-method:HMAC-SHA256\n" +
            "x-bili-signature-nonce:ad184c09-095f-91c3-0849-230dd3744045\n" +
            "x-bili-signature-version:1.0\n" +
            "x-bili-timestamp:1624594467",
            signatureString);
        Assert.Equal(
            "a81c50234b6bbf15bc56e387ee4f19c6f871af2f70b837dc56db16517d4a341f",
            BiliOpenApiAuth.ComputeSignature("JzOzZfSHeYYnAMZ", signatureString));

        var body = Encoding.UTF8.GetBytes("{\"code\":\"123456\"}");
        var headers = BiliOpenApiAuth.BuildSignedHeaders(
            "ak",
            "sk",
            body,
            timestamp: 1700000000,
            nonce: "n-1");
        Assert.Equal(BiliOpenApiAuth.Md5Hex(body), headers["x-bili-content-md5"]);
        Assert.Equal("1700000000", headers["x-bili-timestamp"]);
        Assert.Equal("application/json", headers["Content-Type"]);
        Assert.Equal(64, headers["Authorization"].Length);
    }

    [Fact]
    public void QrLoginFlow_ExtractsHeaderAndBodyCookiesAndPersistsPythonFormat()
    {
        var directory = NewTempDir();
        try
        {
            var handler = new RoutingHandler(request =>
            {
                var url = request.RequestUri?.AbsoluteUri ?? "";
                if (url.Contains("qrcode/auth_code", StringComparison.Ordinal))
                {
                    return JsonResponse(new
                    {
                        code = 0,
                        data = new
                        {
                            auth_code = "auth-test",
                            url = "https://passport.bilibili.com/qr-test"
                        }
                    });
                }
                if (url.Contains("qrcode/poll", StringComparison.Ordinal))
                {
                    var response = JsonResponse(new
                    {
                        code = 0,
                        message = "ok",
                        data = new
                        {
                            cookie_info = new
                            {
                                cookies = new[]
                                {
                                    new { name = "SESSDATA", value = "sess-123" },
                                    new { name = "bili_jct", value = "csrf-123" },
                                    new { name = "DedeUserID", value = "777" }
                                }
                            }
                        }
                    });
                    response.Headers.TryAddWithoutValidation(
                        "Set-Cookie",
                        "buvid3=header-buvid; Path=/; Domain=.bilibili.com");
                    return response;
                }
                if (url.Contains("/nav", StringComparison.Ordinal))
                {
                    return JsonResponse(new
                    {
                        code = 0,
                        data = new
                        {
                            isLogin = true,
                            mid = 777,
                            uname = "主播昵称",
                            face = "https://example.test/face.png"
                        }
                    });
                }
                return new HttpResponseMessage(HttpStatusCode.NotFound);
            });
            var store = new ConfigStore(directory);
            var client = new BiliWebLoginClient(store, handler);

            var qr = client.GetQr();
            Assert.Equal("auth-test", qr["auth_code"]);
            Assert.Equal("https://passport.bilibili.com/qr-test", qr["url"]);

            var poll = client.PollQr("auth-test");
            Assert.Equal("success", poll["status"]);
            Assert.Equal("主播昵称", poll["nickname"]);
            Assert.Equal("777", poll["mid"]);
            var user = Assert.IsType<Dictionary<string, string>>(poll["user"]);
            Assert.Equal(
                new[] { "avatar_url", "nickname", "user_id" },
                user.Keys.OrderBy(x => x, StringComparer.Ordinal));
            Assert.Equal("777", user["user_id"]);
            Assert.Equal("sess-123", client.GetCookies()["SESSDATA"]);
            Assert.Equal("header-buvid", client.GetCookies()["buvid3"]);

            var sessionPath = Path.Combine(directory, "bili_session.json");
            Assert.True(File.Exists(sessionPath));
            using (var document = JsonDocument.Parse(File.ReadAllText(sessionPath, Encoding.UTF8)))
            {
                var root = document.RootElement;
                Assert.Equal("sess-123", root.GetProperty("cookies").GetProperty("SESSDATA").GetString());
                Assert.Equal("777", root.GetProperty("cookies").GetProperty("DedeUserID").GetString());
                Assert.Equal("header-buvid", root.GetProperty("cookies").GetProperty("buvid3").GetString());
                Assert.False(string.IsNullOrWhiteSpace(root.GetProperty("buvid").GetString()));
                var savedUser = root.GetProperty("user");
                Assert.Equal("777", savedUser.GetProperty("user_id").GetString());
                Assert.Equal("主播昵称", savedUser.GetProperty("nickname").GetString());
                Assert.Equal(3, savedUser.EnumerateObject().Count());
            }

            var restored = new BiliWebLoginClient(store, handler);
            Assert.True(restored.IsLoggedIn());
            var account = restored.GetAccount();
            Assert.NotNull(account);
            Assert.Equal("777", account!["user_id"]);
            Assert.Equal("主播昵称", account["nickname"]);
            Assert.Equal("https://example.test/face.png", account["avatar_url"]);
            Assert.False(account.ContainsKey("mid"));

            restored.Logout();
            Assert.False(File.Exists(sessionPath));
            Assert.False(restored.IsLoggedIn());
        }
        finally
        {
            Directory.Delete(directory, recursive: true);
        }
    }

    [Fact]
    public void SessionFile_ReadsPythonFormatWithoutModifyingSource()
    {
        var directory = NewTempDir();
        try
        {
            var realSession = Path.Combine(
                Environment.GetFolderPath(Environment.SpecialFolder.ApplicationData),
                "BiliOrderSong",
                "bili_session.json");
            var target = Path.Combine(directory, "bili_session.json");
            if (File.Exists(realSession))
            {
                File.Copy(realSession, target);
            }
            else
            {
                File.WriteAllText(
                    target,
                    """
                    {
                      "cookies": {
                        "buvid3": "PYTHON-BUVID3",
                        "buvid4": "PYTHON-BUVID4"
                      },
                      "user": null,
                      "buvid": "XY227C825E750E76D2EF809DF5077F9DEF4DA"
                    }
                    """,
                    new UTF8Encoding(false));
            }

            var expectedBytes = File.ReadAllBytes(target);
            using var expectedDocument = JsonDocument.Parse(expectedBytes);
            var expectedRoot = expectedDocument.RootElement;
            var expectedCookies = new Dictionary<string, string>(StringComparer.Ordinal);
            foreach (var property in expectedRoot.GetProperty("cookies").EnumerateObject())
            {
                expectedCookies[property.Name] = property.Value.GetString() ?? "";
            }

            var store = new ConfigStore(directory);
            var client = new BiliWebLoginClient(store);
            var actualCookies = client.GetCookies();
            Assert.Equal(expectedCookies.Count, actualCookies.Count);
            foreach (var pair in expectedCookies)
            {
                Assert.Equal(pair.Value, actualCookies[pair.Key]);
            }
            if (expectedCookies.TryGetValue("buvid3", out var expectedBuvid3) && expectedBuvid3.Length > 0)
            {
                Assert.Equal(expectedBuvid3, client.GetBuvid3());
            }
            var savedUser = expectedRoot.GetProperty("user");
            if (savedUser.ValueKind == JsonValueKind.Object &&
                savedUser.TryGetProperty("user_id", out var expectedUid) &&
                !string.IsNullOrWhiteSpace(expectedUid.GetString()))
            {
                var account = client.GetAccount();
                Assert.NotNull(account);
                Assert.Equal(expectedUid.GetString(), account!["user_id"]);
            }
            Assert.Equal(expectedBytes, File.ReadAllBytes(target));
        }
        finally
        {
            Directory.Delete(directory, recursive: true);
        }
    }

    [Fact]
    public void DownloadAudioLocal_UsesBackupUrlAndRefererWithAtomicTempFile()
    {
        var directory = NewTempDir();
        try
        {
            var expectedBytes = Enumerable.Range(0, 16384).Select(index => (byte)(index % 251)).ToArray();
            var handler = new RoutingHandler(request =>
            {
                var url = request.RequestUri?.AbsoluteUri ?? "";
                if (url.Contains("/nav", StringComparison.Ordinal))
                {
                    return JsonResponse(new
                    {
                        code = 0,
                        data = new
                        {
                            wbi_img = new
                            {
                                img_url = "https://i0.hdslb.com/bfs/wbi/7cd084941338484aae1ad9425b84077c.png",
                                sub_url = "https://i0.hdslb.com/bfs/wbi/4932caff0ff746eab6042ad3e5f91fc8.png"
                            }
                        }
                    });
                }
                if (url.Contains("player/playurl", StringComparison.Ordinal))
                {
                    return JsonResponse(new
                    {
                        code = 0,
                        data = new
                        {
                            dash = new
                            {
                                audio = new[]
                                {
                                    new
                                    {
                                        id = 30280,
                                        bandwidth = 192000,
                                        codecs = "mp4a.40.2",
                                        base_url = "https://primary.example/audio.m4s",
                                        backup_url = new[] { "https://backup.example/audio.m4s" }
                                    }
                                }
                            }
                        }
                    });
                }
                if (url.StartsWith("https://primary.example/", StringComparison.Ordinal))
                {
                    return new HttpResponseMessage(HttpStatusCode.Forbidden);
                }
                if (url.StartsWith("https://backup.example/", StringComparison.Ordinal))
                {
                    var response = new HttpResponseMessage(HttpStatusCode.OK)
                    {
                        Content = new ByteArrayContent(expectedBytes)
                    };
                    response.Content.Headers.TryAddWithoutValidation("Content-Type", "audio/mp4");
                    return response;
                }
                return new HttpResponseMessage(HttpStatusCode.NotFound);
            });

            var client = new BiliVideoClient(handler: handler);
            var cacheDir = Path.Combine(directory, "cache");
            var info = new BiliVideoInfo
            {
                Bvid = "BV17x411w7KC",
                Cid = 279786,
                P = 1,
                Title = "测试"
            };
            var path = client.DownloadAudioLocal(info, cacheDir, "SESSDATA=test");
            Assert.Equal(Path.Combine(cacheDir, "BV17x411w7KC.m4a"), path);
            Assert.Equal(expectedBytes, File.ReadAllBytes(path));
            Assert.Empty(Directory.GetFiles(cacheDir, "*.tmp"));

            var backupRequest = handler.Requests.Single(
                item => item.Uri.StartsWith("https://backup.example/", StringComparison.Ordinal));
            Assert.Equal("https://www.bilibili.com/", backupRequest.Headers["Referer"]);
            Assert.Contains("Mozilla/5.0", backupRequest.Headers["User-Agent"]);
            Assert.Equal("SESSDATA=test", backupRequest.Headers["Cookie"]);

            var playRequest = handler.Requests.Single(
                item => item.Uri.Contains("player/playurl", StringComparison.Ordinal));
            Assert.Contains("w_rid=", playRequest.Uri);
            Assert.Contains("wts=", playRequest.Uri);
            Assert.Contains("fnval=16", playRequest.Uri);
        }
        finally
        {
            Directory.Delete(directory, recursive: true);
        }
    }

    [Fact]
    public void DownloadAudioLocal_CleansOldCacheEntriesToTwenty()
    {
        var directory = NewTempDir();
        try
        {
            var cacheDir = Path.Combine(directory, "cache");
            Directory.CreateDirectory(cacheDir);
            var now = DateTime.UtcNow;
            for (var index = 0; index < 24; index++)
            {
                var oldPath = Path.Combine(cacheDir, $"old_{index:00}.m4a");
                File.WriteAllBytes(oldPath, new byte[] { 1, 2, 3 });
                File.SetLastWriteTimeUtc(oldPath, now.AddHours(-index - 2));
            }
            var target = Path.Combine(cacheDir, "BV17x411w7KC.m4a");
            File.WriteAllBytes(target, new byte[] { 4, 5, 6, 7 });
            File.SetLastWriteTimeUtc(target, now);

            var client = new BiliVideoClient();
            var result = client.DownloadAudioLocal(
                new BiliVideoInfo { Bvid = "BV17x411w7KC", Cid = 1, P = 1 },
                cacheDir,
                "");

            Assert.Equal(target, result);
            Assert.True(File.Exists(target));
            Assert.Equal(20, Directory.GetFiles(cacheDir, "*.m4a").Length);
            Assert.False(File.Exists(Path.Combine(cacheDir, "old_23.m4a")));
        }
        finally
        {
            Directory.Delete(directory, recursive: true);
        }
    }

    [Fact]
    public void Live_GetQr_ReturnsRealAuthCodeAndUrl()
    {
        var directory = NewTempDir();
        try
        {
            var client = new BiliWebLoginClient(new ConfigStore(directory));
            var result = client.GetQr();
            Assert.False(string.IsNullOrWhiteSpace(result["auth_code"]));
            Assert.StartsWith("https://", result["url"]);
            Assert.Contains("auth_code=", result["url"]);
            Assert.True(result["auth_code"].Length >= 16);
        }
        finally
        {
            Directory.Delete(directory, recursive: true);
        }
    }

    [Fact]
    public void Live_ResolveAndDownloadAudio_ReturnsRealM4aFile()
    {
        if (Environment.GetEnvironmentVariable("BILI_SKIP_LIVE_NETWORK_TESTS") == "1") return;
        var directory = NewTempDir();
        try
        {
            var store = new ConfigStore(Path.Combine(directory, "config"));
            var login = new BiliWebLoginClient(store);
            var video = new BiliVideoClient(login);

            var info = video.Resolve("点播 BV17x411w7KC");
            Assert.Equal("BV17x411w7KC", info.Bvid);
            Assert.Equal(1, info.P);
            Assert.True(info.Cid > 0);
            Assert.False(string.IsNullOrWhiteSpace(info.Title));
            Assert.False(string.IsNullOrWhiteSpace(info.OwnerName));
            Assert.True(info.Duration > 0);
            Assert.StartsWith("https://", info.Pic);

            var cacheDir = Path.Combine(directory, "audio");
            var path = video.DownloadAudioLocal(info, cacheDir, "");
            Assert.Equal(Path.Combine(cacheDir, "BV17x411w7KC.m4a"), path);
            Assert.True(File.Exists(path));
            Assert.True(new FileInfo(path).Length > 10 * 1024);
            Assert.Empty(Directory.GetFiles(cacheDir, "*.tmp"));
        }
        finally
        {
            Directory.Delete(directory, recursive: true);
        }
    }

    private static byte[] ZlibCompress(byte[] input)
    {
        using var output = new MemoryStream();
        using (var zlib = new ZLibStream(output, CompressionLevel.Optimal, leaveOpen: true))
        {
            zlib.Write(input);
        }
        return output.ToArray();
    }

    private static byte[] BrotliCompress(byte[] input)
    {
        using var output = new MemoryStream();
        using (var brotli = new BrotliStream(output, CompressionLevel.Optimal, leaveOpen: true))
        {
            brotli.Write(input);
        }
        return output.ToArray();
    }

    private static HttpResponseMessage JsonResponse(object payload)
    {
        return new HttpResponseMessage(HttpStatusCode.OK)
        {
            Content = new StringContent(
                JsonSerializer.Serialize(payload),
                Encoding.UTF8,
                "application/json")
        };
    }

    private sealed class RoutingHandler : HttpMessageHandler
    {
        private readonly Func<HttpRequestMessage, HttpResponseMessage> _responder;
        private readonly object _lock = new();

        public RoutingHandler(Func<HttpRequestMessage, HttpResponseMessage> responder)
        {
            _responder = responder;
        }

        public List<RecordedRequest> Requests { get; } = new();

        protected override HttpResponseMessage Send(
            HttpRequestMessage request,
            CancellationToken cancellationToken)
        {
            Record(request);
            return _responder(request);
        }

        protected override Task<HttpResponseMessage> SendAsync(
            HttpRequestMessage request,
            CancellationToken cancellationToken)
        {
            cancellationToken.ThrowIfCancellationRequested();
            Record(request);
            return Task.FromResult(_responder(request));
        }

        private void Record(HttpRequestMessage request)
        {
            var headers = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
            foreach (var header in request.Headers)
            {
                headers[header.Key] = string.Join(",", header.Value);
            }
            lock (_lock)
            {
                Requests.Add(new RecordedRequest(request.RequestUri?.AbsoluteUri ?? "", headers));
            }
        }
    }

    private sealed record RecordedRequest(string Uri, Dictionary<string, string> Headers);
}
