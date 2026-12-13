using System.Text.Json;
using ManagedRobot;
using Xunit;

namespace Robot.Tests;

public class AgentTurnTests
{
    static AgentCommand Command(string tool = "cpu.sample") => new("agent-step", "run", "r", new(tool, Wire.Element(new { })), ["cpu.sample"], [], "run:1", DateTimeOffset.UtcNow.AddMinutes(1));
    static RobotConfig Config(string path) => new() { CentralUrl = "http://127.0.0.1:9999", AllowLoopbackHttp = true, StateDirectory = path, EnrollmentToken = "bootstrap" };

    [Fact]
    public async Task SignedAgentCommandUsesCentralClaimAndDoesNotExecuteAfterUploadRetry()
    {
        using var temp = new TempDirectory();
        using var central = new TestCentral { AssignmentPlanMode = "command", AgentCommands = [Command()], FailFirstAgentUpload = true };
        using var store = new StateStore(temp.Path); using var client = new HttpClient(central);
        var tools = new CountingTools();
        await using (var runtime = new RobotRuntime(Config(temp.Path), store, tools, new FakeReboot(), client))
            await Assert.ThrowsAsync<CentralException>(() => runtime.Once(CancellationToken.None));
        Assert.Single(store.AgentResults()); Assert.Equal(1, tools.Calls);
        await using (var runtime = new RobotRuntime(Config(temp.Path), store, tools, new FakeReboot(), client))
            await runtime.Once(CancellationToken.None);
        Assert.Empty(store.AgentResults()); Assert.Equal(1, tools.Calls); Assert.Equal(1, central.AgentClaims);
        Assert.Equal("success", Assert.Single(central.AgentResults).GetProperty("outcome").GetString());
    }

    [Fact]
    public async Task AgentCommandCannotExpandSignedToolGrant()
    {
        using var temp = new TempDirectory();
        using var central = new TestCentral { AssignmentPlanMode = "command", AgentCommands = [Command("process.list")] };
        using var store = new StateStore(temp.Path); using var client = new HttpClient(central); var tools = new CountingTools();
        await using var runtime = new RobotRuntime(Config(temp.Path), store, tools, new FakeReboot(), client);
        await runtime.Once(CancellationToken.None);
        Assert.Equal(0, tools.Calls); Assert.Equal(0, central.AgentClaims);
        var result = Assert.Single(central.AgentResults);
        Assert.Equal("error", result.GetProperty("outcome").GetString());
        Assert.Equal("validation", result.GetProperty("failure_stage").GetString());
        Assert.Contains("Tool outside parent authorization", result.GetProperty("error").GetString());
    }

    [Theory]
    [InlineData("")]
    [InlineData("   ")]
    public async Task EmptyProcessNameReturnsRealUnfilteredProcesses(string name)
    {
        var result = await new WindowsTools("test-boot").Execute(new() { AllowedTools = ["process.list"] },
            new("process.list", Wire.Element(new { limit = 5, name })), CancellationToken.None);
        Assert.InRange(result.Data.GetProperty("processes").GetArrayLength(), 1, 5);
        Assert.Contains(result.Data.GetProperty("processes").EnumerateArray(), p => p.TryGetProperty("name", out var value) && !string.IsNullOrWhiteSpace(value.GetString()));
    }

    [Fact]
    public async Task InvalidParametersSurviveUploadRetryWithoutClaimOrExecution()
    {
        using var temp = new TempDirectory();
        var command = Command() with { Step = new("cpu.sample", Wire.Element(new { window_seconds = 999 })) };
        using var central = new TestCentral { AssignmentPlanMode = "command", AgentCommands = [command], FailFirstAgentUpload = true };
        using var store = new StateStore(temp.Path); using var client = new HttpClient(central); var tools = new CountingTools();
        await using (var runtime = new RobotRuntime(Config(temp.Path), store, tools, new FakeReboot(), client))
            await Assert.ThrowsAsync<CentralException>(() => runtime.Once(CancellationToken.None));
        Assert.Single(store.AgentResults());
        await using (var runtime = new RobotRuntime(Config(temp.Path), store, tools, new FakeReboot(), client))
            await runtime.Once(CancellationToken.None);
        Assert.Empty(store.AgentResults()); Assert.Equal(0, tools.Calls); Assert.Equal(0, central.AgentClaims);
        var result = Assert.Single(central.AgentResults);
        Assert.Equal("validation", result.GetProperty("failure_stage").GetString());
        Assert.Contains("Invalid window_seconds", result.GetProperty("error").GetString());
    }

    sealed class CountingTools : IManagedTools
    {
        public int Calls { get; private set; }
        public Task<CpuSample> SampleCpu(double seconds, CancellationToken token) => Task.FromResult(new CpuSample(25, "%", DateTimeOffset.UtcNow, seconds, "boot"));
        public Task<ToolResult> Execute(Assignment assignment, ToolStep step, CancellationToken token) { Calls++; return Task.FromResult(new ToolResult(step.Tool, Wire.Element(new { value = 25, unit = "%" }))); }
        public string ServiceStatus(string name) => "Running";
    }
}
