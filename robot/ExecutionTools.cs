using System.Diagnostics;
using System.Security.Cryptography;
using System.ServiceProcess;
using System.Text;
namespace ManagedRobot;

public static class ExecutionTools
{
    public static async Task<object> Execute(Assignment a, ToolStep step, CancellationToken token)
    {
        var p = step.Parameters;
        switch (step.Tool)
        {
            case "file.read":
            {
                var path = PathPolicy.Resolve(Authorization.RequiredString(p, "path", 512), a.AllowedPaths);
                using var handle = Native.OpenReadWithoutReparse(path);
                using var stream = new FileStream(handle, FileAccess.Read);
                if (!PathPolicy.Resolve(Native.FinalPath(handle), a.AllowedPaths).Equals(path, StringComparison.OrdinalIgnoreCase)) throw new PolicyException("File handle escaped authorized path");
                if (stream.Length > Authorization.Integer(p, "max_bytes", 65536, 1, 65536)) throw new PolicyException("File exceeds text read limit; use a bounded command for larger files");
                using var buffer = new MemoryStream(); await stream.CopyToAsync(buffer, token); var bytes = buffer.ToArray();
                return new { path, content = new UTF8Encoding(false, true).GetString(bytes).TrimStart('\uFEFF'), sha256 = Convert.ToHexString(SHA256.HashData(bytes)).ToLowerInvariant(), bytes = bytes.Length, collected_at = DateTimeOffset.UtcNow };
            }
            case "file.write":
            {
                var path = PathPolicy.Resolve(Authorization.RequiredString(p, "path", 512), a.AllowedPaths, allowNewFile: true);
                var expected = Authorization.RequiredString(p, "expected_sha256", 64);
                var bytes = new UTF8Encoding(false, true).GetBytes(p.GetProperty("content").GetString()!);
                token.ThrowIfCancellationRequested();
                // CREATE_NEW prevents racing with a newly created file; exclusive access protects compare/write.
                using var handle = Native.OpenWriteWithoutReparse(path, expected == "new");
                using var stream = new FileStream(handle, FileAccess.ReadWrite);
                if (!PathPolicy.Resolve(Native.FinalPath(handle), a.AllowedPaths).Equals(path, StringComparison.OrdinalIgnoreCase)) throw new PolicyException("File handle escaped authorized path");
                if (expected != "new")
                {
                    if (stream.Length > 65536) throw new PolicyException("Existing file exceeds text modification limit");
                    var actual = Convert.ToHexString(SHA256.HashData(stream));
                    if (!actual.Equals(expected, StringComparison.OrdinalIgnoreCase)) throw new PolicyException("File changed since it was read; read it again before modifying");
                }
                // Finish this bounded write once started; cancellation must not truncate customer content.
                stream.Position = 0; stream.Write(bytes); stream.SetLength(bytes.Length); stream.Flush(true);
                return new { path, bytes = bytes.Length, sha256 = Convert.ToHexString(SHA256.HashData(bytes)).ToLowerInvariant(), summary = "File saved", collected_at = DateTimeOffset.UtcNow };
            }
            case "command.run":
            {
                var directory = PathPolicy.Resolve(Authorization.RequiredString(p, "working_directory", 512), a.AllowedPaths, true);
                var scripts = Path.Combine(Path.GetTempPath(), "MultiAgentRobot-command-scripts");
                LocalSecurity.ProtectDirectory(scripts);
                var file = Path.Combine(scripts, Guid.NewGuid().ToString("N") + ".ps1");
                var script = "$ErrorActionPreference='Stop'\r\n[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false)\r\n$OutputEncoding=[Console]::OutputEncoding\r\n" + Authorization.RequiredString(p, "script", 32768) + "\r\nif ($LASTEXITCODE) { exit $LASTEXITCODE }\r\n";
                await File.WriteAllTextAsync(file, script, new UTF8Encoding(true), token);
                try
                {
                    var start = new ProcessStartInfo(Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.System), "WindowsPowerShell", "v1.0", "powershell.exe")) {
                        WorkingDirectory = directory, UseShellExecute = false, CreateNoWindow = true,
                        WindowStyle = ProcessWindowStyle.Hidden, RedirectStandardOutput = true, RedirectStandardError = true,
                        StandardOutputEncoding = Encoding.UTF8, StandardErrorEncoding = Encoding.UTF8 };
                    foreach (var arg in new[] { "-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", file }) start.ArgumentList.Add(arg);
                    using var process = Process.Start(start) ?? throw new PolicyException("Command process did not start");
                    using var budget = CancellationTokenSource.CreateLinkedTokenSource(token);
                    budget.CancelAfter(TimeSpan.FromSeconds(Authorization.Integer(p, "timeout_seconds", 30, 1, 45)));
                    var stdout = ReadBounded(process.StandardOutput, budget.Token); var stderr = ReadBounded(process.StandardError, budget.Token);
                    try { await Task.WhenAll(process.WaitForExitAsync(budget.Token), stdout, stderr); }
                    catch (OperationCanceledException)
                    {
                        try { process.Kill(true); } catch (InvalidOperationException) { }
                        await process.WaitForExitAsync(CancellationToken.None);
                        try { await Task.WhenAll(stdout, stderr); } catch (OperationCanceledException) { }
                        throw new PolicyException("Command timed out or was cancelled; partial changes may have occurred");
                    }
                    return new { exit_code = process.ExitCode, stdout = stdout.Result.Text, stderr = stderr.Result.Text, output_truncated = stdout.Result.Truncated || stderr.Result.Truncated, collected_at = DateTimeOffset.UtcNow };
                }
                finally { File.Delete(file); }
            }
            case "service.control":
            {
                var name = Authorization.RequiredString(p, "service_name", 256); var action = Authorization.RequiredString(p, "action", 20);
                using var service = new ServiceController(name);
                using var budget = CancellationTokenSource.CreateLinkedTokenSource(token); budget.CancelAfter(TimeSpan.FromSeconds(30));
                async Task Wait(ServiceControllerStatus status)
                {
                    while (true) { budget.Token.ThrowIfCancellationRequested(); service.Refresh(); if (service.Status == status) break; await Task.Delay(200, budget.Token); }
                }
                if (action is "stop" or "restart") { if (service.Status != ServiceControllerStatus.Stopped) service.Stop(); await Wait(ServiceControllerStatus.Stopped); }
                if (action is "start" or "restart") { service.Refresh(); if (service.Status != ServiceControllerStatus.Running) service.Start(); await Wait(ServiceControllerStatus.Running); }
                return new { service_name = name, action, status = service.Status.ToString(), collected_at = DateTimeOffset.UtcNow };
            }
            default: throw new PolicyException("Unknown execution tool");
        }
    }

    static async Task<(string Text, bool Truncated)> ReadBounded(StreamReader reader, CancellationToken token)
    {
        var text = new StringBuilder(); var buffer = new char[4096]; bool truncated = false;
        while (true) { int count = await reader.ReadAsync(buffer.AsMemory(), token); if (count == 0) break; int take = Math.Min(count, 16384 - text.Length); text.Append(buffer, 0, take); if (take < count) truncated = true; }
        return (text.ToString(), truncated);
    }
}
