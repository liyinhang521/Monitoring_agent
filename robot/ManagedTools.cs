using System.ComponentModel;
using System.Diagnostics;
using System.Diagnostics.Eventing.Reader;
using System.Runtime.InteropServices;
using System.ServiceProcess;
using System.Text;
using System.Xml.Linq;
using Microsoft.Win32.SafeHandles;
namespace ManagedRobot;
public sealed class WindowsTools(string bootId) : IManagedTools
{
    readonly SemaphoreSlim sampleGate = new(1, 1);
    readonly Dictionary<double, CpuSample> cache = [];
    public async Task<CpuSample> SampleCpu(double windowSeconds, CancellationToken cancellationToken)
    {
        if (windowSeconds is < .1 or > 30) throw new PolicyException("CPU sample window outside .1 to 30 seconds");
        await sampleGate.WaitAsync(cancellationToken);
        try
        {
            if (cache.TryGetValue(windowSeconds, out var sample) && DateTimeOffset.UtcNow - sample.CollectedAt < TimeSpan.FromMilliseconds(300)) return sample;
            if (!Native.GetSystemTimes(out var idle1, out var kernel1, out var user1)) throw new Win32Exception(Marshal.GetLastWin32Error());
            long started = Stopwatch.GetTimestamp(); await Task.Delay(TimeSpan.FromSeconds(windowSeconds), cancellationToken);
            if (!Native.GetSystemTimes(out var idle2, out var kernel2, out var user2)) throw new Win32Exception(Marshal.GetLastWin32Error());
            ulong total = kernel2.Value - kernel1.Value + user2.Value - user1.Value, idle = idle2.Value - idle1.Value;
            if (total == 0 || idle > total) throw new PolicyException("Invalid CPU counters; sample rejected");
            sample = new(100.0 * (total - idle) / total, "%", DateTimeOffset.UtcNow, Stopwatch.GetElapsedTime(started).TotalSeconds, bootId);
            cache[windowSeconds] = sample; return sample;
        }
        finally { sampleGate.Release(); }
    }
    public async Task<ToolResult> Execute(Assignment a, ToolStep step, CancellationToken cancellationToken)
    {
        Authorization.Validate(a, new() { Script = new(1, [step]) }); cancellationToken.ThrowIfCancellationRequested();
        object data;
        switch (step.Tool)
        {
            case "cpu.sample": data = await SampleCpu(Authorization.Integer(step.Parameters, "window_seconds", 1, 1, 30), cancellationToken); break;
            case "process.list":
                int limit = Authorization.Integer(step.Parameters, "limit", 100, 1, 500);
                var nameFilter = Authorization.OptionalString(step.Parameters, "name", 512);
                var processes = new List<object>();
                foreach (var process in Process.GetProcesses().OrderBy(p => p.Id))
                {
                    using (process)
                    {
                        cancellationToken.ThrowIfCancellationRequested();
                        if (processes.Count >= limit) continue;
                        try { if (nameFilter is null || process.ProcessName.Equals(nameFilter, StringComparison.OrdinalIgnoreCase)) processes.Add(new { pid = process.Id, name = process.ProcessName, working_set_bytes = process.WorkingSet64, session_id = process.SessionId }); }
                        catch (Exception ex) when (ex is Win32Exception or InvalidOperationException) { processes.Add(new { pid = process.Id, error = "process unavailable" }); }
                    }
                }
                data = new { processes, collected_at = DateTimeOffset.UtcNow }; break;
            case "service.status":
                if (step.Parameters.TryGetProperty("service_name", out var serviceName)) { var name = serviceName.GetString()!; data = new { service_name = name, status = ServiceStatus(name), collected_at = DateTimeOffset.UtcNow }; }
                else
                {
                    var services = new List<object>();
                    foreach (var service in ServiceController.GetServices().OrderBy(s => s.ServiceName))
                        using (service) { cancellationToken.ThrowIfCancellationRequested(); if (services.Count >= 500) continue; try { services.Add(new { service_name = service.ServiceName, status = service.Status.ToString() }); } catch (InvalidOperationException) { services.Add(new { service_name = service.ServiceName, status = "unavailable" }); } }
                    data = new { services, collected_at = DateTimeOffset.UtcNow };
                }
                break;
            case "file.inventory":
                var root = PathPolicy.Resolve(Authorization.RequiredString(step.Parameters, "path", 32767), a.AllowedPaths, true);
                int max = Authorization.Integer(step.Parameters, "limit", 100, 1, 500);
                var filter = step.Parameters.TryGetProperty("filter", out var filterValue) ? filterValue.GetString()! : "*";
                var entries = new List<object>(); var queue = new Queue<string>(); queue.Enqueue(root); int skipped = 0;
                while (queue.Count > 0 && entries.Count < max)
                {
                    var directory = PathPolicy.Resolve(queue.Dequeue(), a.AllowedPaths, true);
                    foreach (var path in Directory.EnumerateFileSystemEntries(directory, filter))
                    {
                        cancellationToken.ThrowIfCancellationRequested(); if (entries.Count >= max) break;
                        if ((File.GetAttributes(path) & FileAttributes.ReparsePoint) != 0) { skipped++; continue; }
                        bool isDirectory = Directory.Exists(path); var resolved = PathPolicy.Resolve(path, a.AllowedPaths, isDirectory);
                        entries.Add(new { path = resolved, directory = isDirectory, size_bytes = isDirectory ? (long?)null : new FileInfo(resolved).Length, modified_at = File.GetLastWriteTimeUtc(resolved) });
                    }
                }
                data = new { path = root, entries, limit_reached = entries.Count >= max, skipped_reparse_points = skipped, collected_at = DateTimeOffset.UtcNow }; break;
            case "log.tail":
                var log = PathPolicy.Resolve(Authorization.RequiredString(step.Parameters, "path", 32767), a.AllowedPaths);
                int bytes = Authorization.Integer(step.Parameters, "max_bytes", 65536, 1, 65536), lines = Authorization.Integer(step.Parameters, "lines", 100, 1, 500);
                using (var handle = Native.OpenReadWithoutReparse(log))
                using (var stream = new FileStream(handle, FileAccess.Read, 4096, false))
                {
                    string actual = Native.FinalPath(handle);
                    if (!PathPolicy.Resolve(actual, a.AllowedPaths).Equals(log, StringComparison.OrdinalIgnoreCase)) throw new PolicyException("Log handle escaped authorized path");
                    long length = stream.Length, offset = Math.Max(0, length - bytes); stream.Position = offset;
                    var buffer = new byte[Math.Min(length, bytes)]; int read = await stream.ReadAsync(buffer, cancellationToken);
                    var text = Encoding.UTF8.GetString(buffer.AsSpan(0, read));
                    if (offset > 0) { int firstLine = text.IndexOf('\n'); text = firstLine >= 0 ? text[(firstLine + 1)..] : ""; }
                    var lastLines = text.Replace("\r\n", "\n").TrimEnd('\n').Split('\n').TakeLast(lines).ToArray();
                    data = new { path = log, lines = lastLines, bytes_read = read, truncated = offset > 0, collected_at = DateTimeOffset.UtcNow };
                }
                break;
            case "desktop.launch":
                data = DesktopLauncher.Launch(Authorization.RequiredString(step.Parameters, "executable", 512),
                    Authorization.OptionalString(step.Parameters, "arguments", 1024), Authorization.OptionalString(step.Parameters, "working_directory", 512)); break;
            case "computer.reboot": throw new PolicyException("Reboot requires independent signed device command");
            case "file.read": case "file.write": case "command.run": case "service.control":
                data = await ExecutionTools.Execute(a, step, cancellationToken); break;
            default: throw new PolicyException("Unknown managed tool");
        }
        return new(step.Tool, Wire.Element(data));
    }
    public string ServiceStatus(string serviceName) { using var service = new ServiceController(serviceName); return service.Status.ToString(); }
}
public sealed class WindowsRebootSystem : IRebootSystem
{
    public BootEvidence Boot { get; } = ReadBootEvidence();
    public RebootCapability Probe()
    {
        try
        {
            bool privilege = Native.ShutdownPrivilegePresent(); bool noInteractive = Native.NoUserSessions();
            return new(privilege, privilege && noInteractive, !privilege ? "SeShutdownPrivilege unavailable" : !noInteractive ? "UNATTENDED_UNSUPPORTED: user sessions may prompt during nonforce shutdown" : "Nonforce system API available; actual boot remains subject to system policy");
        }
        catch (Exception ex) when (ex is Win32Exception or InvalidOperationException) { return new(false, false, "Capability probe unavailable"); }
    }
    public void Submit(string reason, bool forceAppsClosed = false)
    {
        var capability = Probe(); if (!capability.PrivilegePresent || !forceAppsClosed && !capability.UnattendedSupported) throw new PolicyException(capability.Reason);
        using var token = Native.EnableShutdownPrivilege();
        // The force flag comes only from the signed central authorization.
        // This system API supports service callers and reboots the whole computer.
        if (!Native.InitiateSystemShutdownEx(null, reason, 0, forceAppsClosed, true, 0x80040000)) throw new Win32Exception(Marshal.GetLastWin32Error());
    }
    static BootEvidence ReadBootEvidence()
    {
        try
        {
            var query = new EventLogQuery("System", PathType.LogName, "*[System[Provider[@Name='Microsoft-Windows-Kernel-General'] and EventID=12]]") { ReverseDirection = true };
            using var reader = new EventLogReader(query); using var record = reader.ReadEvent();
            if (record is not null && record.TimeCreated.HasValue && record.RecordId.HasValue)
            {
                var xml = XDocument.Parse(record.ToXml()); XNamespace ns = "http://schemas.microsoft.com/win/2004/08/events/event";
                var start = xml.Descendants(ns + "Data").FirstOrDefault(e => e.Attribute("Name")?.Value == "StartTime")?.Value;
                var started = start is not null ? DateTimeOffset.Parse(start) : new DateTimeOffset(record.TimeCreated.Value.ToUniversalTime());
                return new(StateStore.StableId(Environment.MachineName + ":" + record.RecordId + ":" + started.ToString("O")), started, record.RecordId, true, "Windows System Microsoft-Windows-Kernel-General Event 12");
            }
        }
        catch (Exception ex) when (ex is EventLogException or UnauthorizedAccessException or FormatException) { }
        return new("unverified", null, null, false, "Windows boot evidence unavailable; service instance is separate");
    }
}
internal static class Native
{
    [DllImport("advapi32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    internal static extern bool InitiateSystemShutdownEx(string? machineName, string message, uint timeout, bool forceAppsClosed, bool rebootAfterShutdown, uint reason);
    [StructLayout(LayoutKind.Sequential)] internal struct FileTime { public uint Low; public uint High; public ulong Value => ((ulong)High << 32) | Low; }
    [DllImport("kernel32.dll", SetLastError = true)] internal static extern bool GetSystemTimes(out FileTime idle, out FileTime kernel, out FileTime user);
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)] static extern SafeFileHandle CreateFile(string name, uint access, uint sharing, IntPtr security, uint creation, uint attributes, IntPtr template);
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)] static extern uint GetFinalPathNameByHandle(SafeFileHandle handle, StringBuilder path, uint capacity, uint flags);
    internal static SafeFileHandle OpenReadWithoutReparse(string path)
    {
        var handle = CreateFile(path, 0x80000000, 1 | 2 | 4, IntPtr.Zero, 3, 0x00200000, IntPtr.Zero);
        if (handle.IsInvalid) { handle.Dispose(); throw new Win32Exception(Marshal.GetLastWin32Error()); } return handle;
    }
    internal static SafeFileHandle OpenWriteWithoutReparse(string path, bool create)
    {
        var handle = CreateFile(path, 0x80000000 | 0x40000000, 0, IntPtr.Zero, create ? 1u : 3u, 0x00200000, IntPtr.Zero);
        if (handle.IsInvalid) { handle.Dispose(); throw new Win32Exception(Marshal.GetLastWin32Error()); } return handle;
    }
    internal static string FinalPath(SafeFileHandle handle)
    {
        var buffer = new StringBuilder(32768); uint size = GetFinalPathNameByHandle(handle, buffer, (uint)buffer.Capacity, 0);
        if (size == 0 || size >= buffer.Capacity) throw new Win32Exception(Marshal.GetLastWin32Error());
        string path = buffer.ToString(); return path.StartsWith("\\\\?\\") ? path[4..] : path;
    }
    [StructLayout(LayoutKind.Sequential)] struct Luid { public uint Low; public int High; }
    [StructLayout(LayoutKind.Sequential)] struct TokenPrivileges { public uint Count; public Luid Luid; public uint Attributes; }
    [DllImport("kernel32.dll")] static extern IntPtr GetCurrentProcess();
    [DllImport("advapi32.dll", SetLastError = true)] static extern bool OpenProcessToken(IntPtr process, uint access, out SafeAccessTokenHandle token);
    [DllImport("advapi32.dll", CharSet = CharSet.Unicode, SetLastError = true)] static extern bool LookupPrivilegeValue(string? system, string name, out Luid luid);
    [DllImport("advapi32.dll", SetLastError = true)] static extern bool GetTokenInformation(SafeAccessTokenHandle token, int informationClass, IntPtr buffer, uint length, out uint required);
    [DllImport("advapi32.dll", SetLastError = true)] static extern bool AdjustTokenPrivileges(SafeAccessTokenHandle token, bool disableAll, ref TokenPrivileges newState, uint length, IntPtr previous, IntPtr returnLength);
    [DllImport("user32.dll", SetLastError = true)] internal static extern bool ExitWindowsEx(uint flags, uint reason);
    internal static bool ShutdownPrivilegePresent()
    {
        if (!OpenProcessToken(GetCurrentProcess(), 8, out var token)) throw new Win32Exception(Marshal.GetLastWin32Error());
        using (token)
        {
            if (!LookupPrivilegeValue(null, "SeShutdownPrivilege", out var desired)) throw new Win32Exception(Marshal.GetLastWin32Error());
            GetTokenInformation(token, 3, IntPtr.Zero, 0, out var needed); var buffer = Marshal.AllocHGlobal((int)needed);
            try
            {
                if (!GetTokenInformation(token, 3, buffer, needed, out _)) throw new Win32Exception(Marshal.GetLastWin32Error());
                int count = Marshal.ReadInt32(buffer);
                for (int i = 0; i < count; i++) { var value = Marshal.PtrToStructure<TokenPrivileges>(buffer + i * 12); if (value.Luid.Low == desired.Low && value.Luid.High == desired.High) return true; }
                return false;
            }
            finally { Marshal.FreeHGlobal(buffer); }
        }
    }
    internal static SafeAccessTokenHandle EnableShutdownPrivilege()
    {
        if (!OpenProcessToken(GetCurrentProcess(), 8 | 32, out var token) || !LookupPrivilegeValue(null, "SeShutdownPrivilege", out var desired)) throw new Win32Exception(Marshal.GetLastWin32Error());
        var privilege = new TokenPrivileges { Count = 1, Luid = desired, Attributes = 2 };
        if (!AdjustTokenPrivileges(token, false, ref privilege, 0, IntPtr.Zero, IntPtr.Zero) || Marshal.GetLastWin32Error() != 0) { token.Dispose(); throw new Win32Exception(Marshal.GetLastWin32Error()); } return token;
    }
    [StructLayout(LayoutKind.Sequential)] struct WtsSession { public int Id; public IntPtr Name; public int State; }
    [DllImport("wtsapi32.dll", SetLastError = true)] static extern bool WTSEnumerateSessions(IntPtr server, int reserved, int version, out IntPtr sessions, out int count);
    [DllImport("wtsapi32.dll")] static extern void WTSFreeMemory(IntPtr memory);
    internal static bool NoUserSessions()
    {
        if (!WTSEnumerateSessions(IntPtr.Zero, 0, 1, out var sessions, out var count)) throw new Win32Exception(Marshal.GetLastWin32Error());
        try { int size = Marshal.SizeOf<WtsSession>(); for (int i = 0; i < count; i++) { var session = Marshal.PtrToStructure<WtsSession>(sessions + i * size); if (session.Id != 0 && session.State is 0 or 1 or 4) return false; } return true; }
        finally { WTSFreeMemory(sessions); }
    }
}
