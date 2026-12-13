using System.Security.Cryptography;
using System.Text.Json;
namespace ManagedRobot;
public sealed class PolicyException(string message) : Exception(message);
public static class EnvelopeVerifier
{
    public static Snapshot Verify(SignedEnvelope envelope, string publicKey, string robotId, DateTimeOffset now)
    {
        try
        {
            if (envelope.Payload.Length > 4_000_000) throw new PolicyException("Envelope exceeds size limit");
            byte[] payload = Convert.FromBase64String(envelope.Payload), signature = Convert.FromBase64String(envelope.Signature);
            using var rsa = RSA.Create(); rsa.ImportFromPem(publicKey);
            if (rsa.KeySize < 2048 || !rsa.VerifyData(payload, signature, HashAlgorithmName.SHA256, RSASignaturePadding.Pkcs1)) throw new PolicyException("Invalid central signature");
            var snapshot = JsonSerializer.Deserialize<Snapshot>(payload, Wire.Json) ?? throw new PolicyException("Empty signed payload");
            if (snapshot.RobotId != robotId) throw new PolicyException("Signed payload targets another device");
            if (snapshot.IssuedAt > now.AddSeconds(30) || snapshot.ExpiresAt <= now || snapshot.ExpiresAt <= snapshot.IssuedAt) throw new PolicyException("Signed payload expired or clock uncertain");
            if (snapshot.Assignments.Count > 200 || snapshot.Triggers.Count > 1000 || snapshot.Commands.Count > 100) throw new PolicyException("Snapshot exceeds device limits");
            if (snapshot.AgentCommands is not null && (snapshot.AgentCommands.Count > 5 || snapshot.AgentCommands.Any(c => c.RobotId != robotId) || snapshot.AgentCommands.Select(c => c.Id).Distinct().Count() != snapshot.AgentCommands.Count)) throw new PolicyException("Invalid central agent commands");
            if (snapshot.Assignments.Select(a => a.Id).Distinct().Count() != snapshot.Assignments.Count || snapshot.Triggers.Select(t => t.Id).Distinct().Count() != snapshot.Triggers.Count) throw new PolicyException("Duplicate signed object IDs");
            return snapshot;
        }
        catch (Exception ex) when (ex is JsonException or FormatException or CryptographicException or ArgumentException) { throw new PolicyException("Malformed signed envelope"); }
    }
}
public static class Authorization
{
    public static readonly string[] Tools = ["cpu.sample", "process.list", "service.status", "file.inventory", "log.tail", "file.read", "file.write", "command.run", "service.control", "computer.reboot"
#if !LINUX_ROBOT
        , "desktop.launch"
#endif
    ];
    public static bool Writes(string tool) => tool is "file.write" or "command.run" or "service.control" or "computer.reboot"
#if !LINUX_ROBOT
        or "desktop.launch"
#endif
        || !Tools.Contains(tool);
    public static bool Active(string state) => state.ToUpperInvariant() is "RUNNING" or "ENABLED" or "EXECUTE";
    public static bool Terminal(string state) => state.ToUpperInvariant() is "STOPPED" or "DISABLED" or "REVOKED" or "COMPLETED";
    public static void Validate(Assignment assignment, TriggerDefinition d)
    {
        if (d.Script.Version != 1 || d.Script.Steps.Count is < 1 or > 8) throw new PolicyException("Only bounded version 1 managed DSL supported");
        if (d.CooldownSeconds is < 0 or > 86400 || d.OverlapPolicy != "skip" || d.MissedFirePolicy != "skip") throw new PolicyException("Unsupported overlap, missed-fire or cooldown policy");
        if (d.Type is not ("interval" or "daily" or "condition" or "file_change" or "service_state" or "task_result")) throw new PolicyException("Unsupported trigger type");
        switch (d.Type)
        {
            case "interval": if (d.IntervalSeconds is < 5 or > 86400) throw new PolicyException("Interval outside bounds"); break;
            case "daily":
                if (!TimeOnly.TryParseExact(d.TimeOfDay, "HH:mm", null, System.Globalization.DateTimeStyles.None, out _)) throw new PolicyException("Daily time must be HH:mm");
                try { TimeZoneInfo.FindSystemTimeZoneById(d.Timezone); } catch { throw new PolicyException("Unknown timezone"); }
                break;
            case "condition":
                if (!assignment.AllowedTools.Contains("cpu.sample") || d.Metric != "cpu" || d.Threshold is null or < 0 or > 100 || d.RecoveryThreshold is null or < 0 or > 100 || d.RecoveryThreshold >= d.Threshold || d.DurationSeconds is < 0 or > 86400) throw new PolicyException("Invalid authorized CPU condition");
                break;
            case "file_change":
                PathPolicy.Resolve(d.Path ?? "", assignment.AllowedPaths, true);
                if (d.Filter is null || d.Filter.Length > 100 || d.Filter.Contains('/') || d.Filter.Contains('\\')) throw new PolicyException("Invalid file filter"); break;
            case "service_state":
                if (!assignment.AllowedTools.Contains("service.status") || string.IsNullOrWhiteSpace(d.ServiceName) || d.ServiceName.Length > 256 || d.TargetStatus?.ToLowerInvariant() is not ("running" or "stopped" or "paused")) throw new PolicyException("Invalid authorized service state"); break;
            case "task_result":
                if (string.IsNullOrWhiteSpace(d.SourceAssignmentId) || d.SourceAssignmentId == assignment.Id || d.Outcome is not ("success" or "error")) throw new PolicyException("Invalid task result dependency"); break;
        }
        foreach (var step in d.Script.Steps)
        {
            if (!Tools.Contains(step.Tool) || !assignment.AllowedTools.Contains(step.Tool)) throw new PolicyException("Tool outside parent authorization: " + step.Tool);
            if (step.Parameters.ValueKind != JsonValueKind.Object) throw new PolicyException("Managed parameters must be an object");
            string[] allowed = step.Tool switch
            {
                "cpu.sample" => ["window_seconds"], "process.list" => ["limit", "name"], "service.status" => ["service_name"],
                "file.inventory" => ["path", "limit", "filter"], "log.tail" => ["path", "lines", "max_bytes"], "computer.reboot" => ["reason"],
                "file.read" => ["path", "max_bytes"], "file.write" => ["path", "content", "expected_sha256"],
                "command.run" => ["script", "working_directory", "timeout_seconds"], "service.control" => ["service_name", "action"],
#if !LINUX_ROBOT
                "desktop.launch" => ["executable", "arguments", "working_directory"],
#endif
                _ => []
            };
            if (step.Parameters.EnumerateObject().Any(p => !allowed.Contains(p.Name))) throw new PolicyException("Unknown managed parameter");
            switch (step.Tool)
            {
                case "cpu.sample": Integer(step.Parameters, "window_seconds", 1, 1, 30); break;
                case "process.list": Integer(step.Parameters, "limit", 100, 1, 500); OptionalString(step.Parameters, "name", 512); break;
                case "service.status": if (step.Parameters.TryGetProperty("service_name", out _)) RequiredString(step.Parameters, "service_name", 256); break;
                case "file.inventory":
                    PathPolicy.Resolve(RequiredString(step.Parameters, "path", 512), assignment.AllowedPaths, true); Integer(step.Parameters, "limit", 100, 1, 500);
                    if (step.Parameters.TryGetProperty("filter", out _)) { var filter = RequiredString(step.Parameters, "filter", 512); if (filter.Contains('/') || filter.Contains('\\')) throw new PolicyException("Invalid inventory filter"); } break;
                case "log.tail": PathPolicy.Resolve(RequiredString(step.Parameters, "path", 512), assignment.AllowedPaths); Integer(step.Parameters, "lines", 100, 1, 500); Integer(step.Parameters, "max_bytes", 65536, 1, 65536); break;
                case "file.read": PathPolicy.Resolve(RequiredString(step.Parameters, "path", 512), assignment.AllowedPaths); Integer(step.Parameters, "max_bytes", 65536, 1, 65536); break;
                case "file.write":
                    PathPolicy.Resolve(RequiredString(step.Parameters, "path", 512), assignment.AllowedPaths, allowNewFile: true);
                    if (!step.Parameters.TryGetProperty("content", out var content) || content.ValueKind != JsonValueKind.String || content.GetString()!.Length > 32768 || content.GetString()!.Contains('\0')) throw new PolicyException("Invalid file content");
                    var expected = RequiredString(step.Parameters, "expected_sha256", 64);
                    if (expected != "new" && (expected.Length != 64 || expected.Any(c => !Uri.IsHexDigit(c)))) throw new PolicyException("Invalid expected SHA256");
                    break;
                case "command.run":
                    RequiredString(step.Parameters, "script", 32768); PathPolicy.Resolve(RequiredString(step.Parameters, "working_directory", 512), assignment.AllowedPaths, true); Integer(step.Parameters, "timeout_seconds", 30, 1, 45); break;
                case "service.control":
                    RequiredString(step.Parameters, "service_name", 256);
                    if (RequiredString(step.Parameters, "action", 20) is not ("start" or "stop" or "restart")) throw new PolicyException("Invalid service action"); break;
                case "computer.reboot": RequiredString(step.Parameters, "reason", 500); break;
#if !LINUX_ROBOT
                case "desktop.launch":
                    DesktopLauncher.Validate(RequiredString(step.Parameters, "executable", 512), OptionalString(step.Parameters, "working_directory", 512));
                    OptionalString(step.Parameters, "arguments", 1024); break;
#endif
            }
        }
    }
    public static string RequiredString(JsonElement p, string name, int maximum)
    {
        if (!p.TryGetProperty(name, out var value) || value.ValueKind != JsonValueKind.String || string.IsNullOrWhiteSpace(value.GetString()) || value.GetString()!.Length > maximum) throw new PolicyException("Missing or invalid " + name);
        return value.GetString()!;
    }
    public static string? OptionalString(JsonElement p, string name, int maximum)
    {
        if (!p.TryGetProperty(name, out var value)) return null;
        if (value.ValueKind != JsonValueKind.String || value.GetString()!.Length > maximum || value.GetString()!.Contains('\0')) throw new PolicyException("Missing or invalid " + name);
        return string.IsNullOrWhiteSpace(value.GetString()) ? null : value.GetString();
    }
    public static double Number(JsonElement p, string name, double fallback, double minimum, double maximum)
    {
        if (!p.TryGetProperty(name, out var value)) return fallback;
        if (value.ValueKind != JsonValueKind.Number || !value.TryGetDouble(out double number) || !double.IsFinite(number) || number < minimum || number > maximum) throw new PolicyException("Invalid " + name);
        return number;
    }
    public static int Integer(JsonElement p, string name, int fallback, int minimum, int maximum)
    {
        var value = Number(p, name, fallback, minimum, maximum);
        if (value != Math.Truncate(value)) throw new PolicyException("Parameter must be an integer: " + name);
        return (int)value;
    }
    public static void ValidateDependencies(IEnumerable<RegisteredTrigger> triggers)
    {
        var edges = triggers.Where(t => t.Definition.Type == "task_result").GroupBy(t => t.AssignmentId).ToDictionary(g => g.Key, g => g.Select(t => t.Definition.SourceAssignmentId!).ToList());
        var visiting = new HashSet<string>(); var visited = new HashSet<string>();
        void Visit(string id, int depth)
        {
            if (depth > 8 || visiting.Contains(id)) throw new PolicyException("Task dependency cycle or depth exceeds 8");
            if (visited.Contains(id)) return;
            visiting.Add(id); if (edges.TryGetValue(id, out var sources)) foreach (var source in sources) Visit(source, depth + 1);
            visiting.Remove(id); visited.Add(id);
        }
        foreach (var id in edges.Keys) Visit(id, 0);
    }
}
#if !LINUX_ROBOT
public static class PathPolicy
{
    public static string Resolve(string path, IEnumerable<string> allowedRoots, bool directory = false, bool allowNewFile = false)
    {
        if (string.IsNullOrWhiteSpace(path) || !System.IO.Path.IsPathFullyQualified(path) || path.StartsWith("\\\\") || path.IndexOf(':', 2) >= 0) throw new PolicyException("Only absolute local drive paths authorized");
        var full = System.IO.Path.TrimEndingDirectorySeparator(System.IO.Path.GetFullPath(path));
        var roots = allowedRoots.Select(r => System.IO.Path.IsPathFullyQualified(r) && !r.StartsWith("\\\\") ? System.IO.Path.TrimEndingDirectorySeparator(System.IO.Path.GetFullPath(r)) : throw new PolicyException("Authorization root must be an absolute local path")).ToList();
        if (!roots.Any(root => full.Equals(root, StringComparison.OrdinalIgnoreCase) || full.StartsWith(root + System.IO.Path.DirectorySeparatorChar, StringComparison.OrdinalIgnoreCase))) throw new PolicyException("Path outside parent authorization");
        if (directory ? !Directory.Exists(full) : !File.Exists(full) && !(allowNewFile && Directory.Exists(System.IO.Path.GetDirectoryName(full)) && !Directory.Exists(full))) throw new PolicyException("Authorized path unavailable");
        var current = System.IO.Path.GetPathRoot(full)!;
        foreach (var part in full[current.Length..].Split(System.IO.Path.DirectorySeparatorChar, StringSplitOptions.RemoveEmptyEntries))
        {
            current = System.IO.Path.Combine(current, part);
            if (allowNewFile && current.Equals(full, StringComparison.OrdinalIgnoreCase) && !File.Exists(current)) break;
            if ((File.GetAttributes(current) & FileAttributes.ReparsePoint) != 0) throw new PolicyException("Reparse points prohibited");
        }
        return full;
    }
}
#endif
public sealed class LeaseClock
{
    readonly TimeProvider time;
    readonly object gate = new();
    DateTimeOffset anchor; long tick; bool synchronized; bool uncertain;
    public LeaseClock(TimeProvider time) => this.time = time;
    public void Renew(DateTimeOffset issuedAt, DateTimeOffset expiresAt)
    {
        lock (gate)
        {
        if (issuedAt > time.GetUtcNow().AddSeconds(30) || expiresAt <= issuedAt) throw new PolicyException("Uncertain central clock");
        anchor = issuedAt; tick = time.GetTimestamp(); synchronized = true; uncertain = false;
        }
    }
    public bool Valid(DateTimeOffset until)
    {
        lock (gate)
        {
        if (!synchronized || uncertain) return false;
        var elapsed = time.GetElapsedTime(tick); var trusted = anchor + elapsed;
        if (time.GetUtcNow() < trusted.AddSeconds(-5) || time.GetUtcNow() > trusted.AddSeconds(30)) { uncertain = true; return false; }
        return trusted < until && time.GetUtcNow() < until;
        }
    }
}
