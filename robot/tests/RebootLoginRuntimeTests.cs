using System.Text.Json;
using ManagedRobot;
using Xunit;
namespace Robot.Tests;

public class RebootLoginRuntimeTests
{
    static RebootCommand Command(bool force = false) => new() { OperationId = "op", RobotId = "r", AutoLoginOnce = true, ForceAppsClosed = force, Authorized = true, AuthorizationRef = "human:test", DeviceControlSeq = 1, ExecuteAt = DateTimeOffset.UtcNow.AddSeconds(-1), ExpiresAt = DateTimeOffset.UtcNow.AddMinutes(1), DesiredState = "EXECUTE", Reason = "synthetic only" };
    static RobotConfig Config(string path) => new() { CentralUrl = "http://127.0.0.1:9999", AllowLoopbackHttp = true, StateDirectory = path, EnrollmentToken = "bootstrap" };
    static LoginCredentials Credentials() => new("test-user", ".", "SYNTHETIC-PRIVATE-ONLY");

    [Fact] public async Task SignedLoginCommandClaimsSecretOnceAndVerifiesAfterNewBoot()
    {
        using var temp = new TempDirectory(); var environment = new FakeLoginEnvironment { Desktop = true };
        using var central = new TestCentral { Command = Command(true), Login = Credentials() }; using var client = new HttpClient(central); using var store = new StateStore(temp.Path);
        var system = new ForceRecordingReboot();
        await using (var runtime = new RobotRuntime(Config(temp.Path), store, new ReadOnlyFakeTools(), system, client, autoLogin: new WindowsAutoLoginSystem(temp.Path, environment))) await runtime.Once(CancellationToken.None);
        Assert.Equal(1, system.Submissions); Assert.Equal(1, central.LoginClaims); Assert.True(environment.Secret);
        Assert.Equal("SUBMITTED", Assert.Single(store.Operations()).Status);
        Assert.DoesNotContain(Credentials().Password, JsonSerializer.Serialize(store.Operations(), Wire.Json));
        var after = new NewBootReboot(new("after", DateTimeOffset.UtcNow.AddSeconds(1), 2, true, "mock new boot"));
        await using (var runtime = new RobotRuntime(Config(temp.Path), store, new ReadOnlyFakeTools(), after, client, autoLogin: new WindowsAutoLoginSystem(temp.Path, environment))) await runtime.Once(CancellationToken.None);
        var op = Assert.Single(store.Operations()); Assert.Equal("VERIFIED", op.Status); Assert.True(op.DesktopVerified); Assert.Equal("CLEARED", op.LoginCleanup);
        Assert.False(environment.Secret); Assert.Equal(1, central.LoginClaims);
        Assert.Contains(central.Events, e => e.GetProperty("type").GetString() == "reboot_state" && e.GetProperty("data").GetProperty("desktop_verified").GetBoolean());
        Assert.DoesNotContain(Credentials().Password, JsonSerializer.Serialize(central.Events));
    }

    [Fact] public async Task RejectedRebootImmediatelyCleansAndDoesNotReplayLogin()
    {
        using var temp = new TempDirectory(); var environment = new FakeLoginEnvironment();
        using var central = new TestCentral { Command = Command(), Login = Credentials() }; using var client = new HttpClient(central); using var store = new StateStore(temp.Path);
        for (int i = 0; i < 2; i++)
        {
            await using var runtime = new RobotRuntime(Config(temp.Path), store, new ReadOnlyFakeTools(), new RejectedReboot(), client, autoLogin: new WindowsAutoLoginSystem(temp.Path, environment));
            await runtime.Once(CancellationToken.None);
        }
        var op = Assert.Single(store.Operations()); Assert.Equal("FAILED", op.Status); Assert.Equal("CLEARED", op.LoginCleanup);
        Assert.False(environment.Secret); Assert.Equal(1, central.LoginClaims); Assert.Equal(1, environment.Validations);
    }

    [Fact] public async Task PolicyBlockedBeforeSecretClaimAndBeforeReboot()
    {
        using var temp = new TempDirectory(); var environment = new FakeLoginEnvironment { Block = "LOGIN_POLICY_BLOCKED" };
        using var central = new TestCentral { Command = Command(), Login = Credentials() }; using var client = new HttpClient(central); using var store = new StateStore(temp.Path);
        var system = new RecordingReboot(true);
        await using var runtime = new RobotRuntime(Config(temp.Path), store, new ReadOnlyFakeTools(), system, client, autoLogin: new WindowsAutoLoginSystem(temp.Path, environment));
        await runtime.Once(CancellationToken.None);
        Assert.Equal("FAILED", Assert.Single(store.Operations()).Status); Assert.Equal(0, central.LoginClaims); Assert.Equal(0, system.Submissions); Assert.Equal(0, environment.Writes);
    }

    sealed class NewBootReboot(BootEvidence boot) : IRebootSystem
    {
        public BootEvidence Boot => boot;
        public RebootCapability Probe() => new(true, true, "mock");
        public void Submit(string reason, bool forceAppsClosed = false) => throw new InvalidOperationException("No reboot replay permitted");
    }
}
