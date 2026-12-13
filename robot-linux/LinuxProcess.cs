using System.Diagnostics;
using System.Text;
namespace ManagedRobot;
public sealed record LinuxProcessResult(int ExitCode, string Stdout, string Stderr, bool OutputTruncated);
public static class LinuxProcess
{
    public static async Task<LinuxProcessResult> Run(string executable, IEnumerable<string> arguments, string directory, int timeout, CancellationToken token)
    {
        var start = new ProcessStartInfo(executable) { WorkingDirectory = directory, UseShellExecute = false, CreateNoWindow = true, RedirectStandardInput = true, RedirectStandardOutput = true, RedirectStandardError = true, StandardOutputEncoding = Encoding.UTF8, StandardErrorEncoding = Encoding.UTF8 };
        start.Environment.Remove("BASH_ENV"); start.Environment.Remove("ENV"); start.Environment["LC_ALL"] = "C.UTF-8";
        foreach (var arg in arguments) start.ArgumentList.Add(arg);
        using var process = Process.Start(start) ?? throw new PolicyException("Linux process did not start"); process.StandardInput.Close();
        using var budget = CancellationTokenSource.CreateLinkedTokenSource(token); budget.CancelAfter(TimeSpan.FromSeconds(timeout));
        var stdout = Read(process.StandardOutput, budget.Token); var stderr = Read(process.StandardError, budget.Token);
        try { await Task.WhenAll(process.WaitForExitAsync(budget.Token), stdout, stderr); }
        catch (OperationCanceledException) {
            try { process.Kill(true); } catch (InvalidOperationException) { }
            await process.WaitForExitAsync(CancellationToken.None);
            try { await Task.WhenAll(stdout, stderr); } catch (OperationCanceledException) { }
            throw new PolicyException("Linux command timed out or cancelled; partial changes may have occurred");
        }
        return new(process.ExitCode, stdout.Result.Text, stderr.Result.Text, stdout.Result.Truncated || stderr.Result.Truncated);
    }
    static async Task<(string Text, bool Truncated)> Read(StreamReader reader, CancellationToken token)
    {
        var output = new StringBuilder(); var buffer = new char[4096]; bool truncated = false;
        while (true) { int count = await reader.ReadAsync(buffer.AsMemory(), token); if (count == 0) break; int take = Math.Min(count, 16384 - output.Length); output.Append(buffer, 0, take); if (take < count) truncated = true; }
        return (output.ToString(), truncated);
    }
}
