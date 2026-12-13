using System.ComponentModel;
using System.Diagnostics;
using System.Runtime.InteropServices;
using Microsoft.Win32;
using Microsoft.Win32.SafeHandles;
namespace ManagedRobot;

/// <summary>
/// 机器人服务以 LocalSystem 运行在 Session 0，直接启动 GUI 程序只会得到不可见窗口。
/// 这里使用登录用户的会话令牌把程序创建到 winsta0\default，使窗口出现在用户桌面。
/// </summary>
public static class DesktopLauncher
{
    const string UserDesktop = @"winsta0\default";
    const uint CreateUnicodeEnvironment = 0x00000400;
    const int ErrorPrivilegeNotHeld = 1314;
    const int WtsActive = 0;

    public static string Validate(string executable, string? workingDirectory)
    {
        var path = ResolveExecutable(executable);
        if (workingDirectory is not null && (!Path.IsPathFullyQualified(workingDirectory) || workingDirectory.StartsWith(@"\\") || !Directory.Exists(workingDirectory)))
            throw new PolicyException("桌面启动的工作目录必须是本机已存在的绝对路径");
        return path;
    }

    public static object Launch(string executable, string? arguments, string? workingDirectory)
    {
        var path = Validate(executable, workingDirectory);
        var directory = workingDirectory ?? Path.GetDirectoryName(path)!;
        var session = InteractiveSession();
        using var token = UserToken(session);
        var environment = UserEnvironment(token);
        try
        {
            var startup = new StartupInformation { Size = Marshal.SizeOf<StartupInformation>(), Desktop = UserDesktop };
            var commandLine = "\"" + path + "\"" + (string.IsNullOrWhiteSpace(arguments) ? "" : " " + arguments);
            if (!CreateProcessAsUser(token.DangerousGetHandle(), path, commandLine, IntPtr.Zero, IntPtr.Zero, false, CreateUnicodeEnvironment, environment, directory, ref startup, out var process))
                throw Failure("在用户桌面启动程序失败", Marshal.GetLastWin32Error());
            try
            {
                int actual = SessionOf(process.ProcessId);
                return new { process_id = process.ProcessId, session_id = actual, visible = actual == session, executable = path, working_directory = directory, collected_at = DateTimeOffset.UtcNow };
            }
            finally { CloseHandle(process.Process); CloseHandle(process.Thread); }
        }
        finally { DestroyEnvironmentBlock(environment); }
    }

    /// <summary>只接受本机绝对 .exe 路径，或已注册到 App Paths 的安装程序名。</summary>
    public static string ResolveExecutable(string executable)
    {
        if (string.IsNullOrWhiteSpace(executable) || executable.Length > 512 || executable.Contains('\0')) throw new PolicyException("可执行文件参数无效");
        if (Path.IsPathFullyQualified(executable) && !executable.StartsWith(@"\\", StringComparison.Ordinal))
        {
            var full = Path.GetFullPath(executable);
            if (!full.EndsWith(".exe", StringComparison.OrdinalIgnoreCase)) throw new PolicyException("桌面启动只支持 .exe 程序");
            if (!File.Exists(full)) throw new PolicyException("程序不存在：" + full);
            return full;
        }
        if (executable.IndexOfAny(['\\', '/', ':']) >= 0) throw new PolicyException("只允许本机绝对路径，不支持网络路径或目录跳转");
        return AppPaths(executable) ?? throw new PolicyException("未找到已安装程序 " + executable + "，请提供完整的 .exe 路径");
    }

