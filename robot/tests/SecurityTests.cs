using System.Security.Cryptography;
using System.Text.Json;
using ManagedRobot;
using Xunit;

namespace Robot.Tests;

public class SecurityTests
{
    readonly DateTimeOffset now = DateTimeOffset.Parse("2026-12-10T06:00:00Z");
    [Fact] public void SignedBytesAcceptedButTamperedPayloadRejected()
    {
        using var rsa = RSA.Create(2048);
        var snapshot = new Snapshot("r", now, now.AddMinutes(2), [], [], []);
        var bytes = JsonSerializer.SerializeToUtf8Bytes(snapshot, Wire.Json);
        var envelope = new SignedEnvelope(Convert.ToBase64String(bytes), Convert.ToBase64String(rsa.SignData(bytes, HashAlgorithmName.SHA256, RSASignaturePadding.Pkcs1)), "key");
        Assert.Equal("r", EnvelopeVerifier.Verify(envelope, rsa.ExportSubjectPublicKeyInfoPem(), "r", now).RobotId);
        var changed = JsonSerializer.SerializeToUtf8Bytes(snapshot with { RobotId = "other" }, Wire.Json);
        Assert.Throws<PolicyException>(() => EnvelopeVerifier.Verify(envelope with { Payload = Convert.ToBase64String(changed) }, rsa.ExportSubjectPublicKeyInfoPem(), "r", now));
    }
    [Fact] public void ValidSignatureCannotAuthorizeAnotherDeviceOrExpiredEnvelope()
    {
        using var rsa = RSA.Create(2048);
        SignedEnvelope Sign(Snapshot s) { var bytes = JsonSerializer.SerializeToUtf8Bytes(s, Wire.Json); return new(Convert.ToBase64String(bytes), Convert.ToBase64String(rsa.SignData(bytes, HashAlgorithmName.SHA256, RSASignaturePadding.Pkcs1)), "k"); }
        Assert.Throws<PolicyException>(() => EnvelopeVerifier.Verify(Sign(new("other", now, now.AddMinutes(1), [], [], [])), rsa.ExportSubjectPublicKeyInfoPem(), "r", now));
        Assert.Throws<PolicyException>(() => EnvelopeVerifier.Verify(Sign(new("r", now.AddMinutes(-2), now.AddMinutes(-1), [], [], [])), rsa.ExportSubjectPublicKeyInfoPem(), "r", now));
    }
    [Fact] public void ModelCandidateCannotAddRebootOrUnknownParameters()
    {
        var assignment = new Assignment();
        Assert.Throws<PolicyException>(() => Authorization.Validate(assignment, new() { Script = new(1, [new("computer.reboot", Wire.Element(new { }))]) }));
        Assert.Throws<PolicyException>(() => Authorization.Validate(assignment, new() { Script = new(1, [new("cpu.sample", Wire.Element(new { window_seconds = 1, command = "whoami" }))]) }));
        Authorization.Validate(assignment, new() { Script = new(1, [new("cpu.sample", Wire.Element(new { window_seconds = 1 }))]) });
    }
    [Fact] public void PathsRejectSiblingPrefixTraversalAndReparsePoints()
    {
        using var temp = new TempDirectory();
        Directory.CreateDirectory(System.IO.Path.Combine(temp.Path, "authorized"));
        Directory.CreateDirectory(System.IO.Path.Combine(temp.Path, "authorized-other"));
        var root = System.IO.Path.Combine(temp.Path, "authorized");
        Assert.Equal(root, PathPolicy.Resolve(root, [root], true));
        Assert.Throws<PolicyException>(() => PathPolicy.Resolve(System.IO.Path.Combine(temp.Path, "authorized-other"), [root], true));
        Assert.Throws<PolicyException>(() => PathPolicy.Resolve(System.IO.Path.Combine(root, "..", "authorized-other"), [root], true));
        var link = System.IO.Path.Combine(root, "junction");
        var start = new System.Diagnostics.ProcessStartInfo("cmd.exe") { UseShellExecute = false, CreateNoWindow = true, RedirectStandardOutput = true, RedirectStandardError = true };
        start.ArgumentList.Add("/c"); start.ArgumentList.Add("mklink"); start.ArgumentList.Add("/J"); start.ArgumentList.Add(link); start.ArgumentList.Add(temp.Path);
        using var process = System.Diagnostics.Process.Start(start)!;
        process.WaitForExit(); Assert.Equal(0, process.ExitCode);
        Assert.Throws<PolicyException>(() => PathPolicy.Resolve(link, [root], true));
        Directory.Delete(link);
    }
    [Fact] public void DependencyCyclesRejectedAndIndependentChainAccepted()
    {
        RegisteredTrigger Rule(string assignment, string source) => new() { Id = assignment, AssignmentId = assignment, Definition = new() { Type = "task_result", SourceAssignmentId = source } };
        Assert.Throws<PolicyException>(() => Authorization.ValidateDependencies([Rule("a", "b"), Rule("b", "a")]));
        Authorization.ValidateDependencies([Rule("b", "a"), Rule("c", "b")]);
    }
    [Fact] public void LeaseFailsOnRollbackAndMonotonicExpiry()
    {
        var time = new FakeTime(now); var lease = new LeaseClock(time);
        lease.Renew(now, now.AddSeconds(20)); Assert.True(lease.Valid(now.AddSeconds(20)));
        time.Advance(TimeSpan.FromSeconds(10)); time.Utc = now.AddSeconds(-5);
        Assert.False(lease.Valid(now.AddSeconds(20)));
        time.Utc = now.AddSeconds(5); time.Advance(TimeSpan.FromSeconds(30));
        Assert.False(lease.Valid(now.AddSeconds(20)));
    }
}
public sealed class TempDirectory : IDisposable
{
    public string Path { get; } = System.IO.Path.Combine(System.IO.Path.GetTempPath(), "robot-tests-" + Guid.NewGuid());
    public TempDirectory() => Directory.CreateDirectory(Path);
    public void Dispose() { if (Directory.Exists(Path)) Directory.Delete(Path, true); }
}
public sealed class FakeTime(DateTimeOffset utc) : TimeProvider
{
    public DateTimeOffset Utc { get; set; } = utc;
    long timestamp;
    public override DateTimeOffset GetUtcNow() => Utc;
    public override long GetTimestamp() => timestamp;
    public override long TimestampFrequency => TimeSpan.TicksPerSecond;
    public void Advance(TimeSpan elapsed) { Utc += elapsed; timestamp += elapsed.Ticks; }
}
