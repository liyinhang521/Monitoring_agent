using ManagedRobot;
using System.Security.Cryptography;
using System.Text.Json;
using Xunit;
public sealed class LinuxTests
{
    [Fact] public void LinuxCpuCountersExcludeGuestAndRejectInvalidDeltas() {
        var before = LinuxTools.ParseCpuCounters("cpu 10 20 30 40 5 6 7 8 100 200\n");
        var after = LinuxTools.ParseCpuCounters("cpu 20 20 30 50 5 6 7 8 400 500\n");
        Assert.Equal((126UL, 45UL), before); Assert.Equal(50, LinuxTools.CpuPercent(before, after));
        Assert.Throws<PolicyException>(() => LinuxTools.CpuPercent(before, before));
        Assert.Throws<PolicyException>(() => LinuxTools.CpuPercent((100, 20), (101, 30)));
    }
    [Fact] public void BootVerificationRequiresKernelBootIdAndBootTime() {
        var evidence = LinuxRebootSystem.ParseBootEvidence("aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee\n", "cpu 1 2 3 4\nbtime 1797000000\n");
        Assert.True(evidence.Verified); Assert.Equal(DateTimeOffset.FromUnixTimeSeconds(1797000000), evidence.StartedAt);
        Assert.Throws<PolicyException>(() => LinuxRebootSystem.ParseBootEvidence("bad", "btime 1797000000"));
        Assert.Throws<PolicyException>(() => LinuxRebootSystem.ParseBootEvidence(evidence.BootId, "cpu 1 2 3 4"));
    }
    [Theory] [InlineData("/var/lib/robot/a", true)] [InlineData("/var/lib/Robot/a", false)] [InlineData("/var/lib/robot-other/a", false)] [InlineData("/var/lib/robot/../secret/a", false)] [InlineData("C:\\Data", false)] [InlineData("//host/share", false)]
    public void PosixPathScopeIsCaseSensitiveAndBounded(string path, bool valid) {
        if (valid) Assert.Equal(path, PathPolicy.Lexical(path, ["/var/lib/robot"]));
        else Assert.Throws<PolicyException>(() => PathPolicy.Lexical(path, ["/var/lib/robot"]));
    }
    [Fact] public void RebootUsesSingleForceAndNeverDirectDoubleForce() {
        Assert.Equal(new[] { "--no-ask-password", "reboot" }, LinuxRebootSystem.RebootArguments(false));
        Assert.Equal(1, LinuxRebootSystem.RebootArguments(true).Count(a => a == "--force"));
        Assert.False(new LinuxAutoLoginSystem().Probe().Supported);
    }
    [Theory] [InlineData("--force")] [InlineData("a;reboot")] [InlineData("../x")] [InlineData("a.service\nreboot")]
    public void ServiceUnitCannotInjectArguments(string unit) => Assert.Throws<PolicyException>(() => LinuxTools.ServiceName(unit));
    [Fact] public void LinuxSharesSignedDeviceEnvelopeAndRejectsTampering() {
        using var key = RSA.Create(2048); var now = DateTimeOffset.UtcNow;
        var bytes = JsonSerializer.SerializeToUtf8Bytes(new Snapshot("linux", now, now.AddMinutes(1), [], [], []), Wire.Json);
        var envelope = new SignedEnvelope(Convert.ToBase64String(bytes), Convert.ToBase64String(key.SignData(bytes, HashAlgorithmName.SHA256, RSASignaturePadding.Pkcs1)), "key");
        Assert.Equal("linux", EnvelopeVerifier.Verify(envelope, key.ExportSubjectPublicKeyInfoPem(), "linux", now).RobotId);
        Assert.Throws<PolicyException>(() => EnvelopeVerifier.Verify(envelope, key.ExportSubjectPublicKeyInfoPem(), "another-device", now));
    }
}
public sealed class LinuxFactAttribute : FactAttribute { public LinuxFactAttribute() { if (!OperatingSystem.IsLinux()) Skip = "Requires native Linux; Windows cross-build cannot verify syscalls"; } }
public sealed class LinuxNativeTests
{
    [LinuxFact] public async Task FilesRejectSymlinksAndBashReportsActualOutput() {
        var root = Path.Combine(Path.GetTempPath(), "robot-native-" + Guid.NewGuid()); Directory.CreateDirectory(root);
        try {
            File.WriteAllText(Path.Combine(root, "text"), "hello"); File.CreateSymbolicLink(Path.Combine(root, "link"), Path.Combine(root, "text"));
            Assert.ThrowsAny<Exception>(() => PathPolicy.Resolve(Path.Combine(root, "link"), [root]));
            var tools = new LinuxTools("fixture"); var a = new Assignment { AllowedTools = ["command.run", "file.read", "file.write"], AllowedPaths = [root] };
            var result = await tools.Execute(a, new("command.run", Wire.Element(new { script = "printf 'actual-output'", working_directory = root, timeout_seconds = 5 })), CancellationToken.None);
            Assert.Equal("actual-output", result.Data.GetProperty("stdout").GetString());
            await Assert.ThrowsAsync<PolicyException>(() => tools.Execute(a, new("command.run", Wire.Element(new { script = "sleep 10", working_directory = root, timeout_seconds = 1 })), CancellationToken.None));
            await Assert.ThrowsAsync<PolicyException>(() => tools.Execute(a, new("file.write", Wire.Element(new { path = Path.Combine(root, "text"), content = "changed", expected_sha256 = new string('0', 64) })), CancellationToken.None));
            Assert.Equal("hello", File.ReadAllText(Path.Combine(root, "text")));
        } finally { Directory.Delete(root, true); }
    }
}
