using System.Collections.Concurrent;
using System.Net;
using System.Net.Http.Headers;
using System.Security.Principal;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using System.Text.Json.Serialization;
namespace ManagedRobot;
public sealed record RobotConfig
{
    public string CentralUrl { get; init; } = "";
    public string? EnrollmentToken { get; init; }
    public string StateDirectory { get; init; } = "";
    public bool AllowLoopbackHttp { get; init; }
    public string ServiceName { get; init; } = "MultiAgentRobot";
    public int HeartbeatSeconds { get; init; } = 5;
    public int MaxConcurrency { get; init; } = 5;
    public string? Name { get; init; }
    public long MaxCacheBytes { get; init; } = 200L * 1024 * 1024;
    [JsonIgnore] public string? SourcePath { get; init; }
}
public sealed class RobotRuntime : IAsyncDisposable
{
    readonly RobotConfig config; readonly StateStore store; readonly IManagedTools tools; readonly IRebootSystem reboot; readonly HttpClient client; readonly TimeProvider time; readonly LeaseClock leases;
    DeviceIdentity? identity; readonly string instance = Guid.NewGuid().ToString();
    readonly SemaphoreSlim networkControl = new(1, 1), planningSlots = new(2, 2), executionSlots;
    readonly ConcurrentDictionary<string, Execution> executions = new(); readonly ConcurrentDictionary<string, byte> planning = new();
    readonly ConcurrentDictionary<string, DateTimeOffset> retryPlanningAt = new(); readonly ConcurrentDictionary<string, FileEventSource> sources = new();
    readonly CancellationTokenSource lifetime = new(); volatile bool online; volatile bool maintenance; bool revoked; int fairness;
    List<RebootCommand> commands = []; readonly object commandGate = new();
    List<AgentCommand> agentCommands = [];
    HashSet<string> terminalRulesAcknowledged = [];
    long schedulerLastTick;
    readonly IAutoLoginSystem autoLogin;
    public RobotRuntime(RobotConfig config, StateStore store, IManagedTools tools, IRebootSystem reboot, HttpClient client, TimeProvider? time = null, IAutoLoginSystem? autoLogin = null)
    {
        if (!Uri.TryCreate(config.CentralUrl, UriKind.Absolute, out var url) || (url.Scheme != "https" && !(config.AllowLoopbackHttp && url.Scheme == "http" && url.IsLoopback)) || !string.IsNullOrEmpty(url.UserInfo)) throw new PolicyException("CentralUrl requires HTTPS or explicitly enabled loopback HTTP");
        if (config.HeartbeatSeconds is < 1 or > 300 || config.MaxConcurrency is < 1 or > 5) throw new PolicyException("Heartbeat or concurrency outside bounds");
        this.config = config; this.store = store; this.tools = tools; this.reboot = reboot; this.client = client; this.time = time ?? TimeProvider.System;
#if LINUX_ROBOT
        this.autoLogin = autoLogin ?? new LinuxAutoLoginSystem();
#else
        this.autoLogin = autoLogin ?? new WindowsAutoLoginSystem(config.StateDirectory);
#endif
        LocalSecurity.ProtectDirectory(config.StateDirectory); identity = LocalSecurity.LoadIdentity(config.StateDirectory);
        var centralAddress = new Uri(config.CentralUrl.TrimEnd('/') + "/");
        if (client.BaseAddress != centralAddress) client.BaseAddress = centralAddress;
        if (client.Timeout != TimeSpan.FromSeconds(65)) client.Timeout = TimeSpan.FromSeconds(65);
        leases = new(this.time); executionSlots = new(config.MaxConcurrency, config.MaxConcurrency);
        store.RecoverInterrupted(this.time.GetUtcNow());
        foreach (var op in store.Operations().Where(o => o.Status is "PREPARING" or "SUBMITTED" or "OUTCOME_UNKNOWN" or "VERIFYING_LOGIN"))
        {
            var recovered = reboot.Boot.Verified && reboot.Boot.BootId != op.OriginalBootId && op.SubmittedAt.HasValue && reboot.Boot.StartedAt > op.SubmittedAt
                ? op with { Status = op.Command.AutoLoginOnce ? "VERIFYING_LOGIN" : "VERIFIED", NewBootId = reboot.Boot.BootId } : op with { Status = "OUTCOME_UNKNOWN", Error = "System boot not verified; no replay" };
            store.Operation(recovered); RebootEvent(recovered);
        }
    }
    object Capabilities()
    {
        var capability = reboot.Probe();
        var loginCapability = autoLogin.Probe();
        var workspace = Path.Combine(config.StateDirectory, "workspace");
        LocalSecurity.ProtectDirectory(workspace);
#if LINUX_ROBOT
        bool administrator = LinuxNative.GetEffectiveUserId() == 0;
        const string family = "linux", shell = "bash", manager = "systemd";
#else
        bool administrator = new WindowsPrincipal(WindowsIdentity.GetCurrent()).IsInRole(WindowsBuiltInRole.Administrator);
        const string family = "windows", shell = "powershell", manager = "scm";
#endif
        return new { tools = Authorization.Tools, is_admin = administrator, os_family = family, command_shell = shell, service_manager = manager, os_version = Environment.OSVersion.VersionString,
            agent_workspace = workspace, agent_version = typeof(RobotRuntime).Assembly.GetName().Version?.ToString(3),
            reboot_available = capability.PrivilegePresent, reboot_unattended_supported = capability.UnattendedSupported, reboot_force_supported = capability.PrivilegePresent, command_tasks_supported = true, agent_loop_supported = true, reboot_capability_reason = capability.Reason,
            auto_login_once_supported = loginCapability.Supported, auto_login_reason = loginCapability.Reason,
            boot_evidence_verified = reboot.Boot.Verified, boot_started_at = reboot.Boot.StartedAt, boot_event_record_id = reboot.Boot.EventRecordId, boot_evidence_source = reboot.Boot.Source, max_concurrency = config.MaxConcurrency,
            scheduler_last_tick_at = Interlocked.Read(ref schedulerLastTick) == 0 ? (DateTimeOffset?)null : DateTimeOffset.FromUnixTimeMilliseconds(Interlocked.Read(ref schedulerLastTick)) };
    }
    async Task<T> Post<T>(string path, object body, CancellationToken cancellationToken)
    {
        using var request = new HttpRequestMessage(HttpMethod.Post, path) { Content = new StringContent(JsonSerializer.Serialize(body, Wire.Json), System.Text.Encoding.UTF8, "application/json") };
        if (identity is not null) request.Headers.Authorization = new AuthenticationHeaderValue("Bearer", identity.DeviceToken);
        using var response = await client.SendAsync(request, HttpCompletionOption.ResponseHeadersRead, cancellationToken);
        if (response.StatusCode == HttpStatusCode.Unauthorized || response.StatusCode == HttpStatusCode.Forbidden && path == "agent/heartbeat") { online = false; revoked = true; CancelUnauthorized(); throw new CentralException((int)response.StatusCode); }
        if (!response.IsSuccessStatusCode) throw new CentralException((int)response.StatusCode);
        if (response.Content.Headers.ContentLength > 4_000_000) throw new PolicyException("Central response exceeds device limit");
        await using var input = await response.Content.ReadAsStreamAsync(cancellationToken); using var buffer = new MemoryStream();
        var chunk = new byte[8192]; int read;
        while ((read = await input.ReadAsync(chunk, cancellationToken)) > 0) { if (buffer.Length + read > 4_000_000) throw new PolicyException("Central response exceeds device limit"); buffer.Write(chunk, 0, read); }
        return JsonSerializer.Deserialize<T>(buffer.ToArray(), Wire.Json) ?? throw new PolicyException("Invalid central response");
    }
    async Task Enroll(CancellationToken token)
    {
        if (identity is not null) return;
        if (string.IsNullOrWhiteSpace(config.EnrollmentToken)) throw new PolicyException("EnrollmentToken required for first enrollment");
        var response = await Post<EnrollmentResponse>("agent/enroll", new { enrollment_token = config.EnrollmentToken, name = config.Name ?? Environment.MachineName, hostname = Environment.MachineName, os_version = Environment.OSVersion.VersionString, agent_version = typeof(RobotRuntime).Assembly.GetName().Version?.ToString(3) ?? "0.1.0", capabilities = Capabilities() }, token);
        if (response.ProtocolVersion != 1) throw new PolicyException("Unsupported central protocol version");
        identity = new(response.RobotId, response.DeviceToken, response.SigningPublicKey, response.ProtocolVersion.ToString());
        LocalSecurity.SaveIdentity(config.StateDirectory, identity); LocalSecurity.ClearEnrollmentToken(config.SourcePath);
    }
    async Task Heartbeat(CancellationToken token)
    {
        await networkControl.WaitAsync(token);
        try
        {
            await Enroll(token);
            var reportRules = SelectReportRules(store.Triggers(), terminalRulesAcknowledged);
            var assignments = store.Assignments().ToDictionary(a => a.Id);
            var states = reportRules.Select(t => { var cp = store.Checkpoint(t.Id); return new { trigger_id = t.Id, revision = t.Revision, control_seq = t.ControlSeq, reported_state = Reported(t, assignments.GetValueOrDefault(t.AssignmentId)), last_fire_at = cp.LastFireAt, last_outcome = cp.LastOutcome }; }).ToArray();
            var envelope = await Post<SignedEnvelope>("agent/heartbeat", new { boot_id = reboot.Boot.BootId, service_instance_id = instance, capabilities = Capabilities(), trigger_states = states }, token);
            var snapshot = EnvelopeVerifier.Verify(envelope, identity!.SigningPublicKey, identity.RobotId, time.GetUtcNow());
            if (snapshot.Assignments.Any(a => a.RobotId is not null && a.RobotId != identity.RobotId) || snapshot.Triggers.Any(t => t.RobotId != identity.RobotId)) throw new PolicyException("Snapshot contains foreign assignment or trigger");
            store.ApplySnapshot(snapshot); leases.Renew(snapshot.IssuedAt, snapshot.ExpiresAt); online = true; revoked = false;
            foreach (var t in reportRules.Where(t => Authorization.Terminal(t.DesiredState)))
                terminalRulesAcknowledged.Add(ReportKey(t));
            lock (commandGate) { commands = snapshot.Commands; agentCommands = snapshot.AgentCommands ?? []; }
            CancelUnauthorized();
            var included = snapshot.Assignments.Select(a => a.Id).ToHashSet();
            foreach (var a in store.Assignments().Where(a => included.Contains(a.Id))) TaskState(a, Authorization.Active(a.DesiredState) ? "ACCEPTED" : a.DesiredState.ToUpperInvariant(), "signed snapshot applied");
        }
        catch { online = false; throw; }
        finally { networkControl.Release(); }
    }
    static string ReportKey(RegisteredTrigger t) => $"{t.Id}:{t.Revision}:{t.ControlSeq}";
    internal static RegisteredTrigger[] SelectReportRules(IEnumerable<RegisteredTrigger> rules, HashSet<string> acknowledged) =>
        rules.Where(t => !Authorization.Terminal(t.DesiredState) || !acknowledged.Contains(ReportKey(t)))
             .OrderBy(t => Authorization.Terminal(t.DesiredState)).Take(512).ToArray();
    string Reported(RegisteredTrigger t, Assignment? a)
    {
        if (a is null || Authorization.Terminal(a.DesiredState) || Authorization.Terminal(t.DesiredState)) return "DISABLED";
        if (!Authorization.Active(a.DesiredState) || !Authorization.Active(t.DesiredState)) return "PAUSED";
        if (!leases.Valid(Deadline(a))) return "EXPIRED";
        if (store.Get("fault:" + t.Id + ":" + t.Revision) is not null) return "ERROR";
        var observation = Observation(t); if (observation is not null && !observation.Completed) return observation.Failed ? "ERROR" : "SYNC_PENDING";
        return "ENABLED";
    }
    RepairObservation? Observation(RegisteredTrigger t)
    {
        var json = store.Get("observation:" + t.Id + ":" + t.Revision);
        return json is null ? null : JsonSerializer.Deserialize<RepairObservation>(json, Wire.Json);
    }
    void SaveObservation(RegisteredTrigger t, RepairObservation state) => store.Set("observation:" + t.Id + ":" + t.Revision, JsonSerializer.Serialize(state, Wire.Json));
    static DateTimeOffset Deadline(Assignment a) => a.ValidUntil.HasValue && a.ValidUntil < a.LeaseUntil ? a.ValidUntil.Value : a.LeaseUntil;
    bool Allowed(Assignment a, RegisteredTrigger t, bool observing = false)
    {
        if (maintenance || revoked || a.ValidFrom > time.GetUtcNow() || !Authorization.Active(a.DesiredState) || !Authorization.Active(t.DesiredState) || !leases.Valid(Deadline(a)) || store.Get("fault:" + t.Id + ":" + t.Revision) is not null) return false;
        if (!online && (t.Definition.Script.Steps.Any(s => Authorization.Writes(s.Tool) || s.Tool is "file.inventory" or "log.tail" or "file.read") || t.Definition.Type == "file_change")) return false;
        if (t.AuthorizationRef is not null && t.AuthorizationRef != a.Id + ":" + a.TaskRevision) return false;
        var observation = Observation(t);
        if (observation is not null && (observation.Failed || !observation.Completed && !observing)) return false;
        return true;
    }
    void CancelUnauthorized()
    {
        var assignments = store.Assignments().ToDictionary(a => a.Id); var triggers = store.Triggers().ToDictionary(t => t.Id);
        foreach (var execution in executions.Values)
            if (!assignments.TryGetValue(execution.AssignmentId, out var a) || !triggers.TryGetValue(execution.TriggerId, out var t) || !Allowed(a, t, execution.Observing) || a.ControlSeq != execution.ControlSeq || t.Revision != execution.Revision) execution.Cancel.Cancel();
    }
    void TaskState(Assignment a, string status, string reason)
    {
        store.QueueEvent(new(StateStore.StableId("state:" + instance + ":" + a.Id + ":" + a.ControlSeq + ":" + status), a.Id, null, null, "task_state", Wire.Element(new { status, control_seq = a.ControlSeq, task_revision = a.TaskRevision, reason, boot_id = reboot.Boot.BootId, service_instance_id = instance })));
    }
    static TriggerDefinition Template(Assignment a)
    {
        ToolStep step = a.Template switch
        {
            "cpu" => new("cpu.sample", Wire.Element(new { window_seconds = 1 })),
            "process" => new("process.list", Wire.Element(new { limit = 100 })),
            "service" => new("service.status", Wire.Element(new { service_name = "Spooler" })),
            "file" when a.AllowedPaths.Count > 0 => new("file.inventory", Wire.Element(new { path = a.AllowedPaths[0], limit = 100, filter = "*" })),
            "log" when a.AllowedPaths.Count > 0 => new("log.tail", Wire.Element(new { path = ResolveLog(a), lines = 100, max_bytes = 65536 })),
            _ => throw new PolicyException("Template needs an authorized target path or supported template")
        };
        return new() { Name = a.Template + " managed monitor", IntervalSeconds = a.IntervalSeconds, Script = new(1, [step]), Reason = "Local validated template from assignment " + a.Id };
    }
    static string ResolveLog(Assignment a)
    {
        foreach (var path in a.AllowedPaths)
        {
            if (File.Exists(path)) return PathPolicy.Resolve(path, a.AllowedPaths);
            if (!Directory.Exists(path)) continue;
            var directory = PathPolicy.Resolve(path, a.AllowedPaths, true);
            foreach (var file in Directory.EnumerateFiles(directory, "*.log").Take(100))
                if ((File.GetAttributes(file) & FileAttributes.ReparsePoint) == 0) return PathPolicy.Resolve(file, a.AllowedPaths);
        }
        throw new PolicyException("No authorized .log file found; use model plan for an explicit filename");
    }
    async Task Plan(Assignment a, CancellationToken token)
    {
        if (a.PlanMode == "command") return;
        if (!online || !Authorization.Active(a.DesiredState) || !leases.Valid(Deadline(a)) || retryPlanningAt.TryGetValue(a.Id, out var retry) && retry > time.GetUtcNow()) return;
        if (!planning.TryAdd(a.Id, 0)) return;
        await planningSlots.WaitAsync(token);
        try
        {
            var existing = store.Triggers().Where(t => t.AssignmentId == a.Id).ToList();
            var candidates = store.Candidates(a.Id);
            if (existing.Count > 0 && !existing.Any(t => store.Get("fault:" + t.Id + ":" + t.Revision) == "repair")) return;
            if (candidates.Count == 0)
            {
                TaskState(a, "PREPARING", "building bounded managed plan");
                List<TriggerDefinition> definitions;
                bool runtimeRepair = existing.Count > 0;
                if (runtimeRepair && !store.TryRepair(a.Id, a.TaskRevision, time.GetUtcNow(), true))
                {
                    foreach (var t in existing) store.Set("fault:" + t.Id + ":" + t.Revision, "blocked");
                    TaskState(a, "FAILED", "Runtime repair budget exhausted or cooling down"); return;
                }
                string? error = runtimeRepair ? "Previous managed execution failed; preserve authorization" : null;
                int attempt = 0;
                while (true)
                {
                    using var budget = CancellationTokenSource.CreateLinkedTokenSource(token); budget.CancelAfter(TimeSpan.FromSeconds(60));
                    try
                    {
                        definitions = a.PlanMode == "template" ? [Template(a)] : (await Post<PlanResponse>("agent/plan", new { assignment_id = a.Id, capabilities = Capabilities(), error, attempt }, budget.Token)).Plan.Triggers;
                        if (definitions.Count is < 1 or > 8) throw new PolicyException("Plan trigger count outside limit");
                        foreach (var definition in definitions) Authorization.Validate(a, definition);
                        break;
                    }
                    catch (PolicyException ex)
                    {
                        if (!store.TryRepair(a.Id, a.TaskRevision, time.GetUtcNow(), runtimeRepair)) { TaskState(a, "FAILED", "Repair budget exhausted; " + ex.Message); return; }
                        error = ex.Message; attempt++; if (attempt > 3) { TaskState(a, "FAILED", "Preparation validation failed"); return; }
                        TaskState(a, "REPAIRING", error);
                    }
                }
                for (int i = 0; i < definitions.Count; i++)
                {
                    var old = runtimeRepair ? existing.ElementAtOrDefault(i) : null;
                    store.SaveCandidate(old?.Id ?? StateStore.StableId("trigger:" + a.Id + ":" + a.TaskRevision + ":" + i), a, old?.Revision ?? 0, definitions[i]);
                }
                candidates = store.Candidates(a.Id);
            }
            foreach (var candidate in candidates.Where(c => !c.Registered))
            {
                var current = store.Assignments().FirstOrDefault(x => x.Id == a.Id);
                if (current is null || current.ControlSeq != a.ControlSeq || !Authorization.Active(current.DesiredState) || !leases.Valid(Deadline(current))) return;
                var ack = await Post<RegisterResponse>("agent/triggers/register", new { assignment_id = a.Id, trigger_id = candidate.Id, base_revision = candidate.BaseRevision, definition = candidate.Definition }, token);
                Authorization.Validate(current, ack.Definition);
                if (candidate.BaseRevision > 0 && ack.Revision <= candidate.BaseRevision)
                {
                    store.Set("fault:" + candidate.Id + ":" + candidate.BaseRevision, "blocked");
                    TaskState(a, "NEEDS_CENTRAL_ACTION", "Repair returned unchanged failed version; execution remains disabled"); return;
                }
                if (candidate.BaseRevision > 0)
                {
                    if (ack.Definition.Script.Steps.Any(s => Authorization.Writes(s.Tool))) { store.Set("fault:" + candidate.Id + ":" + ack.Revision, "blocked"); TaskState(a, "NEEDS_CENTRAL_ACTION", "Write-action repair cannot be automatically trialed"); return; }
                    store.Set("observation:" + candidate.Id + ":" + ack.Revision, JsonSerializer.Serialize(new RepairObservation(), Wire.Json));
                }
                store.CandidateRegistered(candidate.Id);
                TaskState(a, "QUEUED", "SYNC_PENDING: registration accepted, waiting for signed activation");
            }
        }
        catch (CentralException ex) { retryPlanningAt[a.Id] = time.GetUtcNow().AddSeconds(60); TaskState(a, "NEEDS_CENTRAL_ACTION", "Central planning or registration rejected: HTTP " + ex.Status); }
        catch (Exception ex) when (ex is HttpRequestException or TaskCanceledException) { retryPlanningAt[a.Id] = time.GetUtcNow().AddSeconds(30); TaskState(a, "DEGRADED", "Planning transport unavailable; existing authorization preserved"); }
        finally { planning.TryRemove(a.Id, out _); planningSlots.Release(); }
    }
    async Task Tick(CancellationToken token)
    {
        Interlocked.Exchange(ref schedulerLastTick, time.GetUtcNow().ToUnixTimeMilliseconds());
        CancelUnauthorized();
        var assignments = store.Assignments().ToDictionary(a => a.Id);
        var triggers = store.Triggers();
        try { Authorization.ValidateDependencies(triggers); }
        catch (PolicyException ex) { foreach (var t in triggers.Where(t => t.Definition.Type == "task_result")) Fault(t, ex.Message, false); }
        var groups = triggers.Where(t => assignments.ContainsKey(t.AssignmentId)).GroupBy(t => t.AssignmentId).ToList();
        if (groups.Count == 0) return;
        int start = (fairness++) % groups.Count;
        CpuSample? cpu = null;
        for (int offset = 0; offset < groups.Count; offset++)
        {
            var group = groups[(start + offset) % groups.Count]; var a = assignments[group.Key];
            foreach (var t in group)
            {
                var observation = Observation(t); bool observing = observation is not null && !observation.Completed;
                if (!Allowed(a, t, observing) || observing && observation!.NextAt > time.GetUtcNow()) continue;
                try
                {
                    if (t.RobotId != identity!.RobotId || t.TaskId != a.TaskId) throw new PolicyException("Trigger parent identity mismatch");
                    Authorization.Validate(a, t.Definition);
                    if (t.Definition.Type == "task_result" && (!assignments.ContainsKey(t.Definition.SourceAssignmentId!) || !Authorization.Active(assignments[t.Definition.SourceAssignmentId!].DesiredState))) throw new PolicyException("Task result source unavailable");
                    if (observing && t.Definition.Script.Steps.Any(s => Authorization.Writes(s.Tool))) { Fault(t, "High-impact tools cannot run repair observations", false); TaskState(a, "NEEDS_CENTRAL_ACTION", "Write-action repair requires central handling"); continue; }
                    TriggerSignal signal = new();
                    switch (observing ? "observation" : t.Definition.Type)
                    {
                        case "condition": cpu ??= await tools.SampleCpu(1, token); signal = new(cpu); break;
                        case "service_state": signal = new(ServiceStatus: tools.ServiceStatus(t.Definition.ServiceName!)); break;
                        case "file_change":
                            if (sources.Count >= 64 && !sources.ContainsKey(t.Id + ":" + t.Revision)) throw new PolicyException("File watcher capacity reached (64)");
                            var source = sources.GetOrAdd(t.Id + ":" + t.Revision, _ => new(t.Definition.Path!, t.Definition.Filter!, a.AllowedPaths));
                            if (source.Overflowed)
                            {
                                var baseline = source.Reconcile();
                                store.QueueEvent(new(StateStore.StableId("file-loss:" + t.Id + ":" + time.GetUtcNow().ToUnixTimeSeconds()), t.AssignmentId, t.Id, null, "trigger_error", Wire.Element(new { reason = "File event overflow; change history incomplete; bounded baseline reconciled without replay", baseline_entries = baseline })));
                                break;
                            }
                            signal = source.Take(); break;
                        case "task_result":
                            var result = store.LatestResult(t.Definition.SourceAssignmentId!);
                            if (result.HasValue) signal = new(EventKey: result.Value.Id, EventAt: result.Value.Data.GetProperty("finished_at").GetDateTimeOffset(), ResultOutcome: result.Value.Data.GetProperty("outcome").GetString()); break;
                    }
                    var cp = store.Checkpoint(t.Id); bool wasArmed = cp.Armed;
                    var previousServiceStatus = cp.LastServiceStatus;
                    var key = observing ? "observe:" + observation!.Successes : TriggerEngine.Evaluate(t.Definition, cp, time.GetUtcNow(), signal);
                    if (!observing && t.Definition.Type == "service_state" && string.Equals(t.Definition.TargetStatus, "stopped", StringComparison.OrdinalIgnoreCase) && string.Equals(previousServiceStatus, "stopped", StringComparison.OrdinalIgnoreCase) && string.Equals(signal.ServiceStatus, "running", StringComparison.OrdinalIgnoreCase))
                    {
                        var collectedAt = time.GetUtcNow();
                        store.SaveCheckpointAndEvent(t.Id, cp, new(StateStore.StableId("service-recovered:" + t.Id + ":" + t.Revision + ":" + collectedAt.ToString("O")), t.AssignmentId, t.Id, null, "trigger_recovered", Wire.Element(new { service_name = t.Definition.ServiceName, status = signal.ServiceStatus, collected_at = collectedAt, revision = t.Revision, control_seq = t.ControlSeq, metric = "service" })));
                        continue;
                    }
                    if (!observing && t.Definition.Type == "condition" && !wasArmed && cp.Armed && signal.Cpu is CpuSample recovered)
                    {
                        store.SaveCheckpointAndEvent(t.Id, cp, new(StateStore.StableId("recovered:" + t.Id + ":" + t.Revision + ":" + recovered.CollectedAt.ToUniversalTime().ToString("O")), t.AssignmentId, t.Id, null, "trigger_recovered", Wire.Element(new { cpu = recovered, value = recovered.Value, collected_at = recovered.CollectedAt.ToUniversalTime(), revision = t.Revision, control_seq = t.ControlSeq, metric = "cpu" })));
                        continue;
                    }
                    if (key is null) { store.SaveCheckpoint(t.Id, cp); continue; }
                    if (observing && store.OccurrenceState(t.Id, t.Revision, key) == "outcome_unknown") { observation!.Failed = true; SaveObservation(t, observation); Fault(t, "Observation interrupted; unknown evidence cannot promote repair", false); continue; }
                    var occurrence = store.Reserve(t, key, time.GetUtcNow(), cp, signal.Cpu, observing ? "repair_observation" : "normal");
                    if (occurrence is null) continue;
                    if (!executionSlots.Wait(0)) { store.Complete(occurrence, "error", occurrence.ScheduledAt, time.GetUtcNow(), [], "Execution capacity reached; trigger skipped", observing ? "repair_observation" : "normal"); continue; }
                    var cancel = CancellationTokenSource.CreateLinkedTokenSource(token, lifetime.Token); cancel.CancelAfter(TimeSpan.FromSeconds(60));
                    var execution = new Execution(a.Id, t.Id, a.ControlSeq, t.Revision, cancel, observing);
                    executions[occurrence.Id] = execution; execution.Task = Execute(a, t, occurrence, execution);
                    break; // At most one start per assignment in each fair pass.
                }
                catch (OperationCanceledException) when (token.IsCancellationRequested) { throw; }
                catch (Exception ex) when (ex is PolicyException or System.ComponentModel.Win32Exception or IOException or InvalidOperationException) { Fault(t, ex.Message, ex is not PolicyException); }
            }
        }
        var sourceKeys = triggers.Where(t => Allowed(assignments[t.AssignmentId], t)).Select(t => t.Id + ":" + t.Revision).ToHashSet();
        foreach (var key in sources.Keys.Where(k => !sourceKeys.Contains(k))) if (sources.TryRemove(key, out var source)) source.Dispose();
    }
    async Task Execute(Assignment a, RegisteredTrigger t, Occurrence occurrence, Execution execution)
    {
        var started = time.GetUtcNow(); var results = new List<ToolResult>(); string outcome = "success"; string? error = null;
        try
        {
            if (!store.Start(occurrence)) return;
            foreach (var step in t.Definition.Script.Steps)
            {
                execution.Cancel.Token.ThrowIfCancellationRequested();
                var current = store.Assignments().First(x => x.Id == a.Id); var currentTrigger = store.Triggers().First(x => x.Id == t.Id);
                if (!Allowed(current, currentTrigger, execution.Observing) || current.ControlSeq != a.ControlSeq || currentTrigger.Revision != t.Revision) throw new PolicyException("Execution authorization changed");
                if (step.Tool == "computer.reboot")
                {
                    var rebootBudget = "autonomous-reboot:" + a.Id + ":" + a.TaskRevision;
                    if (store.Get(rebootBudget) is not null) throw new PolicyException("Autonomous reboot one-use authorization exhausted; central action required");
                    store.Set(rebootBudget, occurrence.Id);
                    var envelope = await Post<SignedEnvelope>("agent/reboot-intent", new { assignment_id = a.Id, trigger_id = t.Id, occurrence_id = occurrence.Id, reason = Authorization.RequiredString(step.Parameters, "reason", 500) }, execution.Cancel.Token);
                    var snapshot = EnvelopeVerifier.Verify(envelope, identity!.SigningPublicKey, identity.RobotId, time.GetUtcNow());
                    lock (commandGate) commands.AddRange(snapshot.Commands);
                    results.Add(new(step.Tool, Wire.Element(new { status = "PREPARING", submitted = false }))); outcome = "outcome_unknown";
                }
                else results.Add(await tools.Execute(current, step, execution.Cancel.Token));
            }
            if (outcome == "success" && !execution.Observing) TaskState(a, "RUNNING", "managed execution completed");
        }
        catch (OperationCanceledException) { outcome = "error"; error = "Managed step stopped or timeout reached"; }
        catch (Exception ex) { outcome = "error"; error = ex is PolicyException ? ex.Message : "Managed tool failed: " + ex.GetType().Name; Fault(t, error, ex is not PolicyException); }
        finally
        {
            if (execution.Observing)
            {
                var observation = Observation(t)!; observation.Record(started, time.GetUtcNow(), outcome, results); SaveObservation(t, observation);
                if (observation.Failed) { outcome = "error"; error ??= "Repair observation failed"; Fault(t, error, true); }
                TaskState(a, observation.Completed ? "RUNNING" : "REPAIRING", observation.Completed ? "Repair observation passed: three valid runs over at least 30 seconds" : "Repair observation remains pending");
            }
            store.Complete(occurrence, outcome, started, time.GetUtcNow(), results, error, execution.Observing ? "repair_observation" : "normal", t.ControlSeq);
            if (execution.Observing && Observation(t)!.Completed)
                store.QueueEvent(new(StateStore.StableId("repair-completed:" + t.Id + ":" + t.Revision), a.Id, t.Id, null, "repair_completed",
                    Wire.Element(new { revision = t.Revision, control_seq = t.ControlSeq, completed_at = time.GetUtcNow(), reason = "Repair verified by three successful observations over at least 30 seconds" })));
            executions.TryRemove(occurrence.Id, out _); execution.Cancel.Dispose(); executionSlots.Release();
        }
    }
    void Fault(RegisteredTrigger t, string error, bool repair)
    {
        store.Set("fault:" + t.Id + ":" + t.Revision, repair ? "repair" : "blocked");
        store.QueueEvent(new(StateStore.StableId("fault:" + t.Id + ":" + t.Revision + ":" + error), t.AssignmentId, t.Id, null, "trigger_error", Wire.Element(new { reason = error, revision = t.Revision, control_seq = t.ControlSeq })));
    }
    async Task Flush(CancellationToken token)
    {
        if (!online) return;
        foreach (var pair in store.AgentResults())
        {
            var body = JsonSerializer.Deserialize<AgentCommandResult>(pair.Value, Wire.Json)!;
            var ack = await Post<AgentResultAck>("agent/commands/" + pair.Key + "/result", body, token);
            if (ack.Accepted) store.AcknowledgeAgentResult(pair.Key);
        }
        foreach (var value in store.Outbox(100))
        {
            var response = await Post<EventAck>("agent/events", value, token);
            if (response.Accepted) store.Acknowledge(value.EventId);
        }
    }
    async Task Reboots(CancellationToken token)
    {
        RecoverLogins();
        List<RebootCommand> pending; lock (commandGate) { pending = commands.OrderBy(c => c.DeviceControlSeq).ToList(); commands = []; }
        foreach (var command in pending)
        {
            var previous = store.Operations().FirstOrDefault(o => o.Command.OperationId == command.OperationId);
            long maxSequence = long.TryParse(store.Get("device_control_seq"), out var seq) ? seq : 0;
            if (previous is not null) continue;
            if (command.DeviceControlSeq <= maxSequence) continue;
            store.Set("device_control_seq", command.DeviceControlSeq.ToString());
            var op = new RebootOperation(command, reboot.Boot.BootId, "PREPARING"); store.Operation(op); RebootEvent(op);
            if (command.DesiredState == "CANCEL") { op = op with { Status = "CANCELLED" }; }
            else if (!command.Authorized || string.IsNullOrWhiteSpace(command.AuthorizationRef) || command.RobotId != identity!.RobotId || command.MaxAttempts != 1 || command.ExpiresAt <= time.GetUtcNow() || command.ExecuteAt > time.GetUtcNow() || !online || !leases.Valid(command.ExpiresAt)) { op = op with { Status = "FAILED", Error = "Invalid, expired or offline device authorization" }; }
            else if (store.Operations().Any(o => o.Command.OperationId != command.OperationId && o.Status is "SUBMITTED" or "OUTCOME_UNKNOWN" or "VERIFYING_LOGIN")) { op = op with { Status = "FAILED", Error = "Existing device operation unresolved; no new reboot" }; }
            else if (!reboot.Probe().PrivilegePresent || !command.ForceAppsClosed && !reboot.Probe().UnattendedSupported) { op = op with { Status = "FAILED", Error = "UNATTENDED_UNSUPPORTED: nonforce reboot may require user interaction; explicit central force authorization is required" }; }
            else
            {
                maintenance = true;
                try
                {
                    var active = executions.Values.Select(e => e.Task).ToArray();
                    await Task.WhenAll(active).WaitAsync(TimeSpan.FromSeconds(60), token);
                    // Network awaits happen before acquiring the thread-affine Windows mutex.
                    await Flush(token);
                    LoginCredentials? credentials = null;
                    if (command.AutoLoginOnce)
                    {
                        var probe = autoLogin.Probe(); if (!probe.Supported) throw new PolicyException(probe.Reason!);
                        var secret = await Post<LoginSecret>("agent/reboots/" + Uri.EscapeDataString(command.OperationId) + "/login-secret", new { }, token);
                        var bytes = Convert.FromBase64String(secret.Ciphertext);
                        var key = SHA256.HashData(Encoding.UTF8.GetBytes(identity!.DeviceToken + ":reboot-login-v1"));
                        var plain = new byte[bytes.Length - 12 - 16];
                        try
                        {
                            using var aes = new AesGcm(key, 16);
                            aes.Decrypt(bytes.AsSpan(0, 12), bytes.AsSpan(12, plain.Length), bytes.AsSpan(bytes.Length - 16), plain, Encoding.UTF8.GetBytes(command.OperationId));
                            credentials = JsonSerializer.Deserialize<LoginCredentials>(plain, Wire.Json) ?? throw new PolicyException("LOGIN_SECRET_INVALID");
                        }
                        finally { CryptographicOperations.ZeroMemory(key); CryptographicOperations.ZeroMemory(plain); }
                    }
                    using var mutex = new Mutex(false, OperatingSystem.IsWindows() ? "Global\\MultiAgentRobot-Reboot" : "MultiAgentRobot-Reboot");
                    bool owned; try { owned = mutex.WaitOne(0); } catch (AbandonedMutexException) { owned = true; }
                    if (!owned) throw new PolicyException("Device maintenance mutex held");
                    try
                    {
                        if (!online || command.ExpiresAt <= time.GetUtcNow() || !leases.Valid(command.ExpiresAt)) throw new PolicyException("Device authorization expired while preparing");
                        if (credentials is not null)
                        {
                            autoLogin.Configure(command, reboot.Boot, credentials, time.GetUtcNow()); credentials = null;
                            op = op with { LoginCleanup = "PENDING" };
                        }
                        // Persist uncertain intent and flush before the irreversible system call.
                        op = op with { Status = "OUTCOME_UNKNOWN", SubmittedAt = time.GetUtcNow() }; store.Operation(op); RebootEvent(op);
                        reboot.Submit(command.Reason, command.ForceAppsClosed);
                        op = op with { Status = "SUBMITTED" };
                    }
                    finally { mutex.ReleaseMutex(); }
                }
                catch (Exception ex)
                {
                    op = op with { Status = ex is System.ComponentModel.Win32Exception || !op.SubmittedAt.HasValue ? "FAILED" : "OUTCOME_UNKNOWN", Error = ex is System.ComponentModel.Win32Exception win32 ? "System reboot API rejected the request: " + win32.NativeErrorCode : ex is PolicyException ? ex.Message : "Reboot preparation or system API failed" };
                    if (command.AutoLoginOnce)
                    {
                        try { op = op with { LoginCleanup = autoLogin.Abort(command.OperationId).Cleanup }; }
                        catch { op = op with { LoginCleanup = "FAILED", Error = "LOGIN_CLEANUP_FAILED: 临时登录清理失败，机器人将继续重试" }; }
                    }
                }
                finally { maintenance = false; }
            }
            store.Operation(op); RebootEvent(op);
            if (op.Command.AutoLoginOnce && op.LoginCleanup == "CLEARED") autoLogin.Acknowledge(op.Command.OperationId);
        }
    }
    void RecoverLogins()
    {
        using var mutex = new Mutex(false, OperatingSystem.IsWindows() ? "Global\\MultiAgentRobot-Reboot" : "MultiAgentRobot-Reboot");
        bool owned; try { owned = mutex.WaitOne(0); } catch (AbandonedMutexException) { owned = true; }
        if (!owned) return;
        try { RecoverLoginState(); } finally { mutex.ReleaseMutex(); }
    }
    void RecoverLoginState()
    {
        List<LoginRecovery> results;
        try { results = autoLogin.Recover(reboot.Boot, time.GetUtcNow()); }
        catch
        {
            foreach (var op in store.Operations().Where(o => o.Command.AutoLoginOnce && (o.Status is "PREPARING" or "SUBMITTED" or "OUTCOME_UNKNOWN" or "VERIFYING_LOGIN" || o.LoginCleanup == "FAILED")))
            {
                var failed = op with { Status = "FAILED", LoginCleanup = "FAILED", Error = "LOGIN_RECOVERY_FAILED: 无法恢复临时登录配置，需要中台处理；机器人将继续重试清理" };
                store.Operation(failed); RebootEvent(failed);
            }
            return;
        }
        foreach (var result in results)
        {
            var op = store.Operations().FirstOrDefault(o => o.Command.OperationId == result.OperationId);
            if (op is null) continue;
            var updated = op with { Status = result.Status, LoginCleanup = result.Cleanup, DesktopVerified = result.DesktopVerified, NewBootId = result.NewBootId, Error = result.Error };
            store.Operation(updated); RebootEvent(updated);
            autoLogin.Acknowledge(result.OperationId);
        }
        foreach (var op in store.Operations().Where(o => o.Command.AutoLoginOnce && o.Status == "VERIFYING_LOGIN" && !results.Any(r => r.OperationId == o.Command.OperationId)))
        {
            var failed = op with { Status = "FAILED", Error = "LOGIN_RECOVERY_MISSING: 未找到本次登录恢复证据，不能确认进入桌面", LoginCleanup = "UNKNOWN" };
            store.Operation(failed); RebootEvent(failed);
        }
    }
    void RebootEvent(RebootOperation op) => store.QueueEvent(new(StateStore.StableId("reboot:" + op.Command.OperationId + ":" + op.Status + (op.Command.AutoLoginOnce ? ":" + op.LoginCleanup : "")), null, null, null, "reboot_state", Wire.Element(new { operation_id = op.Command.OperationId, device_control_seq = op.Command.DeviceControlSeq, status = op.Status, original_boot_id = op.OriginalBootId, new_boot_id = op.NewBootId, error = op.Error, submitted_at = op.SubmittedAt, login_cleanup = op.LoginCleanup, desktop_verified = op.DesktopVerified })));
    async Task AgentTurns(CancellationToken token)
    {
        List<AgentCommand> pending; lock (commandGate) { pending = agentCommands; agentCommands = []; }
        foreach (var command in pending)
        {
            if (!online || maintenance || revoked || command.RobotId != identity!.RobotId || command.ExpiresAt <= time.GetUtcNow() || !leases.Valid(command.ExpiresAt) || command.Step.Tool == "computer.reboot" || !command.AuthorizationRef.StartsWith(command.RunId + ":", StringComparison.Ordinal)) continue;
            if (!executionSlots.Wait(0)) continue;
            try
            {
                var key = "agent-started:" + command.Id;
                if (store.Get(key) is not null) continue;
                var assignment = new Assignment { Id = command.RunId, RobotId = command.RobotId, AllowedTools = command.AllowedTools, AllowedPaths = command.AllowedPaths, LeaseUntil = command.ExpiresAt, DesiredState = "RUNNING" };
                try { Authorization.Validate(assignment, new() { Script = new(1, [command.Step]) }); }
                catch (PolicyException ex)
                {
                    // Persist a rejection without claiming or executing an invalid signed step.
                    store.Set(key, time.GetUtcNow().ToString("O"));
                    store.Set("agent-result:" + command.Id, JsonSerializer.Serialize(new AgentCommandResult("error", Wire.Element(new { }), ex.Message, "validation"), Wire.Json));
                    continue;
                }
                var claim = await Post<AgentClaim>("agent/commands/" + command.Id + "/claim", new { }, token);
                if (!claim.Authorized) continue;
                store.Set(key, time.GetUtcNow().ToString("O"));
                using var budget = CancellationTokenSource.CreateLinkedTokenSource(token, lifetime.Token);
                budget.CancelAfter(TimeSpan.FromSeconds(Math.Min(60, Math.Max(1, (command.ExpiresAt - time.GetUtcNow()).TotalSeconds))));
                AgentCommandResult result;
                try
                {
                    var value = await tools.Execute(assignment, command.Step, budget.Token);
                    result = new("success", value.Data);
                }
                catch (Exception ex) { result = new("error", Wire.Element(new { }), ex is PolicyException ? ex.Message : "Managed tool failed: " + ex.GetType().Name); }
                store.Set("agent-result:" + command.Id, JsonSerializer.Serialize(result, Wire.Json));
            }
            catch (CentralException ex) when (ex.Status is 403 or 404 or 409) { /* Central policy invalidated this proposal. */ }
            finally { executionSlots.Release(); }
        }
    }
    public async Task Once(CancellationToken token)
    {
        RecoverLogins();
        await Heartbeat(token); await AgentTurns(token);
        await Task.WhenAll(store.Assignments().Select(a => Plan(a, token)));
        await Tick(token); await Task.WhenAll(executions.Values.Select(e => e.Task)); await Reboots(token); await Flush(token);
    }
    public async Task Run(CancellationToken token)
    {
        RecoverLogins();
        using var linked = CancellationTokenSource.CreateLinkedTokenSource(token, lifetime.Token);
        async Task ControlLoop()
        {
            while (!linked.IsCancellationRequested)
            {
                try { await Heartbeat(linked.Token); await AgentTurns(linked.Token); await Reboots(linked.Token); } catch (Exception ex) when (ex is CentralException or HttpRequestException or PolicyException or TaskCanceledException) { online = false; }
                await Task.Delay(TimeSpan.FromSeconds(config.HeartbeatSeconds), linked.Token);
            }
        }
        async Task PlanningLoop()
        {
            while (!linked.IsCancellationRequested) { await Task.WhenAll(store.Assignments().Select(a => Plan(a, linked.Token))); await Task.Delay(TimeSpan.FromSeconds(2), linked.Token); }
        }
        async Task SchedulerLoop()
        {
            while (!linked.IsCancellationRequested) { await Tick(linked.Token); await Task.Delay(TimeSpan.FromSeconds(1), linked.Token); }
        }
        async Task UploadLoop()
        {
            while (!linked.IsCancellationRequested) { try { await Flush(linked.Token); } catch (Exception ex) when (ex is CentralException or HttpRequestException or TaskCanceledException) { online = false; } await Task.Delay(TimeSpan.FromSeconds(2), linked.Token); }
        }
        async Task Supervise(Func<Task> loop)
        {
            try { await loop(); }
            catch { linked.Cancel(); throw; }
        }
        await Task.WhenAll(Supervise(ControlLoop), Supervise(PlanningLoop), Supervise(SchedulerLoop), Supervise(UploadLoop));
    }
    public async ValueTask DisposeAsync()
    {
        lifetime.Cancel(); foreach (var execution in executions.Values) execution.Cancel.Cancel();
        try { await Task.WhenAll(executions.Values.Select(e => e.Task)).WaitAsync(TimeSpan.FromSeconds(65)); } catch (OperationCanceledException) { }
        foreach (var source in sources.Values) source.Dispose(); lifetime.Dispose();
    }
    sealed class Execution(string assignment, string trigger, long control, int revision, CancellationTokenSource cancel, bool observing)
    {
        public string AssignmentId { get; } = assignment; public string TriggerId { get; } = trigger; public long ControlSeq { get; } = control; public int Revision { get; } = revision; public CancellationTokenSource Cancel { get; } = cancel; public Task Task { get; set; } = Task.CompletedTask; public bool Observing { get; } = observing;
    }
}
public sealed class CentralException(int status) : Exception("Central HTTP " + status) { public int Status { get; } = status; }
public sealed record EnrollmentResponse(string RobotId, string DeviceToken, string SigningPublicKey, int ProtocolVersion);
public sealed record PlanResponse(ManagedPlan Plan, bool ModelUsed, string Reason);
public sealed record ManagedPlan(List<TriggerDefinition> Triggers);
public sealed record RegisterResponse(string TriggerId, int Revision, TriggerDefinition Definition, string DesiredState, long ControlSeq);
public sealed record EventAck(bool Accepted, bool Duplicate);
sealed class FileEventSource : IDisposable
{
    readonly FileSystemWatcher watcher; readonly ConcurrentQueue<TriggerSignal> events = new(); readonly ConcurrentDictionary<string, DateTimeOffset> recent = new();
    readonly string root; readonly List<string> authorizedRoots;
    public volatile bool Overflowed;
    public FileEventSource(string path, string filter, IEnumerable<string> roots)
    {
        authorizedRoots = roots.ToList(); root = PathPolicy.Resolve(path, authorizedRoots, true);
        watcher = new(root, filter) { IncludeSubdirectories = false, InternalBufferSize = 8192, NotifyFilter = NotifyFilters.FileName | NotifyFilters.LastWrite | NotifyFilters.Size };
        void Event(object sender, FileSystemEventArgs e)
        {
            try
            {
                if (e.ChangeType == WatcherChangeTypes.Deleted)
                {
                    var parent = PathPolicy.Resolve(System.IO.Path.GetDirectoryName(e.FullPath)!, authorizedRoots, true);
                    if (!parent.Equals(root, StringComparison.OrdinalIgnoreCase)) throw new PolicyException("Deleted file parent outside watcher authorization");
                }
                else PathPolicy.Resolve(e.FullPath, authorizedRoots, Directory.Exists(e.FullPath));
                var now = DateTimeOffset.UtcNow;
                var identity = e.ChangeType + ":" + e.FullPath;
                if (recent.TryGetValue(identity, out var last) && now - last < TimeSpan.FromSeconds(1)) return;
                recent[identity] = now;
                if (events.Count >= 256) { Overflowed = true; return; }
                events.Enqueue(new(EventKey: StateStore.StableId(identity + ":" + now.ToUnixTimeSeconds()), EventAt: now));
                foreach (var key in recent.Where(k => now - k.Value > TimeSpan.FromMinutes(1)).Select(k => k.Key)) recent.TryRemove(key, out _);
                if (recent.Count > 512) { recent.Clear(); Overflowed = true; }
            }
            catch { Overflowed = true; }
        }
        watcher.Created += Event; watcher.Changed += Event; watcher.Renamed += (sender, e) => Event(sender, e); watcher.Deleted += Event;
        watcher.Error += (_, _) => Overflowed = true; watcher.EnableRaisingEvents = true;
    }
    public TriggerSignal Take() => events.TryDequeue(out var signal) ? signal : new();
    public int Reconcile()
    {
        PathPolicy.Resolve(root, authorizedRoots, true); int count = 0;
        foreach (var path in Directory.EnumerateFileSystemEntries(root).Take(500))
            if ((File.GetAttributes(path) & FileAttributes.ReparsePoint) == 0) count++;
        while (events.TryDequeue(out _)) { }
        Overflowed = false; return count;
    }
    public void Dispose() => watcher.Dispose();
}
