using System.Buffers.Binary;
using System.IO;
using System.Net;
using System.Net.Http;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using BiliOrderSong.Core.Config;
using BiliOrderSong.Core.Crypto;
using BiliOrderSong.Core.Netease;
using BiliOrderSong.Core.Services;
using Xunit;
using Xunit.Abstractions;

namespace BiliOrderSong.Tests;

public sealed class NeteaseTests
{
    private const string EapiExpectedParams =
        "1CA81A97B7BAEB099F29A9B99A25CD6E58E7BA5B35F25231033065C776830C0A" +
        "CD212933C9432002B586ED0F458155F6EA892F94EF3A31435BF7EDAD426FF25B" +
        "BCBBA299260CDFB7EBCB8F0E5180DA910ECA318F4CC898FC311703CB0E62ADB7D" +
        "B16D02C56814EF08C9C73B88377C98F40836C9197929379A5BFDC5B157D08BB4" +
        "0836C9197929379A5BFDC5B157D08BB9AE11F760A1C11EA76688A816F701E12B" +
        "7238B91D8B3E4166975A214A35A3F7D2B0D6A0882D456EED6CD91FA65AFC75CF" +
        "6B43031D37569A16E5D5B57EE5C077753143B7A854FFA1FC90FD59984721E5B0" +
        "2305678611C4784C87BF35DD84290F2F888C9A5B2A8CE11FA5F39D35F7A65782" +
        "FD6261BD843816D03B496227E3A9F297F7A51AB472F3ABE41472479842695B2";

    private const string WeapiExpectedParams =
        "Vw2PJJV4ootmDH5ZCPTGOAR6pNv7AcTg7jofomLtB+da1uoxQMnGl/VqIbq5F7D09HG" +
        "FMtVPaHTe8m71+Ru9E3WUmmWSEP6jkhe1590K5uMXqtThRDpH9nIfa3gD9AgcI6kFkg" +
        "mv40v5tNB38GO/Bg==";

    private const string WeapiExpectedEncSecKey =
        "d15a1683c992095d0c234c19966605c5c5964911268bbeda8cb8d08d834913e59d5" +
        "3b32358903a121b5fca784c1f5ae44951fd02524df58ecc98e52cc7cf8689b42c2" +
        "e93ddf05b0592512d87f5960467e2f086c018849d76014d323500e30f13ef4caf" +
        "bb0cf5a66731a3f1776c75ca35d0062dac70a3e33245afabcf47938487";

    private const string RsaExpected =
        "35701388baf89fed412e11269b9c76625d095ecaf17f03fa018abe19ea2d38b949d" +
        "ebf242ee39a71ca1f6cda71b1b86a45aa909ee27f7e78e267d34e732f0de94820" +
        "6c3340a788d0003372183e2f753c1f78b66ac23d134ac1fc9b993156520ea826b8" +
        "aa89a962d4491b4b8d7e08738e1da9b07aa39bf4a7ef0b1c210728cd52";

    private readonly ITestOutputHelper _output;

    public NeteaseTests(ITestOutputHelper output)
    {
        _output = output;
    }

    [Fact]
    public void Aes_Cbc_Ecb_Roundtrip_And_Pkcs7()
    {
        var key = Encoding.ASCII.GetBytes("0123456789abcdef");
        var iv = Encoding.ASCII.GetBytes("0102030405060708");
        var plain = Encoding.UTF8.GetBytes("hello netease 周杰伦");

        var cbc = NeteaseCrypto.AesCbcEncrypt(plain, key, iv);
        Assert.Equal(0, cbc.Length % 16);
        Assert.Equal(plain, NeteaseCrypto.AesCbcDecrypt(cbc, key, iv));

        var ecb = NeteaseCrypto.AesEcbEncrypt(plain, key);
        Assert.Equal(0, ecb.Length % 16);
        Assert.Equal(plain, NeteaseCrypto.AesEcbDecrypt(ecb, key));
    }

