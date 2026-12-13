namespace ManagedRobot;
public interface IManagedTools
{
    Task<CpuSample> SampleCpu(double windowSeconds, CancellationToken cancellationToken);
    Task<ToolResult> Execute(Assignment assignment, ToolStep step, CancellationToken cancellationToken);
    string ServiceStatus(string serviceName);
}
public sealed record BootEvidence(string BootId, DateTimeOffset? StartedAt, long? EventRecordId, bool Verified, string Source);
public sealed record RebootCapability(bool PrivilegePresent, bool UnattendedSupported, string Reason);
public interface IRebootSystem
{
    BootEvidence Boot { get; }
    RebootCapability Probe();
    void Submit(string reason, bool forceAppsClosed = false);
}
