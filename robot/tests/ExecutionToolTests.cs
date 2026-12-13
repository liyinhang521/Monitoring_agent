using ManagedRobot;
using Xunit;
namespace Robot.Tests;

public class ExecutionToolTests
{
    [Fact] public void EnrollmentTokenCleanupRetainsProtectedConfiguration()
    {
        using var temp = new TempDirectory(); LocalSecurity.ProtectDirectory(temp.Path);
        var path = Path.Combine(temp.Path, "robot.json"); File.WriteAllText(path, "{\"CentralUrl\":\"https://central.test\",\"EnrollmentToken\":\"synthetic-token\"}");
        LocalSecurity.ClearEnrollmentToken(path);
        Assert.DoesNotContain("synthetic-token", File.ReadAllText(path)); Assert.Contains("https://central.test", File.ReadAllText(path));
        Assert.False(File.Exists(path + ".new"));
    }
    [Theory]
    [InlineData("file.write")][InlineData("command.run")][InlineData("service.control")]
    public void ExecutionToolsRetainMutationLedger(string tool) => Assert.True(Authorization.Writes(tool));
    static Assignment Grant(string root, params string[] tools) => new() { Id = "execution-test", AllowedPaths = [root], AllowedTools = tools.ToList() };
    static ToolStep Step(string tool, object p) => new(tool, Wire.Element(p));

    [Fact] public async Task FileCreationReadAndStaleOverwriteKeepRealContent()
    {
        using var temp = new TempDirectory(); var path = Path.Combine(temp.Path, "sample.txt"); var grant = Grant(temp.Path, "file.write", "file.read"); var tools = new WindowsTools("test");
        await tools.Execute(grant, Step("file.write", new { path, content = "original", expected_sha256 = "new" }), CancellationToken.None);
        var read = await tools.Execute(grant, Step("file.read", new { path }), CancellationToken.None);
        Assert.Equal("original", read.Data.GetProperty("content").GetString());
        var hash = read.Data.GetProperty("sha256").GetString()!;
        File.WriteAllText(path, "externally modified");
        await Assert.ThrowsAsync<PolicyException>(() => tools.Execute(grant, Step("file.write", new { path, content = "wrong", expected_sha256 = hash }), CancellationToken.None));
        Assert.Equal("externally modified", File.ReadAllText(path));
        read = await tools.Execute(grant, Step("file.read", new { path }), CancellationToken.None);
        await tools.Execute(grant, Step("file.write", new { path, content = "updated", expected_sha256 = read.Data.GetProperty("sha256").GetString() }), CancellationToken.None);
        Assert.Equal("updated", File.ReadAllText(path));
        await Assert.ThrowsAnyAsync<Exception>(() => tools.Execute(grant, Step("file.write", new { path, content = "overwrite", expected_sha256 = "new" }), CancellationToken.None));
        Assert.Equal("updated", File.ReadAllText(path));
    }

    [Fact] public async Task CommandsReturnExitCodeBoundOutputAndStopOnTimeout()
    {
        using var temp = new TempDirectory(); var grant = Grant(temp.Path, "command.run"); var tools = new WindowsTools("test");
        var result = await tools.Execute(grant, Step("command.run", new { script = "Write-Output 'agent-ok'; exit 7", working_directory = temp.Path }), CancellationToken.None);
        Assert.Equal(7, result.Data.GetProperty("exit_code").GetInt32()); Assert.Contains("agent-ok", result.Data.GetProperty("stdout").GetString());
        result = await tools.Execute(grant, Step("command.run", new { script = "Write-Output ('x' * 40000)", working_directory = temp.Path }), CancellationToken.None);
        Assert.True(result.Data.GetProperty("output_truncated").GetBoolean()); Assert.True(result.Data.GetProperty("stdout").GetString()!.Length <= 16384);
        var marker = Path.Combine(temp.Path, "after-timeout.txt");
        await Assert.ThrowsAsync<PolicyException>(() => tools.Execute(grant, Step("command.run", new { script = "Start-Sleep -Seconds 6; Set-Content -LiteralPath 'after-timeout.txt' 'bad'", working_directory = temp.Path, timeout_seconds = 1 }), CancellationToken.None));
        Assert.False(File.Exists(marker));
    }

    [Fact] public async Task ExecutionCannotEscapeGrantOrControlUnknownAction()
    {
        using var temp = new TempDirectory(); using var outside = new TempDirectory(); var tools = new WindowsTools("test");
        await Assert.ThrowsAsync<PolicyException>(() => tools.Execute(Grant(temp.Path, "file.write"), Step("file.write", new { path = Path.Combine(outside.Path, "bad.txt"), content = "x", expected_sha256 = "new" }), CancellationToken.None));
        await Assert.ThrowsAsync<PolicyException>(() => tools.Execute(Grant(temp.Path, "cpu.sample"), Step("command.run", new { script = "Write-Output 'x'", working_directory = temp.Path }), CancellationToken.None));
        await Assert.ThrowsAsync<PolicyException>(() => tools.Execute(Grant(temp.Path, "service.control"), Step("service.control", new { service_name = "fake", action = "delete" }), CancellationToken.None));
    }
}