    [Fact]
    public void Eapi_Encrypt_Decrypt_Roundtrip_And_Known_Vector()
    {
        const string path = "/api/login/qrcode/unikey";
        var data = new Dictionary<string, object?>
        {
            ["type"] = 3,
            ["备注"] = "周杰伦",
        };
        var header = new Dictionary<string, object?>
        {
            ["deviceId"] = new string('A', 52),
            ["os"] = "pc",
            ["appver"] = "3.1.17.204416",
            ["requestId"] = "1700000000000_0001",
        };

        var parameters = NeteaseCrypto.EapiEncrypt(path, data, header);
        Assert.Equal(parameters, parameters.ToUpperInvariant());
        Assert.Equal(EapiExpectedParams, parameters);

        var plain = NeteaseCrypto.EapiDecrypt(parameters);
        var parts = plain.Split(NeteaseCrypto.EapiSeparator);
        Assert.Equal(3, parts.Length);
        Assert.Equal(path, parts[0]);
        Assert.Equal(NeteaseCrypto.EapiDigest(path, parts[1]), parts[2]);
        Assert.Equal("b708b88439a9503157dfc9e11d2e2274", parts[2]);

        var (decryptedPath, payload) = NeteaseCrypto.EapiDecryptPayload(parameters);
        Assert.Equal(path, decryptedPath);
        Assert.Equal(3, payload.GetProperty("type").GetInt32());
        Assert.Equal("周杰伦", payload.GetProperty("备注").GetString());
        Assert.False(payload.GetProperty("e_r").GetBoolean());
        Assert.Equal(new string('A', 52), payload.GetProperty("header").GetProperty("deviceId").GetString());
    }

    [Fact]
    public void Eapi_Digest_Matches_Known_Vector()
    {
        const string path = "/api/song/detail";
        const string text = "{\"c\":\"[{\\\"id\\\":123}]\",\"e_r\":false}";
        Assert.Equal("4ad42a540dfef6e0febbf556b1864bf1", NeteaseCrypto.EapiDigest(path, text));
    }

    [Fact]
    public void Weapi_Encrypt_Decrypt_Roundtrip_And_Known_Vector()
    {
        const string secretKey = "abcdefghijklmnop";
        var data = new Dictionary<string, object?>
        {
            ["s"] = "周杰伦",
            ["limit"] = 5,
            ["offset"] = 0,
            ["csrf_token"] = "csrf-123",
        };

        var encoded = NeteaseCrypto.WeapiEncrypt(data, secretKey);
        Assert.Equal(new[] { "params", "encSecKey" }, encoded.Keys.ToArray());
        Assert.Equal(WeapiExpectedParams, encoded["params"]);
        Assert.Equal(WeapiExpectedEncSecKey, encoded["encSecKey"]);
        Assert.Equal(256, encoded["encSecKey"].Length);
        Assert.Equal(encoded["encSecKey"].ToLowerInvariant(), encoded["encSecKey"]);

        var decrypted = NeteaseCrypto.WeapiDecrypt(encoded["params"], secretKey);
        Assert.Equal("周杰伦", decrypted.GetProperty("s").GetString());
        Assert.Equal(5, decrypted.GetProperty("limit").GetInt32());
        Assert.Equal("csrf-123", decrypted.GetProperty("csrf_token").GetString());

        var first = NeteaseCrypto.WeapiEncrypt(data);
        var second = NeteaseCrypto.WeapiEncrypt(data);
        Assert.NotEqual(first["params"], second["params"]);
        Assert.NotEqual(first["encSecKey"], second["encSecKey"]);
        Assert.Equal(256, first["encSecKey"].Length);
        Assert.Throws<ArgumentException>(() =>
            NeteaseCrypto.WeapiEncrypt(data, "short"));
    }

