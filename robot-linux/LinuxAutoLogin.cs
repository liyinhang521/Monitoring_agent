namespace ManagedRobot;
public sealed class LinuxAutoLoginSystem : IAutoLoginSystem
{
    public AutoLoginCapability Probe() => new(false, "Linux 后台机器人支持系统重启；Windows 的仅一次自动登录不适用于此设备。");
    public void Configure(RebootCommand command, BootEvidence boot, LoginCredentials credentials, DateTimeOffset now) => throw new PolicyException("Linux automatic desktop login is unsupported");
    public LoginRecovery Abort(string operationId) => new(operationId, "FAILED", "NOT_CONFIGURED", Error: "Linux desktop login unsupported");
    public List<LoginRecovery> Recover(BootEvidence boot, DateTimeOffset now) => [];
    public void Acknowledge(string operationId) { }
}
