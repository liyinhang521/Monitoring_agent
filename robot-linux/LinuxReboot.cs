using System.Globalization;
namespace ManagedRobot;
public sealed class LinuxRebootSystem : IRebootSystem
{
    public BootEvidence Boot { get; } = ReadBootEvidence();
    public static BootEvidence ParseBootEvidence(string bootId, string stat)
    {
        var row = stat.Split('\n').FirstOrDefault(line => line.StartsWith("btime ", StringComparison.Ordinal));
        if (!Guid.TryParse(bootId.Trim(), out var id) || row is null || !long.TryParse(row[6..].Trim(), NumberStyles.None, CultureInfo.InvariantCulture, out var seconds) || seconds <= 0) throw new PolicyException("Invalid Linux boot evidence");
        return new(id.ToString(), DateTimeOffset.FromUnixTimeSeconds(seconds), null, true, "linux-kernel-boot-id+btime");
    }
    static BootEvidence ReadBootEvidence() {
        try { return ParseBootEvidence(File.ReadAllText("/proc/sys/kernel/random/boot_id"), File.ReadAllText("/proc/stat")); }
        catch { return new("unverified", null, null, false, "linux-boot-evidence-unavailable"); }
    }
    public RebootCapability Probe() {
        bool ready = OperatingSystem.IsLinux() && LinuxNative.GetEffectiveUserId() == 0 && Directory.Exists("/run/systemd/system") && File.Exists("/usr/bin/systemctl") && Boot.Verified;
        // User sessions and inhibitors must be handled through explicit central confirmation.
        return new(ready, false, ready ? "需要中台确认强制关闭应用；systemd 重启后检查新内核启动证据" : "Linux root/systemd or verified boot evidence unavailable");
    }
    public static string[] RebootArguments(bool forceAppsClosed) => forceAppsClosed ? ["--no-ask-password", "--force", "reboot"] : ["--no-ask-password", "reboot"];
    public void Submit(string reason, bool forceAppsClosed = false) {
        var capability = Probe(); if (!capability.PrivilegePresent || !forceAppsClosed && !capability.UnattendedSupported) throw new PolicyException(capability.Reason);
        var result = LinuxProcess.Run("/usr/bin/systemctl", RebootArguments(forceAppsClosed), "/", 15, CancellationToken.None).GetAwaiter().GetResult();
        if (result.ExitCode != 0) throw new PolicyException("systemd reboot rejected: " + result.Stderr);
    }
}