    [Fact]
    public void Rsa_Encrypt_Matches_Python_Vector()
    {
        var encrypted = NeteaseCrypto.RsaEncrypt("0123456789abcdef");
        Assert.Equal(RsaExpected, encrypted);
        Assert.Equal(256, encrypted.Length);
    }

    [Fact]
    public void Ncbl_Play_Record_And_ChaCha20_Match_Python_Vector()
    {
        var (line, record) = NcblEncoder.BuildPlayRecord(
            "3675689365",
            109000,
            "standard",
            seconds: 30,
            ended: false,
            timestampMs: 1700000000000);
        Assert.Contains("\u0001_pld\u0001", line);
        Assert.Equal(30, record["time"]);
        Assert.Equal("ui", record["end"]);
        Assert.Equal(128, record["bitrate"]);
        Assert.Equal(
            "cff383f9b8f160bd56c8ef47d3f83844afc565546c0d5af6c9ff4161ee9720c6",
            Sha256Hex(Encoding.UTF8.GetBytes(line)));

        var (startLine, startRecord) = NcblEncoder.BuildPlayRecord(
            "3675689365",
            109000,
            "exhigh",
            timestampMs: 1700000000000);
        Assert.Contains("\u0001_plv\u0001", startLine);
        Assert.Equal(2, startRecord["app_mode"]);
        Assert.Equal(320, startRecord["bitrate"]);
        Assert.Equal(
            "47aed0e20a15ea7e70f751bebdb427fad59c3322b78898305a9b2ce358a82c7f",
            Sha256Hex(Encoding.UTF8.GetBytes(startLine)));

        var frame = NcblEncoder.EncodeNcbl(
            Encoding.UTF8.GetBytes("{\"test\":1}"),
            Encoding.UTF8.GetBytes(line),
            Enumerable.Range(0, 32).Select(value => (byte)value).ToArray(),
            Enumerable.Range(0, 16).Select(value => (byte)value).ToArray(),
            7);
        Assert.Equal("NCBL", Encoding.ASCII.GetString(frame, 0, 4));
        Assert.Equal(936, frame.Length);
        Assert.Equal(3u, BinaryPrimitives.ReadUInt32LittleEndian(frame.AsSpan(4, 4)));
        Assert.Equal((ushort)84, BinaryPrimitives.ReadUInt16LittleEndian(frame.AsSpan(8, 2)));
        Assert.Equal(
            "0136294cae02292d2c1ee672b1e78d9d789a1b3c797e29696a1c19f6e6772676",
            Sha256Hex(frame));
    }

    [Theory]
    [InlineData("3675689365", "3675689365")]
    [InlineData("https://music.163.com/song?id=3675689365", "3675689365")]
    [InlineData("https://music.163.com/#/song?id=3675689365", "3675689365")]
    [InlineData("https://music.163.com/song/3675689365", "3675689365")]
    [InlineData("晴天", null)]
    [InlineData("123", null)]
    public void ExtractSongId_Recognizes_PureId_And_MusicUrl(string input, string? expected)
    {
        Assert.Equal(expected, CommandRules.ExtractSongId(input));
    }

