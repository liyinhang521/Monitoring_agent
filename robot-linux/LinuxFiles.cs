using System.ComponentModel;
using System.Runtime.InteropServices;
using Microsoft.Win32.SafeHandles;
namespace ManagedRobot;

public static class PathPolicy
{
    public static string Lexical(string path, IEnumerable<string> allowedRoots)
    {
        static string Normalize(string p) {
            if (!p.StartsWith('/') || p.StartsWith("//") || p.Contains('\\') || p.Contains('\0')) throw new PolicyException("Absolute POSIX local path required");
            var parts = new List<string>();
            foreach (var part in p.Split('/', StringSplitOptions.RemoveEmptyEntries)) {
                if (part == ".") continue;
                if (part == "..") { if (parts.Count > 0) parts.RemoveAt(parts.Count - 1); }
                else parts.Add(part);
            }
            return "/" + string.Join('/', parts);
        }
        var full = Normalize(path);
        if (!allowedRoots.Select(Normalize).Any(root => full == root || full.StartsWith(root == "/" ? root : root + "/", StringComparison.Ordinal))) throw new PolicyException("Path outside parent authorization");
        return full;
    }
    public static string Resolve(string path, IEnumerable<string> allowedRoots, bool directory = false, bool allowNewFile = false)
    {
        var full = Lexical(path, allowedRoots);
        if (!OperatingSystem.IsLinux()) throw new PlatformNotSupportedException("POSIX path execution requires Linux");
        if (allowNewFile) { using var parent = LinuxNative.OpenDirectory(Path.GetDirectoryName(full)!); }
        if (!allowNewFile || File.Exists(full)) { using var handle = LinuxNative.Open(full, directory: directory); }
        return full;
    }
}

public static class LinuxNative
{
    const int ReadOnly = 0, ReadWrite = 2, Create = 64, Exclusive = 128, NonBlock = 2048, DirectoryFlag = 65536, NoFollow = 131072, CloseOnExec = 524288;
    [DllImport("libc", EntryPoint = "geteuid")] public static extern uint GetEffectiveUserId();
    [DllImport("libc", EntryPoint = "open", SetLastError = true)] static extern int OpenNative(string path, int flags, uint mode);
    [DllImport("libc", EntryPoint = "openat", SetLastError = true)] static extern int OpenAt(int fd, string path, int flags, uint mode);
    [DllImport("libc", EntryPoint = "readlink", SetLastError = true)] static extern nint ReadLink(string path, byte[] buffer, nuint length);
    [DllImport("libc", EntryPoint = "flock", SetLastError = true)] static extern int Flock(int fd, int operation);
    [StructLayout(LayoutKind.Explicit, Size = 144)] struct Stat { [FieldOffset(24)] public uint Mode; }
    [DllImport("libc", EntryPoint = "fstat", SetLastError = true)] static extern int Fstat(int fd, out Stat stat);
    [DllImport("libc", EntryPoint = "mkdirat", SetLastError = true)] static extern int MkdirAt(int fd, string name, uint mode);
    [DllImport("libc", EntryPoint = "fchmod", SetLastError = true)] static extern int Fchmod(int fd, uint mode);
    static SafeFileHandle Handle(int fd) => fd >= 0 ? new SafeFileHandle((nint)fd, true) : throw new Win32Exception(Marshal.GetLastWin32Error(), "POSIX no-follow open failed");
    public static SafeFileHandle OpenDirectory(string path) => Open(path, directory: true);
    // Pin every ancestor using openat/O_NOFOLLOW. A rename cannot redirect the opened handle.
    public static SafeFileHandle Open(string path, bool directory = false, bool write = false, bool createNew = false)
    {
        var full = PathPolicy.Lexical(path, ["/"]);
        var current = Handle(OpenNative("/", ReadOnly | DirectoryFlag | NoFollow | CloseOnExec, 0));
        try {
            var parts = full.Split('/', StringSplitOptions.RemoveEmptyEntries);
            for (int i = 0; i < parts.Length; i++) {
                bool last = i == parts.Length - 1;
                int flags = CloseOnExec | NoFollow | NonBlock | (!last || directory ? DirectoryFlag : 0) | (last && write ? ReadWrite : ReadOnly) | (last && createNew ? Create | Exclusive : 0);
                var next = Handle(OpenAt((int)current.DangerousGetHandle(), parts[i], flags, 384));
                current.Dispose(); current = next;
            }
            // Disallow sockets, pipes and devices. proc descriptor points at the pinned inode.
            if (!directory && (Fstat((int)current.DangerousGetHandle(), out var stat) != 0 || (stat.Mode & 0xF000) != 0x8000)) throw new PolicyException("Regular file required");
            var result = current; current = null!; return result;
        } finally { current?.Dispose(); }
    }
    public static string DescriptorPath(SafeFileHandle handle) => $"/proc/{Environment.ProcessId}/fd/{handle.DangerousGetHandle()}";
    public static string FinalPath(SafeFileHandle handle)
    {
        var bytes = new byte[4096]; var length = ReadLink(DescriptorPath(handle), bytes, (nuint)bytes.Length);
        if (length <= 0 || length >= bytes.Length) throw new PolicyException("Cannot verify POSIX file descriptor");
        return System.Text.Encoding.UTF8.GetString(bytes, 0, (int)length);
    }
    public static void Verify(SafeFileHandle handle, string expected, IEnumerable<string> roots)
    {
        if (PathPolicy.Lexical(FinalPath(handle), roots) != expected) throw new PolicyException("File handle moved outside authorization");
    }
    public static void Lock(SafeFileHandle handle) { if (Flock((int)handle.DangerousGetHandle(), 2 | 4) != 0) throw new PolicyException("File is in use"); }
    public static void ProtectDirectory(string path)
    {
        var full = PathPolicy.Lexical(path, ["/"]); if (full == "/") throw new PolicyException("State directory cannot be filesystem root");
        var current = Handle(OpenNative("/", ReadOnly | DirectoryFlag | NoFollow | CloseOnExec, 0));
        try { foreach (var part in full.Split('/', StringSplitOptions.RemoveEmptyEntries)) {
            int next = OpenAt((int)current.DangerousGetHandle(), part, DirectoryFlag | NoFollow | CloseOnExec, 0);
            if (next < 0 && Marshal.GetLastWin32Error() == 2) { if (MkdirAt((int)current.DangerousGetHandle(), part, 448) != 0 && Marshal.GetLastWin32Error() != 17) throw new Win32Exception(Marshal.GetLastWin32Error()); next = OpenAt((int)current.DangerousGetHandle(), part, DirectoryFlag | NoFollow | CloseOnExec, 0); }
            var handle = Handle(next); current.Dispose(); current = handle;
        }
        if (Fchmod((int)current.DangerousGetHandle(), 448) != 0) throw new Win32Exception(Marshal.GetLastWin32Error());
        } finally { current.Dispose(); }
    }
}
