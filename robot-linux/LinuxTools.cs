using System.Diagnostics;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;
namespace ManagedRobot;
public sealed class LinuxTools(string bootId) : IManagedTools
{
    readonly SemaphoreSlim sampleGate = new(1, 1);
    public static (ulong Total, ulong Idle) ParseCpuCounters(string stat)
    {
        var line = stat.Split('\n').FirstOrDefault(l => l.StartsWith("cpu ", StringComparison.Ordinal)) ?? throw new PolicyException("Linux aggregate CPU counters unavailable");
        var fields = line.Split((char[]?)null, StringSplitOptions.RemoveEmptyEntries).Skip(1).Take(8).Select(ulong.Parse).ToArray();
        if (fields.Length < 4) throw new PolicyException("Invalid /proc/stat CPU counters");
        ulong total = 0; checked { foreach (var value in fields) total += value; }
        return (total, fields[3] + (fields.Length > 4 ? fields[4] : 0));
    }
    public static double CpuPercent((ulong Total, ulong Idle) before, (ulong Total, ulong Idle) after)
    {
        if (after.Total <= before.Total || after.Idle < before.Idle || after.Idle - before.Idle > after.Total - before.Total) throw new PolicyException("Invalid CPU counter delta");
        return 100.0 * (1 - (double)(after.Idle - before.Idle) / (after.Total - before.Total));
    }
    public async Task<CpuSample> SampleCpu(double windowSeconds, CancellationToken token)
    {
        if (windowSeconds is < .1 or > 30) throw new PolicyException("CPU window outside .1 to 30 seconds");
        await sampleGate.WaitAsync(token);
        try { var before = ParseCpuCounters(await File.ReadAllTextAsync("/proc/stat", token)); var started = Stopwatch.GetTimestamp(); await Task.Delay(TimeSpan.FromSeconds(windowSeconds), token); var after = ParseCpuCounters(await File.ReadAllTextAsync("/proc/stat", token)); return new(CpuPercent(before, after), "%", DateTimeOffset.UtcNow, Stopwatch.GetElapsedTime(started).TotalSeconds, bootId); }
        finally { sampleGate.Release(); }
    }
    public static string ServiceName(string name)
    {
        if (!Regex.IsMatch(name, @"\A[A-Za-z0-9_][A-Za-z0-9_.@:\-]{0,254}\z")) throw new PolicyException("Invalid systemd service unit name");
        return name.EndsWith(".service", StringComparison.Ordinal) ? name : name + ".service";
    }
    static async Task<LinuxProcessResult> Systemctl(IEnumerable<string> arguments, CancellationToken token) => await LinuxProcess.Run("/usr/bin/systemctl", arguments, "/", 30, token);
    public string ServiceStatus(string serviceName)
    {
        var result = Systemctl(["--no-ask-password", "show", "--property=ActiveState", "--value", "--", ServiceName(serviceName)], CancellationToken.None).GetAwaiter().GetResult();
        if (result.ExitCode != 0) throw new PolicyException("systemd service query failed: " + result.Stderr);
        return Status(result.Stdout.Trim());
    }
    static string Status(string value) => value switch { "active" => "Running", "inactive" => "Stopped", "failed" => "Failed", "activating" => "StartPending", "deactivating" => "StopPending", _ => value };
    public async Task<ToolResult> Execute(Assignment a, ToolStep step, CancellationToken token)
    {
        Authorization.Validate(a, new() { Script = new(1, [step]) }); token.ThrowIfCancellationRequested(); var p = step.Parameters; object data;
        switch (step.Tool) {
            case "cpu.sample": data = await SampleCpu(Authorization.Integer(p, "window_seconds", 1, 1, 30), token); break;
            case "process.list": {
                var entries = new List<object>(); var name = Authorization.OptionalString(p, "name", 512); int limit = Authorization.Integer(p, "limit", 100, 1, 500);
                foreach (var process in Process.GetProcesses().OrderBy(p => p.Id)) using (process) { token.ThrowIfCancellationRequested(); if (entries.Count >= limit) continue; try { if (name is null || process.ProcessName.Equals(name, StringComparison.Ordinal)) entries.Add(new { pid = process.Id, name = process.ProcessName, working_set_bytes = process.WorkingSet64 }); } catch (Exception ex) when (ex is System.ComponentModel.Win32Exception or InvalidOperationException) { } }
                data = new { processes = entries, collected_at = DateTimeOffset.UtcNow }; break;
            }
            case "service.status": {
                if (p.TryGetProperty("service_name", out var name)) data = new { service_name = name.GetString(), status = ServiceStatus(name.GetString()!), collected_at = DateTimeOffset.UtcNow };
                else { var result = await Systemctl(["--no-ask-password", "list-units", "--type=service", "--all", "--no-legend", "--no-pager", "--plain"], token); if (result.ExitCode != 0) throw new PolicyException("systemd listing failed"); var services = result.Stdout.Split('\n', StringSplitOptions.RemoveEmptyEntries).Select(row => row.Split((char[]?)null, StringSplitOptions.RemoveEmptyEntries)).Where(f => f.Length >= 4).Take(500).Select(f => new { service_name = f[0], status = Status(f[2]), sub_status = f[3] }).ToArray(); data = new { services, output_truncated = result.OutputTruncated, collected_at = DateTimeOffset.UtcNow }; }
                break;
            }
            case "service.control": {
                var name = ServiceName(Authorization.RequiredString(p, "service_name", 256)); var action = Authorization.RequiredString(p, "action", 20);
                var result = await Systemctl(["--no-ask-password", action, "--", name], token);
                if (result.ExitCode != 0) throw new PolicyException("systemd service operation failed: " + result.Stderr);
                data = new { service_name = name, action, status = ServiceStatus(name), collected_at = DateTimeOffset.UtcNow }; break;
            }
            case "command.run": {
                var directory = PathPolicy.Resolve(Authorization.RequiredString(p, "working_directory", 512), a.AllowedPaths, true);
                using var handle = LinuxNative.OpenDirectory(directory); LinuxNative.Verify(handle, directory, a.AllowedPaths);
                var result = await LinuxProcess.Run("/bin/bash", ["--noprofile", "--norc", "-c", Authorization.RequiredString(p, "script", 32768)], LinuxNative.DescriptorPath(handle), Authorization.Integer(p, "timeout_seconds", 30, 1, 45), token);
                data = new { exit_code = result.ExitCode, stdout = result.Stdout, stderr = result.Stderr, output_truncated = result.OutputTruncated, collected_at = DateTimeOffset.UtcNow }; break;
            }
            case "file.inventory": {
                var path = PathPolicy.Resolve(Authorization.RequiredString(p, "path", 512), a.AllowedPaths, true); using var h = LinuxNative.OpenDirectory(path); LinuxNative.Verify(h, path, a.AllowedPaths);
                int max = Authorization.Integer(p, "limit", 100, 1, 500), skipped = 0; var entries = new List<object>(); var filter = Authorization.OptionalString(p, "filter", 512) ?? "*";
                foreach (var entry in Directory.EnumerateFileSystemEntries(LinuxNative.DescriptorPath(h), filter)) { token.ThrowIfCancellationRequested(); if (entries.Count >= max) break; if ((File.GetAttributes(entry) & FileAttributes.ReparsePoint) != 0) { skipped++; continue; } bool dir = Directory.Exists(entry); var actual = Path.Combine(path, Path.GetFileName(entry)); using var child = LinuxNative.Open(actual, directory: dir); LinuxNative.Verify(child, actual, a.AllowedPaths); entries.Add(new { path = actual, directory = dir, size_bytes = dir ? (long?)null : new FileInfo(LinuxNative.DescriptorPath(child)).Length, modified_at = File.GetLastWriteTimeUtc(LinuxNative.DescriptorPath(child)) }); }
                data = new { path, entries, limit_reached = entries.Count >= max, skipped_reparse_points = skipped, collected_at = DateTimeOffset.UtcNow }; break;
            }
            case "file.read": case "log.tail": case "file.write": data = await FileTool(a, step, token); break;
            case "computer.reboot": throw new PolicyException("Reboot requires independent signed device command");
            default: throw new PolicyException("Unknown managed Linux tool");
        }
        return new(step.Tool, Wire.Element(data));
    }
    static async Task<object> FileTool(Assignment a, ToolStep step, CancellationToken token)
    {
        var p = step.Parameters; bool write = step.Tool == "file.write"; var path = PathPolicy.Resolve(Authorization.RequiredString(p, "path", 512), a.AllowedPaths, allowNewFile: write);
        var expected = write ? Authorization.RequiredString(p, "expected_sha256", 64) : "";
        using var handle = LinuxNative.Open(path, write: write, createNew: write && expected == "new"); LinuxNative.Verify(handle, path, a.AllowedPaths);
        using var stream = new FileStream(handle, write ? FileAccess.ReadWrite : FileAccess.Read);
        if (write) {
            LinuxNative.Lock(handle); if (stream.Length > 65536) throw new PolicyException("Existing file exceeds modification limit");
            if (expected != "new" && !Convert.ToHexString(SHA256.HashData(stream)).Equals(expected, StringComparison.OrdinalIgnoreCase)) throw new PolicyException("File changed since read; read again");
            var bytes = new UTF8Encoding(false, true).GetBytes(p.GetProperty("content").GetString()!); token.ThrowIfCancellationRequested(); stream.Position = 0; stream.Write(bytes); stream.SetLength(bytes.Length); stream.Flush(true);
            return new { path, bytes = bytes.Length, sha256 = Convert.ToHexString(SHA256.HashData(bytes)).ToLowerInvariant(), summary = "File saved", collected_at = DateTimeOffset.UtcNow };
        }
        int max = Authorization.Integer(p, "max_bytes", 65536, 1, 65536); long offset = step.Tool == "log.tail" ? Math.Max(0, stream.Length - max) : 0;
        if (step.Tool == "file.read" && stream.Length > max) throw new PolicyException("File exceeds text read limit");
        stream.Position = offset; var buffer = new byte[(int)Math.Min(max, stream.Length)]; int read = 0, count;
        while (read < buffer.Length && (count = await stream.ReadAsync(buffer.AsMemory(read), token)) > 0) read += count;
        var text = (step.Tool == "file.read" ? new UTF8Encoding(false, true) : Encoding.UTF8).GetString(buffer, 0, read);
        if (step.Tool == "file.read") return new { path, content = text.TrimStart('\uFEFF'), sha256 = Convert.ToHexString(SHA256.HashData(buffer.AsSpan(0, read))).ToLowerInvariant(), bytes = read, collected_at = DateTimeOffset.UtcNow };
        if (offset > 0) { int newline = text.IndexOf('\n'); text = newline >= 0 ? text[(newline + 1)..] : ""; }
        return new { path, lines = text.Replace("\r\n", "\n").TrimEnd('\n').Split('\n').TakeLast(Authorization.Integer(p, "lines", 100, 1, 500)).ToArray(), bytes_read = read, truncated = offset > 0, collected_at = DateTimeOffset.UtcNow };
    }
}