    [Fact]
    public void Cookie_Save_Reload_And_Legacy_Compatibility()
    {
        using var temp = new TempDirectory();
        var handler = new StubHandler(_ => JsonResponse(
            200,
            "{\"code\":803,\"userId\":\"1234567890123456789\",\"nickname\":\"测试用户\"," +
            "\"avatarUrl\":\"https://example.com/a.jpg\"}",
            "MUSIC_U=music_u_value; Path=/; Max-Age=3600",
            "__csrf=csrf_value; Path=/",
            "NMTID=ntid_value; Path=/"));
        using (var client = new NeteaseClient(new ConfigStore(temp.Path), handler))
        {
            var result = client.CheckQrLogin("key-803");
            Assert.Equal("success", result.Status);
            Assert.Equal("测试用户", result.Nickname);
            Assert.Equal("1234567890123456789", result.User?.UserId);
            Assert.Contains("MUSIC_U=music_u_value", result.Cookie);
            Assert.Single(handler.Requests);
            var request = handler.Requests[0];
            Assert.Equal("POST", request.Method);
            Assert.Equal(
                "https://interfacepc.music.163.com/eapi/login/qrcode/client/login",
                request.Url);
            var form = ParseFormBody(request.Body);
            var (path, payload) = NeteaseCrypto.EapiDecryptPayload(form["params"]);
            Assert.Equal("/api/login/qrcode/client/login", path);
            Assert.Equal("key-803", payload.GetProperty("key").GetString());
        }

        var sessionPath = Path.Combine(temp.Path, "netease_session.json");
        Assert.True(File.Exists(sessionPath));
        using (var document = JsonDocument.Parse(File.ReadAllText(sessionPath)))
        {
            var root = document.RootElement;
            Assert.Equal("music_u_value", root.GetProperty("cookies").GetProperty("MUSIC_U").GetString());
            Assert.Equal("csrf_value", root.GetProperty("cookies").GetProperty("__csrf").GetString());
            Assert.Equal("ntid_value", root.GetProperty("cookies").GetProperty("NMTID").GetString());
            var deviceId = root.GetProperty("deviceId").GetString() ?? "";
            Assert.Matches("^[0-9A-F]{52}$", deviceId);
        }

        var accountHandler = new StubHandler(_ => JsonResponse(
            200,
            "{\"code\":200,\"profile\":{\"userId\":\"789\",\"nickname\":\"账号\"," +
            "\"avatarUrl\":\"https://example.com/u.jpg\"}}",
            "__csrf=refreshed_csrf; Path=/"));
        using (var reloaded = new NeteaseClient(new ConfigStore(temp.Path), accountHandler))
        {
            Assert.True(reloaded.IsLoggedIn());
            var account = reloaded.GetAccount();
            Assert.NotNull(account);
            Assert.Equal("789", account!.UserId);
            Assert.Equal("账号", account.Nickname);
            var request = Assert.Single(accountHandler.Requests);
            Assert.Equal("GET", request.Method);
            Assert.EndsWith("/api/nuser/account/get", request.Url);
            Assert.Contains("MUSIC_U=music_u_value", request.Headers["Cookie"]);
            Assert.Contains("__csrf=csrf_value", request.Headers["Cookie"]);
        }
        using (var document = JsonDocument.Parse(File.ReadAllText(sessionPath)))
        {
            Assert.Equal(
                "refreshed_csrf",
                document.RootElement.GetProperty("cookies").GetProperty("__csrf").GetString());
        }

        using var legacyTemp = new TempDirectory();
        File.WriteAllText(
            Path.Combine(legacyTemp.Path, "netease_session.json"),
            "{\"MUSIC_U\":\"legacy_u\",\"__csrf\":\"legacy_csrf\"}");
        var legacyHandler = new StubHandler(_ => JsonResponse(
            200,
            "{\"code\":200,\"profile\":{\"userId\":\"456\",\"nickname\":\"旧格式\"}}"));
        using (var legacy = new NeteaseClient(new ConfigStore(legacyTemp.Path), legacyHandler))
        {
            Assert.True(legacy.IsLoggedIn());
            var account = legacy.GetAccount();
            Assert.Equal("旧格式", account?.Nickname);
            Assert.Contains("MUSIC_U=legacy_u", legacyHandler.Requests[0].Headers["Cookie"]);
        }
        using (var document = JsonDocument.Parse(
                   File.ReadAllText(Path.Combine(legacyTemp.Path, "netease_session.json"))))
        {
            Assert.Equal("legacy_u", document.RootElement.GetProperty("cookies").GetProperty("MUSIC_U").GetString());
            Assert.Matches("^[0-9A-F]{52}$", document.RootElement.GetProperty("deviceId").GetString() ?? "");
        }
    }

