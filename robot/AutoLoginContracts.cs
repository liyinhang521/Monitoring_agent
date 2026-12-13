namespace ManagedRobot;
public sealed record LoginCredentials(string Username, string Domain, string Password)
{
    public override string ToString() => "LoginCredentials [protected]";
}
public sealed record LoginAccount(string Username, string Domain, string Sid);
public sealed record AutoLoginCapability(bool Supported, string? Reason);
public sealed record LoginRecovery(string OperationId, string Status, string Cleanup, bool DesktopVerified = false, string? NewBootId = null, string? Error = null);
public interface IAutoLoginSystem
{
    AutoLoginCapability Probe();
    void Configure(RebootCommand command, BootEvidence boot, LoginCredentials credentials, DateTimeOffset now);
    LoginRecovery Abort(string operationId);
    List<LoginRecovery> Recover(BootEvidence boot, DateTimeOffset now);
    void Acknowledge(string operationId);
}
