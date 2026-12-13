using System.Text;
using ManagedRobot;
using Xunit;

namespace Robot.Tests;

public class AutoLoginTests
{
    readonly DateTimeOffset now = DateTimeOffset.UtcNow;
    RebootCommand Command() => new() { OperationId = "synthetic-login", AutoLoginOnce = true, ExpiresAt = now.AddMinutes(1) };
    BootEvidence Before() => new("before", now.AddHours(-1), 1, true, "mock");
    BootEvidence After() => new("after", now.AddSeconds(1), 2, true, "mock");
    static LoginCredentials Credentials() => new("test-user", ".", "SYNTHETIC-PRIVATE-ONLY");

    [Fact] public void OneLoginUsesProtectedJournalAndRestoresAfterVerifiedDesktop()
    {
        using var temp = new TempDirectory(); var env = new FakeLoginEnvironment { Desktop = true };
        var login = new WindowsAutoLoginSystem(temp.Path, env);
        login.Configure(Command(), Before(), Credentials(), now);
        Assert.Equal("1", env.Values["AutoLogonCount"]);
        Assert.Equal("1", env.Values["AutoAdminLogon"]);
        Assert.True(env.Secret);
        Assert.DoesNotContain("SYNTHETIC-PRIVATE-ONLY", Encoding.UTF8.GetString(File.ReadAllBytes(Path.Combine(temp.Path, "autologin.bin"))));
        var recovered = new WindowsAutoLoginSystem(temp.Path, env);
        var result = Assert.Single(recovered.Recover(After(), now.AddSeconds(2)));
        Assert.Equal("VERIFIED", result.Status); Assert.True(result.DesktopVerified);
        Assert.Equal("CLEARED", result.Cleanup); Assert.False(env.Secret);
        Assert.Equal("0", env.Values["AutoAdminLogon"]); Assert.False(env.Values.ContainsKey("AutoLogonCount"));
        recovered.Acknowledge(result.OperationId);
        Assert.Empty(recovered.Recover(After(), now.AddMinutes(1)));
    }

    [Theory] [InlineData("POLICY_BLOCKED")] [InlineData("EXISTING_CONFIGURATION")]
    public void PolicyOrExistingLoginPreventsAnyConfiguration(string reason)
    {
        using var temp = new TempDirectory(); var env = new FakeLoginEnvironment { Block = reason };
        var login = new WindowsAutoLoginSystem(temp.Path, env);
        Assert.Throws<PolicyException>(() => login.Configure(Command(), Before(), Credentials(), now));
        Assert.Equal(0, env.Writes); Assert.False(env.Secret);
        Assert.False(File.Exists(Path.Combine(temp.Path, "autologin.bin")));
    }

    [Fact] public void InvalidCredentialsDoNotWriteLoginSettings()
    {
        using var temp = new TempDirectory(); var env = new FakeLoginEnvironment { InvalidCredentials = true };
        Assert.Throws<PolicyException>(() => new WindowsAutoLoginSystem(temp.Path, env).Configure(Command(), Before(), Credentials(), now));
        Assert.Equal(0, env.Writes); Assert.False(env.Secret);
    }

    [Fact] public void SameBootServiceRestartCleansWithoutRebootOrLoginReplay()
    {
        using var temp = new TempDirectory(); var env = new FakeLoginEnvironment();
        new WindowsAutoLoginSystem(temp.Path, env).Configure(Command(), Before(), Credentials(), now);
        var result = Assert.Single(new WindowsAutoLoginSystem(temp.Path, env).Recover(Before(), now.AddSeconds(1)));
        Assert.Equal("FAILED", result.Status); Assert.Equal("CLEARED", result.Cleanup); Assert.False(env.Secret);
        Assert.Equal(1, env.Validations);
    }

    [Fact] public void NewBootNeedsDesktopAndTimeoutCleansCredentials()
    {
        using var temp = new TempDirectory(); var env = new FakeLoginEnvironment();
        new WindowsAutoLoginSystem(temp.Path, env).Configure(Command(), Before(), Credentials(), now);
        var recovered = new WindowsAutoLoginSystem(temp.Path, env);
        Assert.Equal("VERIFYING_LOGIN", Assert.Single(recovered.Recover(After(), now.AddSeconds(2))).Status);
        var result = Assert.Single(recovered.Recover(After(), now.AddMinutes(6)));
        Assert.Equal("FAILED", result.Status); Assert.Equal("CLEARED", result.Cleanup); Assert.False(env.Secret);
    }

    [Fact] public void PartialConfigurationFailureCompensatesAndRestoresOldValues()
    {
        using var temp = new TempDirectory(); var env = new FakeLoginEnvironment { FailEnable = true };
        var login = new WindowsAutoLoginSystem(temp.Path, env);
        Assert.Throws<PolicyException>(() => login.Configure(Command(), Before(), Credentials(), now));
        var result = login.Abort(Command().OperationId);
        Assert.Equal("CLEARED", result.Cleanup); Assert.False(env.Secret); Assert.Equal("0", env.Values["AutoAdminLogon"]);
    }

    [Fact] public void CleanupFailureIsReportedAndRetriedUntilCleared()
    {
        using var temp = new TempDirectory(); var env = new FakeLoginEnvironment { FailClear = true, Desktop = true };
        new WindowsAutoLoginSystem(temp.Path, env).Configure(Command(), Before(), Credentials(), now);
        var recovered = new WindowsAutoLoginSystem(temp.Path, env);
        var first = Assert.Single(recovered.Recover(After(), now.AddSeconds(2)));
        Assert.Equal("FAILED", first.Status); Assert.Equal("FAILED", first.Cleanup);
        env.FailClear = false;
        Assert.Equal("CLEARED", Assert.Single(recovered.Recover(After(), now.AddSeconds(3))).Cleanup);
    }
}

public sealed class FakeLoginEnvironment : IAutoLoginEnvironment
{
    public Dictionary<string, string?> Values { get; } = new() { ["AutoAdminLogon"] = "0" };
    public bool Secret { get; set; }
    public bool Desktop { get; set; }
    public string? Block { get; set; }
    public bool InvalidCredentials { get; set; }
    public bool FailEnable { get; set; }
    public bool FailClear { get; set; }
    public int Writes { get; private set; }
    public int Validations { get; private set; }
    public string? PolicyReason() => Block;
    public Dictionary<string, string?> ReadValues() => new(Values);
    public void SetValue(string name, string? value) { if (FailEnable && name == "AutoAdminLogon" && value == "1") throw new IOException(); Writes++; if (value is null) Values.Remove(name); else Values[name] = value; }
    public LoginAccount Validate(LoginCredentials credentials) { Validations++; if (InvalidCredentials) throw new PolicyException("LOGIN_INVALID"); return new(credentials.Username, "FIXTURE-PC", "S-1-5-21-TEST"); }
    public void StorePassword(string password) { Secret = true; }
    public void ClearPassword() { if (FailClear) throw new IOException(); Secret = false; }
    public bool DesktopReady(string sid) => Desktop;
}