    [Fact]
    public void ReportPlay_Is_Blocked_When_Scrobble_Disabled_And_Uploads_When_Enabled()
    {
        using var temp = new TempDirectory();
        File.WriteAllText(
            Path.Combine(temp.Path, "netease_session.json"),
            "{\"cookies\":{\"MUSIC_U\":\"music_u_value\",\"__csrf\":\"csrf\"}," +
            $"\"deviceId\":\"{new string('A', 52)}\"}}");
        var disabledHandler = new StubHandler(_ => throw new InvalidOperationException("不应发送网络请求"));
        using (var client = new NeteaseClient(new ConfigStore(temp.Path), disabledHandler))
        {
            Assert.False(client.ReportPlay("3675689365", 109000, 30, false));
            Assert.Empty(disabledHandler.Requests);
        }

        string uploadedName = "";
        var enabledHandler = new StubHandler(request =>
        {
            var body = request.Content?.ReadAsByteArrayAsync().GetAwaiter().GetResult() ?? Array.Empty<byte>();
            var bodyText = Encoding.Latin1.GetString(body);
            var match = System.Text.RegularExpressions.Regex.Match(bodyText, "filename=\"(op_[^\"]+)\"");
            uploadedName = match.Success ? match.Groups[1].Value : "";
            var responseJson = JsonSerializer.Serialize(new
            {
                code = 200,
                data = new { successfiles = new[] { uploadedName } },
            });
            return JsonResponse(200, responseJson);
        });
        var enabledStore = new ConfigStore(temp.Path);
        enabledStore.Config.NeteaseScrobble = true;
        using (var client = new NeteaseClient(enabledStore, enabledHandler))
        {
            Assert.True(client.ReportPlay("3675689365", 109000, 30, false));
            var request = Assert.Single(enabledHandler.Requests);
            Assert.Equal(
                "https://clientlog3.music.163.com/api/clientlog/encrypt/upload?multiupload=true",
                request.Url);
            Assert.StartsWith("multipart/form-data; boundary=", request.Headers["Content-Type"]);
            Assert.Contains("MUSIC_U=music_u_value", request.Headers["Cookie"]);
            Assert.Contains("__remember_me=true", request.Headers["Cookie"]);
            Assert.Contains("NCBL", Encoding.Latin1.GetString(request.BodyBytes));
            Assert.StartsWith("op_", uploadedName);
        }
    }

    [Fact]
    public void GetSongUrl_Standard_Trial_Falls_Back_To_Exhigh()
    {
        using var temp = new TempDirectory();
        var trial = JsonResponse(
            200,
            "{\"code\":200,\"data\":[{\"url\":\"https://example.com/trial.mp3\"," +
            "\"freeTrialInfo\":{\"start\":0,\"end\":30}}]}");
        var handler = new StubHandler(
            _ => trial,
            _ => JsonResponse(
                200,
                "{\"code\":200,\"data\":[{\"url\":\"https://example.com/weapi-trial.mp3\"," +
                "\"freeTrialInfo\":{\"start\":0,\"end\":30}}]}"),
            _ => JsonResponse(
                200,
                "{\"code\":200,\"data\":[{\"url\":\"http://example.com/free-high.mp3\"," +
                "\"freeTrialInfo\":null}]}"));
        using var client = new NeteaseClient(new ConfigStore(temp.Path), handler);
        var url = client.GetSongUrl("3675689365", "standard");
        Assert.Equal("https://example.com/free-high.mp3", url);
        Assert.Equal(3, handler.Requests.Count);
        Assert.Equal(
            "https://interfacepc.music.163.com/eapi/song/enhance/player/url/v1",
            handler.Requests[0].Url);
        Assert.StartsWith(
            "https://music.163.com/weapi/song/enhance/player/url/v1?csrf_token=",
            handler.Requests[1].Url);
        var thirdParams = ParseFormBody(handler.Requests[2].Body)["params"];
        var (path, payload) = NeteaseCrypto.EapiDecryptPayload(thirdParams);
        Assert.Equal("/api/song/enhance/player/url/v1", path);
        Assert.Equal("exhigh", payload.GetProperty("level").GetString());
        Assert.Equal("[3675689365]", payload.GetProperty("ids").GetString());
        Assert.Equal("mp3", payload.GetProperty("encodeType").GetString());
    }

