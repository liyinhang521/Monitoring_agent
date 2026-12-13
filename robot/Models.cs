using System.Text.Json;
using System.Text.Json.Serialization;

namespace ManagedRobot;

public static class Wire
{
    public static readonly JsonSerializerOptions Json = new() { PropertyNamingPolicy = JsonNamingPolicy.SnakeCaseLower, PropertyNameCaseInsensitive = false, UnmappedMemberHandling = JsonUnmappedMemberHandling.Disallow, DefaultIgnoreCondition = JsonIgnoreCondition.WhenWritingNull };
    public static JsonElement Element(object value) => JsonSerializer.SerializeToElement(value, Json);
}
public sealed record SignedEnvelope(string Payload, string Signature, string KeyId);
public sealed record LoginSecret(string Ciphertext);
public sealed record Snapshot(string RobotId, DateTimeOffset IssuedAt, DateTimeOffset ExpiresAt, List<Assignment> Assignments, List<RegisteredTrigger> Triggers, List<RebootCommand> Commands, List<AgentCommand>? AgentCommands = null);
public sealed record AgentCommand(string Id, string RunId, string RobotId, ToolStep Step, List<string> AllowedTools, List<string> AllowedPaths, string AuthorizationRef, DateTimeOffset ExpiresAt);
public sealed record AgentCommandResult(string Outcome, JsonElement Data, string? Error = null, string? FailureStage = null);
public sealed record AgentClaim(bool Authorized);
public sealed record AgentResultAck(bool Accepted, bool Duplicate);
public sealed record Assignment
{
    public string Id { get; init; } = "";
    public string TaskId { get; init; } = "";
    public int TaskRevision { get; init; } = 1;
    public long ControlSeq { get; init; }
    public string DesiredState { get; init; } = "enabled";
    public string Prompt { get; init; } = "";
    public string PlanMode { get; init; } = "template";
    public string Template { get; init; } = "cpu";
    public List<string> AllowedTools { get; init; } = ["cpu.sample"];
    public List<string> AllowedPaths { get; init; } = [];
    public int IntervalSeconds { get; init; } = 5;
    public DateTimeOffset LeaseUntil { get; init; }
    public string Status { get; init; } = "DISPATCHED";
    public string? DependsOnTaskId { get; init; }
    public string? InputEvidenceId { get; init; }
    public string? RobotId { get; init; }
    public DateTimeOffset? ValidUntil { get; init; }
    public DateTimeOffset? ValidFrom { get; init; }
    [JsonExtensionData] public Dictionary<string, JsonElement>? Metadata { get; init; }
}
public sealed record ToolStep(string Tool, JsonElement Parameters);
public sealed record TaskScript(int Version, List<ToolStep> Steps);
public sealed record TriggerDefinition
{
    public string Name { get; init; } = "";
    public string Type { get; init; } = "interval";
    public int IntervalSeconds { get; init; } = 5;
    public string Timezone { get; init; } = "Asia/Shanghai";
    public int CooldownSeconds { get; init; }
    public string OverlapPolicy { get; init; } = "skip";
    public string MissedFirePolicy { get; init; } = "skip";
    public TaskScript Script { get; init; } = new(1, []);
    public string Reason { get; init; } = "";
    public string? TimeOfDay { get; init; }
    public string? Metric { get; init; }
    public double? Threshold { get; init; }
    public int DurationSeconds { get; init; }
    public double? RecoveryThreshold { get; init; }
    public string? Path { get; init; }
    public string? Filter { get; init; } = "*";
    public string? ServiceName { get; init; }
    public string? TargetStatus { get; init; }
    public string? SourceAssignmentId { get; init; }
    public string? Outcome { get; init; }
}
public sealed record RegisteredTrigger
{
    public string Id { get; init; } = "";
    public string RobotId { get; init; } = "";
    public string TaskId { get; init; } = "";
    public string AssignmentId { get; init; } = "";
    public int Revision { get; init; } = 1;
    public TriggerDefinition Definition { get; init; } = new();
    public string DesiredState { get; init; } = "enabled";
    public string ReportedState { get; init; } = "SYNC_PENDING";
    public long ControlSeq { get; init; }
    public DateTimeOffset? LastSync { get; init; }
    public DateTimeOffset? LastFireAt { get; init; }
    public string? LastOutcome { get; init; }
    public string? DefinitionHash { get; init; }
    public string? ScriptHash { get; init; }
    public string? BundleHash { get; init; }
    public string? AuthorizationRef { get; init; }
    [JsonExtensionData] public Dictionary<string, JsonElement>? Metadata { get; init; }
}
public sealed record RebootCommand
{
    public string OperationId { get; init; } = "";
    public string RobotId { get; init; } = "";
    public long DeviceControlSeq { get; init; }
    public bool Authorized { get; init; }
    public bool ForceAppsClosed { get; init; }
    public bool AutoLoginOnce { get; init; }
    public string? AuthorizationRef { get; init; }
    public string Reason { get; init; } = "";
    public DateTimeOffset ExecuteAt { get; init; }
    public DateTimeOffset ExpiresAt { get; init; }
    public string DesiredState { get; init; } = "enabled";
    public int MaxAttempts { get; init; } = 1;
    [JsonExtensionData] public Dictionary<string, JsonElement>? Metadata { get; init; }
}
public sealed record CpuSample(double Value, string Unit, DateTimeOffset CollectedAt, double WindowSeconds, string BootId);
public sealed record Occurrence(string Id, string TriggerId, string AssignmentId, int Revision, string EvidenceKey, DateTimeOffset ScheduledAt, string State, string ExecutionId);
public sealed record RobotEvent(string EventId, string? AssignmentId, string? TriggerId, string? OccurrenceId, string Type, JsonElement Data);
public sealed record ToolResult(string Tool, JsonElement Data);
public sealed record TriggerCheckpoint
{
    public DateTimeOffset? NextFireAt { get; set; }
    public DateTimeOffset? LastFireAt { get; set; }
    public DateTimeOffset? HighSince { get; set; }
    public DateTimeOffset? LastSampleAt { get; set; }
    public string? LastSampleBootId { get; set; }
    public bool Armed { get; set; } = true;
    public string? LastEventKey { get; set; }
    public string? LastOutcome { get; set; }
    public string? LastServiceStatus { get; set; }
}