    static string? AppPaths(string name)
    {
        var file = name.EndsWith(".exe", StringComparison.OrdinalIgnoreCase) ? name : name + ".exe";
        foreach (var view in new[] { RegistryView.Registry64, RegistryView.Registry32 })
        {
            using var root = RegistryKey.OpenBaseKey(RegistryHive.LocalMachine, view);
            using var key = root.OpenSubKey(@"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\" + file);
            if (key?.GetValue(null) is not string value) continue;
            var path = value.Trim().Trim('"');
            if (Path.IsPathFullyQualified(path) && File.Exists(path)) return Path.GetFullPath(path);
        }
        return null;
    }

    static int InteractiveSession()
    {
        if (!WTSEnumerateSessions(IntPtr.Zero, 0, 1, out var buffer, out int count)) throw Failure("无法枚举桌面会话", Marshal.GetLastWin32Error());
        try
        {
            int size = Marshal.SizeOf<WtsSession>();
            for (int index = 0; index < count; index++)
            {
                var item = Marshal.PtrToStructure<WtsSession>(buffer + index * size);
                if (item.Id != 0 && item.State == WtsActive) return item.Id;
            }
        }
        finally { WTSFreeMemory(buffer); }
        throw new PolicyException("当前没有已登录的交互式桌面会话，无法在用户桌面启动程序；请先登录桌面后重试");
    }

    static SafeAccessTokenHandle UserToken(int session)
    {
        EnablePrivilege("SeAssignPrimaryTokenPrivilege"); EnablePrivilege("SeIncreaseQuotaPrivilege");
        if (WTSQueryUserToken((uint)session, out var token)) return new SafeAccessTokenHandle(token);
        int error = Marshal.GetLastWin32Error();
        throw error == ErrorPrivilegeNotHeld
            ? new PolicyException("机器人服务缺少为用户桌面启动程序的系统权限（需要以 LocalSystem 运行）")
            : Failure("无法获取登录用户令牌，该桌面会话可能已断开", error);
    }

    static IntPtr UserEnvironment(SafeAccessTokenHandle token)
    {
        if (CreateEnvironmentBlock(out var block, token.DangerousGetHandle(), false)) return block;
        throw Failure("无法读取登录用户的环境变量", Marshal.GetLastWin32Error());
    }

    static int SessionOf(int processId)
    {
        try { using var process = Process.GetProcessById(processId); return process.SessionId; }
        catch (Exception ex) when (ex is ArgumentException or InvalidOperationException) { return -1; }
    }

    static PolicyException Failure(string action, int code) => new(action + "：" + new Win32Exception(code).Message + "（错误码 " + code + "）");

    [StructLayout(LayoutKind.Sequential)] struct WtsSession { public int Id; public IntPtr Name; public int State; }
    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    struct StartupInformation
    {
        public int Size; public string? Reserved; public string? Desktop; public string? Title;
        public int X, Y, XSize, YSize, XCountChars, YCountChars, FillAttribute, Flags;
        public short ShowWindow, Reserved2Size; public IntPtr Reserved2, StandardInput, StandardOutput, StandardError;
    }
    [StructLayout(LayoutKind.Sequential)] struct ProcessInformation { public IntPtr Process, Thread; public int ProcessId, ThreadId; }

    [DllImport("wtsapi32.dll", SetLastError = true)] static extern bool WTSEnumerateSessions(IntPtr server, int reserved, int version, out IntPtr sessions, out int count);
    [DllImport("wtsapi32.dll", SetLastError = true)] static extern bool WTSQueryUserToken(uint sessionId, out IntPtr token);
    [DllImport("wtsapi32.dll")] static extern void WTSFreeMemory(IntPtr memory);
    [DllImport("userenv.dll", SetLastError = true)] static extern bool CreateEnvironmentBlock(out IntPtr environment, IntPtr token, bool inherit);
    [DllImport("userenv.dll", SetLastError = true)] static extern bool DestroyEnvironmentBlock(IntPtr environment);
    [DllImport("advapi32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    static extern bool CreateProcessAsUser(IntPtr token, string application, string commandLine, IntPtr processAttributes, IntPtr threadAttributes, bool inheritHandles, uint flags, IntPtr environment, string currentDirectory, ref StartupInformation startup, out ProcessInformation process);
    [DllImport("kernel32.dll", SetLastError = true)] static extern bool CloseHandle(IntPtr handle);
    [DllImport("kernel32.dll")] static extern IntPtr GetCurrentProcess();
    [DllImport("advapi32.dll", SetLastError = true)] static extern bool OpenProcessToken(IntPtr process, uint access, out SafeAccessTokenHandle token);
    [DllImport("advapi32.dll", CharSet = CharSet.Unicode, SetLastError = true)] static extern bool LookupPrivilegeValue(string? system, string name, out Luid luid);
    [DllImport("advapi32.dll", SetLastError = true)] static extern bool AdjustTokenPrivileges(SafeAccessTokenHandle token, bool disableAll, ref TokenPrivileges state, uint length, IntPtr previous, IntPtr returned);

    [StructLayout(LayoutKind.Sequential)] struct Luid { public uint Low; public int High; }
    [StructLayout(LayoutKind.Sequential)] struct TokenPrivileges { public uint Count; public Luid Luid; public uint Attributes; }

    /// <summary>服务进程默认已持有这些权限，显式启用可让启动失败时的错误更准确。</summary>
    static void EnablePrivilege(string name)
    {
        if (!OpenProcessToken(GetCurrentProcess(), 0x0020 | 0x0008, out var token)) return;
        using (token)
        {
            if (!LookupPrivilegeValue(null, name, out var luid)) return;
            var state = new TokenPrivileges { Count = 1, Luid = luid, Attributes = 2 };
            AdjustTokenPrivileges(token, false, ref state, 0, IntPtr.Zero, IntPtr.Zero);
        }
    }
}