    [Fact]
    public void SearchSong_Uses_Web_Then_Weapi_Fallback()
    {
        using var temp = new TempDirectory();
        var handler = new StubHandler(
            _ => JsonResponse(500, "{\"code\":500,\"message\":\"web failed\"}"),
            _ => JsonResponse(
                200,
                "{\"code\":200,\"result\":{\"songs\":[{\"id\":1234567890123456789," +
                "\"name\":\"七里香\",\"ar\":[{\"name\":\"周杰伦\"},{\"name\":\"方文山\"}]," +
                "\"al\":{\"name\":\"七里香\",\"picUrl\":\"https://example.com/c.jpg\"}," +
                "\"dt\":299000}]}}"));
        using var client = new NeteaseClient(new ConfigStore(temp.Path), handler);
        var songs = client.SearchSong("周杰伦", 5);
        var song = Assert.Single(songs);
        Assert.Equal("1234567890123456789", song.Sid);
        Assert.Equal("七里香", song.Name);
        Assert.Equal("周杰伦 / 方文山", song.Artist);
        Assert.Equal("七里香", song.Album);
        Assert.Equal("https://example.com/c.jpg", song.CoverUrl);
        Assert.Equal(299.0, song.Duration, 3);
        Assert.Equal(2, handler.Requests.Count);
        Assert.Equal("https://music.163.com/api/cloudsearch/pc", handler.Requests[0].Url);
        Assert.Equal("POST", handler.Requests[0].Method);
        Assert.Equal("周杰伦", ParseFormBody(handler.Requests[0].Body)["s"]);
        Assert.StartsWith(
            "https://music.163.com/weapi/cloudsearch/pc?csrf_token=",
            handler.Requests[1].Url);
        var weapiForm = ParseFormBody(handler.Requests[1].Body);
        Assert.Equal(new[] { "params", "encSecKey" }, weapiForm.Keys.ToArray());
    }

    [Fact]
    public void GetSongDetail_Uses_Ids_When_C_Param_Returns_400()
    {
        using var temp = new TempDirectory();
        var handler = new StubHandler(
            _ => JsonResponse(200, "{\"code\":400,\"message\":\"参数错误\"}"),
            _ => JsonResponse(
                200,
                "{\"code\":200,\"songs\":[{\"id\":3675689365,\"name\":\"ヘルプミー\"," +
                "\"ar\":[{\"name\":\"NEKOZUME\"}],\"al\":{\"name\":\"ヘルプミー\"},\"dt\":109000}]}"));
        using var client = new NeteaseClient(new ConfigStore(temp.Path), handler);
        var songs = client.GetSongDetail(new[] { "3675689365" });
        var song = Assert.Single(songs);
        Assert.Equal("3675689365", song.Sid);
        Assert.Equal("ヘルプミー", song.Name);
        Assert.Equal(2, handler.Requests.Count);
        Assert.Equal("https://music.163.com/api/song/detail", handler.Requests[0].Url);
        Assert.Equal("[{\"id\": 3675689365}]", ParseFormBody(handler.Requests[0].Body)["c"]);
        Assert.Equal("https://music.163.com/api/song/detail", handler.Requests[1].Url);
        Assert.Equal("[3675689365]", ParseFormBody(handler.Requests[1].Body)["ids"]);
    }

