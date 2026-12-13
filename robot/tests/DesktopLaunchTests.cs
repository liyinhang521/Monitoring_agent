using System.Diagnostics;
using ManagedRobot;
using Xunit;
namespace Robot.Tests;

public class DesktopLaunchTests
{
    static readonly string Notepad = System.IO.Path.Combine(Environment.SystemDirectory, "notepad.exe");
    static Assignment Grant(params string[] tools) => new() { Id = "desktop-test", AllowedTools = tools.ToList() };
    static ToolStep Step(string tool, object p) => new(tool, Wire.Element(p));

    [Fact] public void ExistingLocalExecutableIsAccepted()
    {
        Assert.Equal(Notepad, DesktopLauncher.Validate(Notepad, null));
        Assert.Equal(Notepad, DesktopLauncher.Validate(Notepad, Environment.SystemDirectory));
    }

    [Theory]
    [InlineData("definitely-not-installed-desktop-app.exe")]
    [InlineData(".\\notepad.exe")]
    [InlineData(@"\\server\share\app.exe")]
    [InlineData(@"C:\definitely-missing-desktop-launch\app.exe")]
    [InlineData("C:\\")]
    public void NonAbsoluteNetworkAndMissingProgramsAreRejected(string executable) =>
        Assert.Throws<PolicyException>(() => DesktopLauncher.ResolveExecutable(executable));

    [Fact] public void NonExecutableFilesAndMissingWorkingDirectoriesAreRejected()
    {
        using var temp = new TempDirectory();
        var text = Path.Combine(temp.Path, "app.txt"); File.WriteAllText(text, "x");
        Assert.Throws<PolicyException>(() => DesktopLauncher.ResolveExecutable(text));
        Assert.Throws<PolicyException>(() => DesktopLauncher.Validate(Notepad, Path.Combine(temp.Path, "missing")));
        Assert.Throws<PolicyException>(() => DesktopLauncher.Validate(Notepad, @"\\server\share"));
    }

    [Fact] public void LaunchNeverStartsAnUnauthorizedPath()
    {
        using var temp = new TempDirectory();
        var text = Path.Combine(temp.Path, "app.txt"); File.WriteAllText(text, "x");
        Assert.Throws<PolicyException>(() => DesktopLauncher.Launch(text, null, null));
        Assert.Throws<PolicyException>(() => DesktopLauncher.Launch("definitely-not-installed-desktop-app.exe", null, null));
    }

    [Fact] public void AuthorizedStepAcceptsOnlyDesktopLaunchParameters()
    {
        var grant = Grant("desktop.launch");
        Authorization.Validate(grant, new() { Script = new(1, [Step("desktop.launch", new { executable = Notepad, arguments = "--new", working_directory = Environment.SystemDirectory })]) });
        Authorization.Validate(grant, new() { Script = new(1, [Step("desktop.launch", new { executable = Notepad })]) });
        Assert.Throws<PolicyException>(() => Authorization.Validate(grant, new() { Script = new(1, [Step("desktop.launch", new { executable = Notepad, script = "Start-Process x" })]) }));
        Assert.Throws<PolicyException>(() => Authorization.Validate(grant, new() { Script = new(1, [Step("desktop.launch", new { executable = "notepad.exe" })]) }));
        Assert.Throws<PolicyException>(() => Authorization.Validate(grant, new() { Script = new(1, [Step("desktop.launch", new { executable = Notepad, arguments = new string('a', 1025) })]) }));
        Assert.True(Authorization.Writes("desktop.launch"));
        Assert.Contains("desktop.launch", Authorization.Tools);
    }

    /// <summary>
    /// 能力清单会被机器人上报给中台用于授权；新增工具时必须同时补上实现对应用例，否则这里先失败。
    /// </summary>
    [Fact] public void AdvertisedToolsMatchTheImplementedWindowsToolSet() => Assert.Equal(
        ["cpu.sample", "process.list", "service.status", "file.inventory", "log.tail", "file.read", "file.write", "command.run", "service.control", "computer.reboot", "desktop.launch"],
        Authorization.Tools);

    [Fact] public async Task ProcessListReportsSessionSoInvisibleWindowsAreDetectable()
    {
        using var process = Process.GetCurrentProcess();
        var tools = new WindowsTools("test");
        var result = await tools.Execute(Grant("process.list"), Step("process.list", new { limit = 500, name = process.ProcessName }), CancellationToken.None);
        var entry = result.Data.GetProperty("processes").EnumerateArray().First(p => p.GetProperty("pid").GetInt32() == process.Id);
        Assert.Equal(process.SessionId, entry.GetProperty("session_id").GetInt32());
    }
}
