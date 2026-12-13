using System.Net;
using System.Security.Cryptography;
using System.Text.Json;
using ManagedRobot;
using Xunit;
namespace Robot.Tests;
public class RuntimeTests
{
    [Fact] public void HeartbeatRetainsActiveRulesAndDrainsOldStopReceiptsWithinWireLimit()
    {
        var rules = Enumerable.Range(0, 600).Select(i => new RegisteredTrigger { Id = $"old-{i}", DesiredState = "DISABLED" })
            .Append(new() { Id = "live", DesiredState = "ENABLED" }).ToList();
        var first = RobotRuntime.SelectReportRules(rules, []);
        Assert.Equal(512, first.Length);
        Assert.Equal("live", first[0].Id);
        var sent = first.Skip(1).Select(t => $"{t.Id}:{t.Revision}:{t.ControlSeq}").ToHashSet();
        var next = RobotRuntime.SelectReportRules(rules, sent);
        Assert.Equal(90, next.Length);
        Assert.Equal(600, first.Concat(next).Where(t => t.Id != "live").Select(t => t.Id).Distinct().Count());
    }
    [Fact] public async Task RejectedWindowsRebootReportsFailureRatherThanUncertainSubmission()
    {
        using var temp = new TempDirectory(); using var central = new TestCentral { Command = Reboot() }; using var store = new StateStore(temp.Path); using var client = new HttpClient(central);
        await using var runtime = new RobotRuntime(new() { CentralUrl = "http://127.0.0.1:9999", AllowLoopbackHttp = true, StateDirectory = temp.Path, EnrollmentToken = "bootstrap" }, store, new ReadOnlyFakeTools(), new RejectedReboot(), client);
        await runtime.Once(CancellationToken.None);
        Assert.Equal("FAILED", Assert.Single(store.Operations()).Status);
        Assert.Contains("5", Assert.Single(store.Operations()).Error);
    }
    [Fact] public async Task ExplicitSignedForceRebootWorksWithLoggedInSessionAndIsNotReplayed()
    {
        using var temp = new TempDirectory();
        var node = JsonSerializer.SerializeToNode(Reboot(), Wire.Json)!;
        node["force_apps_closed"] = true;
        var command = node.Deserialize<RebootCommand>(Wire.Json)!;
        using var central = new TestCentral { Command = command, AssignmentPlanMode = "command", TemplateName = "reboot", Tools = ["computer.reboot"] };
        using var store = new StateStore(temp.Path); using var client = new HttpClient(central); var system = new ForceRecordingReboot();
        var config = new RobotConfig { CentralUrl = "http://127.0.0.1:9999", AllowLoopbackHttp = true, StateDirectory = temp.Path, EnrollmentToken = "bootstrap" };
        await using (var runtime = new RobotRuntime(config, store, new ReadOnlyFakeTools(), system, client)) await runtime.Once(CancellationToken.None);
        Assert.Equal("SUBMITTED", Assert.Single(store.Operations()).Status);
        Assert.Equal(1, system.Submissions);
        Assert.Null(central.Registered);
        Assert.DoesNotContain(central.Events, e => e.GetProperty("type").GetString() == "task_state" && e.GetProperty("data").GetProperty("status").GetString() == "FAILED");
        await using (var runtime = new RobotRuntime(config, store, new ReadOnlyFakeTools(), system, client)) await runtime.Once(CancellationToken.None);
        Assert.Equal(1, system.Submissions);
    }
    [Fact] public async Task FreshCpuRecoveryPersistsRearmAndSendsOneRecoveryEvent()
    {
        using var temp = new TempDirectory(); var clock = new FakeTime(DateTimeOffset.UtcNow);
        var definition = new TriggerDefinition { Name = "CPU condition", Type = "condition", Metric = "cpu", Threshold = 80, RecoveryThreshold = 60, Script = new(1, [new("cpu.sample", Wire.Element(new { window_seconds = 1 }))]) };
        using var central = new TestCentral { PresetDefinition = definition, Clock = clock }; using var store = new StateStore(temp.Path); using var client = new HttpClient(central);
        var triggerId = StateStore.StableId("trigger:a:1:0"); store.SaveCheckpoint(triggerId, new() { Armed = false, LastFireAt = clock.GetUtcNow().AddSeconds(-30) });
        var config = new RobotConfig { CentralUrl = "http://127.0.0.1:9999", AllowLoopbackHttp = true, StateDirectory = temp.Path, EnrollmentToken = "bootstrap" };
        for (int i = 0; i < 2; i++) { await using var runtime = new RobotRuntime(config, store, new ObservationTools(clock), new FakeReboot(), client, clock); await runtime.Once(CancellationToken.None); }
        var recovered = Assert.Single(central.Events, e => e.GetProperty("type").GetString() == "trigger_recovered");
        Assert.True(store.Checkpoint(triggerId).Armed); Assert.Equal(25, recovered.GetProperty("data").GetProperty("value").GetDouble());
        Assert.Equal(1, recovered.GetProperty("data").GetProperty("revision").GetInt32());
        Assert.Equal(1, recovered.GetProperty("data").GetProperty("control_seq").GetInt64());
        Assert.Equal(recovered.GetProperty("data").GetProperty("collected_at").GetDateTimeOffset(), recovered.GetProperty("data").GetProperty("cpu").GetProperty("collected_at").GetDateTimeOffset());
    }
    [Fact] public async Task StoppedServiceRecoveryReportsOnceWithoutRunningAnUntriggeredAction()
    {
        using var temp = new TempDirectory(); var clock = new FakeTime(DateTimeOffset.UtcNow);
        var definition = new TriggerDefinition { Name = "Service monitor", Type = "service_state", ServiceName = "Spooler", TargetStatus = "stopped", Script = new(1, [new("service.status", Wire.Element(new { service_name = "Spooler" }))]) };
        using var central = new TestCentral { PresetDefinition = definition, Clock = clock, Tools = ["service.status"] }; using var store = new StateStore(temp.Path); using var client = new HttpClient(central);
        var triggerId = StateStore.StableId("trigger:a:1:0"); store.SaveCheckpoint(triggerId, new() { LastServiceStatus = "Stopped" });
        var config = new RobotConfig { CentralUrl = "http://127.0.0.1:9999", AllowLoopbackHttp = true, StateDirectory = temp.Path, EnrollmentToken = "bootstrap" };
        for (int i = 0; i < 2; i++) { await using var runtime = new RobotRuntime(config, store, new ReadOnlyFakeTools(), new FakeReboot(), client, clock); await runtime.Once(CancellationToken.None); }
        var recovered = Assert.Single(central.Events, e => e.GetProperty("type").GetString() == "trigger_recovered");
        Assert.Equal("Spooler", recovered.GetProperty("data").GetProperty("service_name").GetString());
        Assert.Equal("Running", recovered.GetProperty("data").GetProperty("status").GetString());
        Assert.Equal("Running", store.Checkpoint(triggerId).LastServiceStatus);
        Assert.Empty(central.Results);
    }
    [Fact] public async Task SignedRepairRunsOnlyObservationUntilThreeWindowsAndThirtySecondsPass()
    {
        using var temp = new TempDirectory(); var clock = new FakeTime(DateTimeOffset.UtcNow);
        var definition = new TriggerDefinition { Name = "CPU repair", Script = new(1, [new("cpu.sample", Wire.Element(new { window_seconds = 1 }))]) };
        using var central = new TestCentral { PresetDefinition = definition, Clock = clock }; using var store = new StateStore(temp.Path); using var client = new HttpClient(central);
        var triggerId = StateStore.StableId("trigger:a:1:0"); store.Set("observation:" + triggerId + ":1", JsonSerializer.Serialize(new RepairObservation(), Wire.Json));
        var config = new RobotConfig { CentralUrl = "http://127.0.0.1:9999", AllowLoopbackHttp = true, StateDirectory = temp.Path, EnrollmentToken = "bootstrap" };
        for (int i = 0; i < 3; i++)
        {
            if (i > 0) clock.Advance(TimeSpan.FromSeconds(15));
            await using var runtime = new RobotRuntime(config, store, new ObservationTools(clock), new FakeReboot(), client, clock); await runtime.Once(CancellationToken.None);
        }
        Assert.Equal(3, central.Results.Count);
        Assert.All(central.Results, r => Assert.Equal("repair_observation", r.GetProperty("data").GetProperty("execution_phase").GetString()));
        Assert.All(central.Events.Where(e => e.GetProperty("type").GetString() == "trigger_fired"), e => { Assert.Equal("repair_observation", e.GetProperty("data").GetProperty("execution_phase").GetString()); Assert.True(e.GetProperty("data").GetProperty("fired_at").GetDateTimeOffset() <= clock.GetUtcNow()); });
        Assert.Null(store.LatestResult("a"));
        await using (var runtime = new RobotRuntime(config, store, new ObservationTools(clock), new FakeReboot(), client, clock)) await runtime.Once(CancellationToken.None);
        Assert.Equal("normal", central.Results.Last().GetProperty("data").GetProperty("execution_phase").GetString());
        Assert.NotNull(store.LatestResult("a"));
    }
    [Fact] public async Task AutonomousRebootBudgetDoesNotResetAfterServiceRestart()
    {
        using var temp = new TempDirectory();
        var definition = new TriggerDefinition { Name = "mock one-use reboot", Script = new(1, [new("computer.reboot", Wire.Element(new { reason = "mock only" }))]) };
        using var central = new TestCentral { PresetDefinition = definition, Tools = ["computer.reboot"] }; using var store = new StateStore(temp.Path); using var client = new HttpClient(central); var system = new RecordingReboot(false); var clock = new FakeTime(DateTimeOffset.UtcNow);
        var config = new RobotConfig { CentralUrl = "http://127.0.0.1:9999", AllowLoopbackHttp = true, StateDirectory = temp.Path, EnrollmentToken = "bootstrap" };
        await using (var runtime = new RobotRuntime(config, store, new ReadOnlyFakeTools(), system, client, clock)) await runtime.Once(CancellationToken.None);
        clock.Advance(TimeSpan.FromSeconds(6));
        await using (var runtime = new RobotRuntime(config, store, new ReadOnlyFakeTools(), system, client, clock)) await runtime.Once(CancellationToken.None);
        Assert.Equal(1, central.RebootIntents);
    }
    [Fact] public async Task UnexpectedControlLoopFaultStopsTheBackgroundService()
    {
        using var temp = new TempDirectory(); using var central = new TestCentral { MalformedEnrollment = true }; using var store = new StateStore(temp.Path); using var client = new HttpClient(central);
        await using var runtime = new RobotRuntime(new() { CentralUrl = "http://127.0.0.1:9999", AllowLoopbackHttp = true, StateDirectory = temp.Path, EnrollmentToken = "bootstrap" }, store, new ReadOnlyFakeTools(), new FakeReboot(), client);
        await Assert.ThrowsAsync<JsonException>(() => runtime.Run(CancellationToken.None).WaitAsync(TimeSpan.FromSeconds(2)));
    }
    [Fact] public async Task UnsupportedUnattendedRebootIsFailureBeforeSystemSubmission()
    {
        using var temp = new TempDirectory(); using var central = new TestCentral { Command = Reboot() }; using var store = new StateStore(temp.Path); using var client = new HttpClient(central);
        await using var runtime = new RobotRuntime(new() { CentralUrl = "http://127.0.0.1:9999", AllowLoopbackHttp = true, StateDirectory = temp.Path, EnrollmentToken = "bootstrap" }, store, new ReadOnlyFakeTools(), new RecordingReboot(false), client);
        await runtime.Once(CancellationToken.None);
        Assert.Equal("FAILED", Assert.Single(store.Operations()).Status);
    }
    [Fact] public async Task RebootIntentSurvivesServiceRecoveryAndSameOperationIsNotSubmittedAgain()
    {
        using var temp = new TempDirectory(); using var central = new TestCentral { Command = Reboot() }; using var store = new StateStore(temp.Path); using var client = new HttpClient(central); var system = new RecordingReboot(true);
        var config = new RobotConfig { CentralUrl = "http://127.0.0.1:9999", AllowLoopbackHttp = true, StateDirectory = temp.Path, EnrollmentToken = "bootstrap" };
        await using (var runtime = new RobotRuntime(config, store, new ReadOnlyFakeTools(), system, client)) await runtime.Once(CancellationToken.None);
        Assert.Equal("SUBMITTED", Assert.Single(store.Operations()).Status);
        await using (var runtime = new RobotRuntime(config, store, new ReadOnlyFakeTools(), system, client)) await runtime.Once(CancellationToken.None);
        Assert.Equal("OUTCOME_UNKNOWN", Assert.Single(store.Operations()).Status);
        Assert.Equal(1, system.Submissions);
    }
    static RebootCommand Reboot() => new() { OperationId = "op", RobotId = "r", Authorized = true, AuthorizationRef = "human-approved", DeviceControlSeq = 1, ExecuteAt = DateTimeOffset.UtcNow.AddSeconds(-1), ExpiresAt = DateTimeOffset.UtcNow.AddMinutes(1), DesiredState = "EXECUTE", Reason = "mock test only" };
    [Fact] public async Task WindowsCpuAndProcessSampleAreRealBoundedReadOnlyData()
    {
        var tools = new WindowsTools("test-boot");
        var cpu = await tools.SampleCpu(.1, CancellationToken.None);
        Assert.InRange(cpu.Value, 0, 100); Assert.True(cpu.WindowSeconds >= .09); Assert.Equal("%", cpu.Unit);
        var result = await tools.Execute(new() { AllowedTools = ["process.list"] }, new("process.list", Wire.Element(new { limit = 5 })), CancellationToken.None);
        Assert.InRange(result.Data.GetProperty("processes").GetArrayLength(), 1, 5);
    }
    [Fact] public async Task ServiceStatusWithoutNameReturnsBoundedRealServiceList()
    {
        var result = await new WindowsTools("boot").Execute(new() { AllowedTools = ["service.status"] }, new("service.status", Wire.Element(new { })), CancellationToken.None);
        Assert.InRange(result.Data.GetProperty("services").GetArrayLength(), 1, 500);
    }
    [Fact] public async Task LogReadCannotEscapeAuthorizedPathAndOutputIsBounded()
    {
        using var temp = new TempDirectory(); var log = System.IO.Path.Combine(temp.Path, "sample.log");
        await File.WriteAllTextAsync(log, "first\nsecond\nthird\n");
        var tools = new WindowsTools("boot"); var a = new Assignment { AllowedTools = ["log.tail"], AllowedPaths = [temp.Path] };
        var result = await tools.Execute(a, new("log.tail", Wire.Element(new { path = log, lines = 2 })), CancellationToken.None);
        Assert.Equal(new[] { "second", "third" }, result.Data.GetProperty("lines").EnumerateArray().Select(e => e.GetString()));
        await Assert.ThrowsAsync<PolicyException>(() => tools.Execute(a with { AllowedPaths = [] }, new("log.tail", Wire.Element(new { path = log })), CancellationToken.None));
    }
    [Fact] public async Task RegistrationWaitsForSignedHeartbeatBeforeExecutingAndIdentityPersists()
    {
        using var temp = new TempDirectory(); using var central = new TestCentral(); using var store = new StateStore(temp.Path);
        var config = new RobotConfig { CentralUrl = "http://127.0.0.1:9999", AllowLoopbackHttp = true, EnrollmentToken = "bootstrap", StateDirectory = temp.Path };
        using var client = new HttpClient(central);
        await using (var runtime = new RobotRuntime(config, store, new ReadOnlyFakeTools(), new FakeReboot(), client)) await runtime.Once(CancellationToken.None);
        Assert.Empty(central.Results);
        await using (var runtime = new RobotRuntime(config, store, new ReadOnlyFakeTools(), new FakeReboot(), client)) await runtime.Once(CancellationToken.None);
        Assert.Single(central.Results);
        Assert.Equal(1, central.Enrollments);
    }
    [Fact] public async Task NonLoopbackCleartextConfigurationRejectedBeforeSendingToken()
    {
        using var temp = new TempDirectory(); using var store = new StateStore(temp.Path); using var client = new HttpClient(new TestCentral());
        var config = new RobotConfig { CentralUrl = "http://example.com", AllowLoopbackHttp = true, StateDirectory = temp.Path };
        await Assert.ThrowsAsync<PolicyException>(async () => { await using var runtime = new RobotRuntime(config, store, new ReadOnlyFakeTools(), new FakeReboot(), client); await runtime.Once(CancellationToken.None); });
    }
    [Theory] [InlineData("file", "file.inventory", "limit")] [InlineData("log", "log.tail", "lines")]
    public async Task LocalTemplatesSerializeTheSameManagedParametersAsCentral(string template, string tool, string field)
    {
        using var temp = new TempDirectory(); await File.WriteAllTextAsync(System.IO.Path.Combine(temp.Path, "sample.log"), "sample\n");
        using var central = new TestCentral { TemplateName = template, Tools = [tool], Paths = [temp.Path] }; using var store = new StateStore(temp.Path); using var client = new HttpClient(central);
        await using var runtime = new RobotRuntime(new() { CentralUrl = "http://127.0.0.1:9999", AllowLoopbackHttp = true, StateDirectory = temp.Path, EnrollmentToken = "bootstrap" }, store, new ReadOnlyFakeTools(), new FakeReboot(), client);
        await runtime.Once(CancellationToken.None);
        Assert.Equal(100, central.Registered!.Script.Steps[0].Parameters.GetProperty(field).GetInt32());
    }
}
public sealed class TestCentral : HttpMessageHandler
{
    readonly RSA rsa = RSA.Create(2048); TriggerDefinition? registered;
    public int Enrollments { get; private set; }
    public List<JsonElement> Results { get; } = [];
    public List<JsonElement> Events { get; } = [];
    public string TemplateName { get; init; } = "cpu";
    public string AssignmentPlanMode { get; init; } = "template";
    public List<string> Tools { get; init; } = ["cpu.sample"];
    public List<string> Paths { get; init; } = [];
    public TriggerDefinition? Registered => registered;
    public RebootCommand? Command { get; init; }
    public LoginCredentials? Login { get; init; }
    public int LoginClaims { get; private set; }
    public List<AgentCommand>? AgentCommands { get; init; }
    public int AgentClaims { get; private set; }
    public List<JsonElement> AgentResults { get; } = [];
    public bool FailFirstAgentUpload { get; init; }
    int agentUploads;
    public bool MalformedEnrollment { get; init; }
    public TriggerDefinition? PresetDefinition { get; init; }
    public int RebootIntents { get; private set; }
    public TimeProvider Clock { get; init; } = TimeProvider.System;
    protected override async Task<HttpResponseMessage> SendAsync(HttpRequestMessage request, CancellationToken cancellationToken)
    {
        var json = JsonDocument.Parse(await request.Content!.ReadAsStringAsync(cancellationToken)).RootElement;
        object response;
        switch (request.RequestUri!.AbsolutePath)
        {
            case "/agent/enroll": Enrollments++; response = new { robot_id = "r", device_token = "device", signing_public_key = rsa.ExportSubjectPublicKeyInfoPem(), protocol_version = MalformedEnrollment ? (object)"invalid" : 1 }; break;
            case "/agent/heartbeat":
                var now = Clock.GetUtcNow();
                var a = new Assignment { Id = "a", TaskId = "task", DesiredState = "RUNNING", LeaseUntil = now.AddMinutes(5), ControlSeq = 1, Template = TemplateName, PlanMode = AssignmentPlanMode, AllowedTools = Tools, AllowedPaths = Paths };
                var active = registered ?? PresetDefinition;
                var snapshot = new Snapshot("r", now, now.AddMinutes(1), [a], active is null ? [] : [new() { Id = StateStore.StableId("trigger:a:1:0"), AssignmentId = "a", TaskId = "task", RobotId = "r", Definition = active, DesiredState = "ENABLED", ControlSeq = 1 }], Command is null ? [] : [Command], AgentCommands);
                var bytes = JsonSerializer.SerializeToUtf8Bytes(snapshot, Wire.Json); response = new SignedEnvelope(Convert.ToBase64String(bytes), Convert.ToBase64String(rsa.SignData(bytes, HashAlgorithmName.SHA256, RSASignaturePadding.Pkcs1)), "key"); break;
            case "/agent/reboot-intent":
                RebootIntents++; var intentTime = DateTimeOffset.UtcNow;
                var intent = new Snapshot("r", intentTime, intentTime.AddMinutes(1), [], [], [new() { OperationId = "mock-intent-" + RebootIntents, RobotId = "r", Authorized = true, AuthorizationRef = "a:1", DeviceControlSeq = RebootIntents, ExecuteAt = intentTime, ExpiresAt = intentTime.AddMinutes(1), DesiredState = "EXECUTE", Reason = "mock only" }]);
                var intentBytes = JsonSerializer.SerializeToUtf8Bytes(intent, Wire.Json); response = new SignedEnvelope(Convert.ToBase64String(intentBytes), Convert.ToBase64String(rsa.SignData(intentBytes, HashAlgorithmName.SHA256, RSASignaturePadding.Pkcs1)), "key"); break;
            case "/agent/triggers/register": registered = json.GetProperty("definition").Deserialize<TriggerDefinition>(Wire.Json); response = new { trigger_id = json.GetProperty("trigger_id").GetString(), revision = 1, definition = registered, desired_state = "ENABLED", control_seq = 1 }; break;
            case "/agent/events": Events.Add(json.Clone()); if (json.GetProperty("type").GetString() == "execution_result") Results.Add(json.Clone()); response = new { accepted = true, duplicate = false }; break;
            case "/agent/reboots/op/login-secret":
                LoginClaims++;
                var nonce = RandomNumberGenerator.GetBytes(12); var plain = JsonSerializer.SerializeToUtf8Bytes(Login!, Wire.Json);
                var ciphertext = new byte[plain.Length]; var tag = new byte[16];
                using (var aes = new AesGcm(SHA256.HashData(System.Text.Encoding.UTF8.GetBytes("device:reboot-login-v1")), 16)) aes.Encrypt(nonce, plain, ciphertext, tag, System.Text.Encoding.UTF8.GetBytes("op"));
                response = new LoginSecret(Convert.ToBase64String(nonce.Concat(ciphertext).Concat(tag).ToArray())); break;
            case "/agent/commands/agent-step/claim": AgentClaims++; response = new { authorized = AgentClaims == 1 }; break;
            case "/agent/commands/agent-step/result":
                if (FailFirstAgentUpload && agentUploads++ == 0) return new(HttpStatusCode.ServiceUnavailable);
                AgentResults.Add(json.Clone()); response = new { accepted = true, duplicate = false }; break;
            default: throw new InvalidOperationException("Unexpected endpoint " + request.RequestUri);
        }
        if (request.RequestUri.AbsolutePath != "/agent/enroll") Assert.Equal("Bearer device", request.Headers.Authorization?.ToString());
        return new(HttpStatusCode.OK) { Content = new StringContent(JsonSerializer.Serialize(response, Wire.Json), System.Text.Encoding.UTF8, "application/json") };
    }
    protected override void Dispose(bool disposing) { rsa.Dispose(); base.Dispose(disposing); }
}
public sealed class ReadOnlyFakeTools : IManagedTools
{
    public Task<CpuSample> SampleCpu(double windowSeconds, CancellationToken cancellationToken) => Task.FromResult(new CpuSample(12.5, "%", DateTimeOffset.UtcNow, windowSeconds, "boot"));
    public async Task<ToolResult> Execute(Assignment assignment, ToolStep step, CancellationToken cancellationToken) => new(step.Tool, Wire.Element(await SampleCpu(1, cancellationToken)));
    public string ServiceStatus(string serviceName) => "Running";
}
public sealed class FakeReboot : IRebootSystem
{
    public BootEvidence Boot { get; } = new("boot", DateTimeOffset.UtcNow.AddHours(-2), 12, true, "mock Windows event12");
    public RebootCapability Probe() => new(true, true, "mock");
    public void Submit(string reason, bool forceAppsClosed = false) => throw new InvalidOperationException("Real reboot forbidden in tests");
}
public sealed class RecordingReboot(bool supported) : IRebootSystem
{
    public BootEvidence Boot { get; } = new("boot", DateTimeOffset.UtcNow.AddHours(-2), 12, true, "mock only");
    public int Submissions { get; private set; }
    public RebootCapability Probe() => new(true, supported, supported ? "mock supported" : "UNATTENDED_UNSUPPORTED");
    public void Submit(string reason, bool forceAppsClosed = false) { if (!supported) throw new PolicyException("UNATTENDED_UNSUPPORTED"); Submissions++; }
}
public sealed class ForceRecordingReboot : IRebootSystem
{
    public BootEvidence Boot { get; } = new("boot", DateTimeOffset.UtcNow.AddHours(-2), 12, true, "mock only");
    public int Submissions { get; private set; }
    public RebootCapability Probe() => new(true, false, "mock logged-in session");
    public void Submit(string reason, bool forceAppsClosed = false) { if (!forceAppsClosed) throw new PolicyException("No unapproved force permitted"); Submissions++; }
}
public sealed class RejectedReboot : IRebootSystem
{
    public BootEvidence Boot { get; } = new("boot", DateTimeOffset.UtcNow.AddHours(-2), 12, true, "mock only");
    public RebootCapability Probe() => new(true, true, "mock only");
    public void Submit(string reason, bool forceAppsClosed = false) => throw new System.ComponentModel.Win32Exception(5);
}
public sealed class ObservationTools(FakeTime clock) : IManagedTools
{
    public Task<CpuSample> SampleCpu(double seconds, CancellationToken token) { clock.Advance(TimeSpan.FromSeconds(seconds)); return Task.FromResult(new CpuSample(25, "%", clock.GetUtcNow(), seconds, "boot")); }
    public async Task<ToolResult> Execute(Assignment a, ToolStep step, CancellationToken token) => new(step.Tool, Wire.Element(await SampleCpu(1, token)));
    public string ServiceStatus(string name) => "Running";
}