    [Fact]
    public void RealNetwork_Search_Detail_Url_WithoutLogin()
    {
        if (Environment.GetEnvironmentVariable("BILI_SKIP_LIVE_NETWORK_TESTS") == "1") return;
        using var temp = new TempDirectory();
        using var client = new NeteaseClient(new ConfigStore(temp.Path));
        Assert.False(client.IsLoggedIn());
        Assert.Equal("https://music.163.com/login?codekey=abc123", client.GetQrUrl("abc123"));
        var qrKey = client.GetQrKey();
        Assert.False(string.IsNullOrWhiteSpace(qrKey));
        _output.WriteLine($"qr key length: {qrKey.Length}");

        var songs = client.SearchSong("海阔天空", 3);
        Assert.NotEmpty(songs);
        Assert.All(songs, song =>
        {
            Assert.False(string.IsNullOrWhiteSpace(song.Sid));
            Assert.False(string.IsNullOrWhiteSpace(song.Name));
            Assert.False(string.IsNullOrWhiteSpace(song.Artist));
            Assert.Equal("wy", song.Platform);
        });
        _output.WriteLine($"search: {songs[0].Sid} | {songs[0].Name} | {songs[0].Artist}");

        var details = client.GetSongDetail(new[] { "3675689365" });
        var detail = Assert.Single(details, song => song.Sid == "3675689365");
        Assert.Equal("ヘルプミー", detail.Name);
        Assert.Contains("NEKOZUME", detail.Artist);
        Assert.True(detail.Duration > 100);
        _output.WriteLine(
            $"detail: {detail.Sid} | {detail.Name} | {detail.Artist} | {detail.Album} | {detail.Duration:F1}s");

        var url = client.GetSongUrl("3675689365");
        Assert.False(string.IsNullOrWhiteSpace(url));
        Assert.StartsWith("https://", url);
        var extension = Path.GetExtension(new Uri(url!).AbsolutePath).ToLowerInvariant();
        Assert.True(
            extension is ".mp3" or ".m4a" or ".flac",
            $"unexpected audio extension: {extension}");
        _output.WriteLine($"url: {url![..Math.Min(url.Length, 120)]}... ({extension})");

        var lyric = client.GetLyric("3675689365");
        Assert.NotEmpty(lyric);
        _output.WriteLine($"lyric length: {lyric.Length}");
    }

    [Fact]
    public void RealNetwork_CopiedSession_IsLoggedIn_And_GetAccount()
    {
        var realSession = Path.Combine(
            Environment.GetFolderPath(Environment.SpecialFolder.ApplicationData),
            "BiliOrderSong",
            "netease_session.json");
        if (Environment.GetEnvironmentVariable("BILI_SKIP_LIVE_NETWORK_TESTS") == "1") return;
        if (!File.Exists(realSession))
        {
            _output.WriteLine("real session file not found; skipping login integration check");
            return;
        }

        var realBytesBefore = File.ReadAllBytes(realSession);
        using var temp = new TempDirectory();
        var copiedSession = Path.Combine(temp.Path, "netease_session.json");
        File.Copy(realSession, copiedSession);
        var readStore = new ConfigStore(temp.Path);
        readStore.Config.NeteaseScrobble = false;
        using var copiedClient = new NeteaseClient(readStore);

        Assert.True(copiedClient.IsLoggedIn());
        var account = copiedClient.GetAccount();
        if (account is null)
        {
            _output.WriteLine("copied cookie is no longer accepted by Netease; account is null");
            return;
        }
        Assert.False(string.IsNullOrWhiteSpace(account.UserId));
        Assert.False(string.IsNullOrWhiteSpace(account.Nickname));
        _output.WriteLine($"account: {account.UserId} | {account.Nickname}");
        var loggedInUrl = copiedClient.GetSongUrl("3675689365");
        Assert.False(string.IsNullOrWhiteSpace(loggedInUrl));
        Assert.StartsWith("https://", loggedInUrl);
        _output.WriteLine($"logged-in url ok: {loggedInUrl![..Math.Min(loggedInUrl.Length, 80)]}...");
        var realBytesAfter = File.ReadAllBytes(realSession);
        Assert.Equal(
            Convert.ToHexString(SHA256.HashData(realBytesBefore)),
            Convert.ToHexString(SHA256.HashData(realBytesAfter)));
        Assert.True(File.Exists(copiedSession));
    }

    private static string Sha256Hex(byte[] data)
    {
        return Convert.ToHexString(SHA256.HashData(data)).ToLowerInvariant();
    }

    private static HttpResponseMessage JsonResponse(
        int statusCode,
        string json,
        params string[] setCookies)
    {
        var response = new HttpResponseMessage((HttpStatusCode)statusCode)
        {
            Content = new StringContent(json, Encoding.UTF8, "application/json"),
        };
        foreach (var cookie in setCookies)
        {
            response.Headers.TryAddWithoutValidation("Set-Cookie", cookie);
        }
        return response;
    }

    private static Dictionary<string, string> ParseFormBody(string body)
    {
        var result = new Dictionary<string, string>(StringComparer.Ordinal);
        foreach (var part in body.Split('&'))
        {
            if (part.Length == 0) continue;
            var equalsIndex = part.IndexOf('=');
            if (equalsIndex < 0) continue;
            var key = Uri.UnescapeDataString(part[..equalsIndex].Replace('+', ' '));
            var value = part[(equalsIndex + 1)..].Replace('+', ' ');
            result[key] = Uri.UnescapeDataString(value);
        }
        return result;
    }

    private sealed class TempDirectory : IDisposable
    {
        public string Path { get; }

        public TempDirectory()
        {
            Path = System.IO.Path.Combine(
                System.IO.Path.GetTempPath(),
                "BiliOrderSong.NeteaseTests." + Guid.NewGuid().ToString("N"));
            Directory.CreateDirectory(Path);
        }

        public void Dispose()
        {
            try
            {
                if (Directory.Exists(Path)) Directory.Delete(Path, recursive: true);
            }
            catch
            {
            }
        }
    }

    private sealed class RecordedRequest
    {
        public string Method { get; }
        public string Url { get; }
        public string Body { get; }
        public byte[] BodyBytes { get; }
        public Dictionary<string, string> Headers { get; }

        public RecordedRequest(
            string method,
            string url,
            string body,
            byte[] bodyBytes,
            Dictionary<string, string> headers)
        {
            Method = method;
            Url = url;
            Body = body;
            BodyBytes = bodyBytes;
            Headers = headers;
        }
    }

    private sealed class StubHandler : HttpMessageHandler
    {
        private readonly Queue<Func<HttpRequestMessage, HttpResponseMessage>> _handlers;

        public List<RecordedRequest> Requests { get; } = new();

        public StubHandler(params Func<HttpRequestMessage, HttpResponseMessage>[] handlers)
        {
            _handlers = new Queue<Func<HttpRequestMessage, HttpResponseMessage>>(handlers);
        }

        protected override Task<HttpResponseMessage> SendAsync(
            HttpRequestMessage request,
            CancellationToken cancellationToken)
        {
            var bodyBytes = request.Content is null
                ? Array.Empty<byte>()
                : request.Content.ReadAsByteArrayAsync(cancellationToken).GetAwaiter().GetResult();
            var headers = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
            foreach (var header in request.Headers)
            {
                headers[header.Key] = string.Join(",", header.Value);
            }
            if (request.Content is not null)
            {
                foreach (var header in request.Content.Headers)
                {
                    headers[header.Key] = string.Join(",", header.Value);
                }
            }
            Requests.Add(new RecordedRequest(
                request.Method.Method,
                request.RequestUri?.ToString() ?? "",
                Encoding.UTF8.GetString(bodyBytes),
                bodyBytes,
                headers));
            if (_handlers.Count == 0)
            {
                return Task.FromResult(JsonResponse(500, "{\"code\":500}"));
            }
            return Task.FromResult(_handlers.Dequeue()(request));
        }
    }
}
