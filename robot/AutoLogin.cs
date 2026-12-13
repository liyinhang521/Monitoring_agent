using System.ComponentModel;
using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Security.Principal;
using System.Text;
using System.Text.Json;
using Microsoft.Win32;
using Microsoft.Win32.SafeHandles;

namespace ManagedRobot;

public interface IAutoLoginEnvironment
{
    string? PolicyReason();
    Dictionary<string, string?> ReadValues();
    void SetValue(string name, string? value);
    LoginAccount Validate(LoginCredentials credentials);
    void StorePassword(string password);
    void ClearPassword();
    bool DesktopReady(string sid);
}

/// <summary>Durable compensation for an LSA secret and a single Windows logon.</summary>
public sealed class WindowsAutoLoginSystem : IAutoLoginSystem
{
    readonly string path; readonly IAutoLoginEnvironment environment;
    readonly byte[] entropy = Encoding.UTF8.GetBytes("multi-agent-autologin-v1");
    readonly HashSet<string> configuredHere = [];
    sealed record Journal(string OperationId, string OriginalBootId, DateTimeOffset PreparedAt, DateTimeOffset ExpiresAt, LoginAccount Account, Dictionary<string, string?> OriginalValues, bool Armed = false, LoginRecovery? Result = null);
    public WindowsAutoLoginSystem(string directory, IAutoLoginEnvironment? environment = null)
    {
        LocalSecurity.ProtectDirectory(directory);
        path = Path.Combine(directory, "autologin.bin");
        this.environment = environment ?? new WindowsAutoLoginEnvironment();
    }
    Journal? Read()
    {
        if (!File.Exists(path)) return null;
        var bytes = ProtectedData.Unprotect(File.ReadAllBytes(path), entropy, DataProtectionScope.LocalMachine);
        try { return JsonSerializer.Deserialize<Journal>(bytes, Wire.Json) ?? throw new PolicyException("LOGIN_JOURNAL_INVALID"); }
        finally { CryptographicOperations.ZeroMemory(bytes); }
    }
    void Write(Journal journal)
    {
        var bytes = JsonSerializer.SerializeToUtf8Bytes(journal, Wire.Json);
        try
        {
            var protectedBytes = ProtectedData.Protect(bytes, entropy, DataProtectionScope.LocalMachine);
            var temp = path + ".new";
            using (var file = new FileStream(temp, FileMode.Create, FileAccess.Write, FileShare.None)) { file.Write(protectedBytes); file.Flush(true); }
            File.Move(temp, path, true);
        }
        finally { CryptographicOperations.ZeroMemory(bytes); }
    }
    public AutoLoginCapability Probe()
    {
        try
        {
            if (File.Exists(path)) return new(false, "LOGIN_PENDING: 上一次临时登录配置仍在验证或清理");
            var reason = environment.PolicyReason();
            return new(reason is null, reason);
        }
        catch { return new(false, "LOGIN_PROBE_FAILED: 无法检查 Windows 登录策略"); }
    }
    public void Configure(RebootCommand command, BootEvidence boot, LoginCredentials credentials, DateTimeOffset now)
    {
        var probe = Probe();
        if (!probe.Supported) throw new PolicyException(probe.Reason!);
        if (!command.AutoLoginOnce || !boot.Verified || command.ExpiresAt <= now) throw new PolicyException("LOGIN_AUTHORIZATION_INVALID");
        var account = environment.Validate(credentials); // Only one explicit credential validation attempt.
        var journal = new Journal(command.OperationId, boot.BootId, now, command.ExpiresAt, account, environment.ReadValues());
        Write(journal); // Before any machine change, so startup can compensate partial setup.
        try
        {
            environment.SetValue("AutoAdminLogon", "0");
            environment.SetValue("DefaultUserName", account.Username);
            environment.SetValue("DefaultDomainName", account.Domain);
            environment.StorePassword(credentials.Password); // LSA; never DefaultPassword in Winlogon.
            environment.SetValue("AutoLogonCount", "1");
            Write(journal with { Armed = true });
            environment.SetValue("AutoAdminLogon", "1"); // Enable only after the count and cleanup journal are durable.
            configuredHere.Add(command.OperationId);
        }
        catch { throw new PolicyException("LOGIN_CONFIGURATION_FAILED: 无法设置本次登录，将恢复原配置"); }
    }
    LoginRecovery Clear(Journal journal, string status, bool desktop = false, string? boot = null, string? error = null)
    {
        var cleanup = "CLEARED";
        try
        {
            environment.SetValue("AutoAdminLogon", "0");
            environment.ClearPassword();
            foreach (var name in new[] { "DefaultUserName", "DefaultDomainName", "AutoLogonCount" })
                environment.SetValue(name, journal.OriginalValues.GetValueOrDefault(name));
            environment.SetValue("AutoAdminLogon", journal.OriginalValues.GetValueOrDefault("AutoAdminLogon"));
        }
        catch { status = "FAILED"; cleanup = "FAILED"; error = "LOGIN_CLEANUP_FAILED: 临时登录配置清理失败，机器人将继续重试并上报"; }
        var result = new LoginRecovery(journal.OperationId, status, cleanup, desktop, boot, error);
        Write(journal with { Result = result });
        return result;
    }
    public LoginRecovery Abort(string operationId)
    {
        var journal = Read();
        return journal?.OperationId == operationId ? Clear(journal, "FAILED", error: "LOGIN_ABORTED: 重启未完成，已取消本次登录") : new(operationId, "FAILED", "NOT_CONFIGURED");
    }
    public List<LoginRecovery> Recover(BootEvidence boot, DateTimeOffset now)
    {
        var journal = Read(); if (journal is null) return [];
        if (journal.Result is { Cleanup: "CLEARED" }) return [journal.Result];
        if (journal.Result is { } failed) return [Clear(journal, "FAILED", failed.DesktopVerified, failed.NewBootId, failed.Error)];
        bool newBoot = boot.Verified && boot.BootId != journal.OriginalBootId && boot.StartedAt > journal.PreparedAt;
        if (!newBoot)
        {
            if (!configuredHere.Contains(journal.OperationId) || now >= journal.ExpiresAt)
                return [Clear(journal, "FAILED", error: "LOGIN_BOOT_UNVERIFIED: 未核验到新开机，清理本次登录且不重复执行")];
            return [];
        }
        if (!journal.Armed) return [Clear(journal, "FAILED", boot: boot.BootId, error: "LOGIN_SETUP_INTERRUPTED: 登录配置在完成前中断")];
        try { if (environment.DesktopReady(journal.Account.Sid)) return [Clear(journal, "VERIFIED", true, boot.BootId)]; }
        catch { return [Clear(journal, "FAILED", boot: boot.BootId, error: "LOGIN_DESKTOP_PROBE_FAILED: 无法核验目标桌面，已取消本次登录")]; }
        if (now >= boot.StartedAt!.Value.AddMinutes(5)) return [Clear(journal, "FAILED", boot: boot.BootId, error: "LOGIN_DESKTOP_TIMEOUT: 已重启，但五分钟内未检测到目标账号桌面；临时登录已取消")];
        return [new(journal.OperationId, "VERIFYING_LOGIN", "PENDING", NewBootId: boot.BootId)];
    }
    public void Acknowledge(string operationId)
    {
        if (Read() is { Result.Cleanup: "CLEARED" } journal && journal.OperationId == operationId) File.Delete(path);
    }
}

public sealed class WindowsAutoLoginEnvironment : IAutoLoginEnvironment
{
    const string Winlogon = @"SOFTWARE\Microsoft\Windows NT\CurrentVersion\Winlogon";
    static readonly string[] Names = ["AutoAdminLogon", "DefaultUserName", "DefaultDomainName", "AutoLogonCount"];
    static RegistryKey Machine() => RegistryKey.OpenBaseKey(RegistryHive.LocalMachine, RegistryView.Registry64);
    public string? PolicyReason()
    {
        if (!WindowsIdentity.GetCurrent().IsSystem) return "LOGIN_SERVICE_REQUIRED: 一次登录需由 LocalSystem 后台服务配置";
        using var machine = Machine();
        foreach (var path in new[] { @"SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System", Winlogon })
        {
            using var key = machine.OpenSubKey(path);
            if (new[] { "LegalNoticeCaption", "LegalNoticeText" }.Any(n => !string.IsNullOrWhiteSpace(key?.GetValue(n)?.ToString())))
                return "LOGIN_POLICY_BLOCKED: 电脑启用了登录告示，Windows 自动登录会受阻；需要电脑管理员确认登录策略";
        }
        using (var eas = machine.OpenSubKey(@"SYSTEM\CurrentControlSet\Control\EAS\Policies"))
            if (eas is not null && (eas.ValueCount > 0 || eas.SubKeyCount > 0)) return "LOGIN_EAS_POLICY: 电脑存在 EAS 密码策略，不能启用自动登录";
        using var winlogon = machine.OpenSubKey(Winlogon);
        if (winlogon?.GetValue("AutoAdminLogon")?.ToString() == "1" || winlogon?.GetValue("DefaultPassword") is not null || LoginNative.SecretExists())
            return "LOGIN_EXISTING_CONFIGURATION: 电脑已有自动登录或登录凭据，不能覆盖原配置";
        return null;
    }
    public Dictionary<string, string?> ReadValues()
    {
        using var machine = Machine(); using var key = machine.OpenSubKey(Winlogon);
        var values = new Dictionary<string, string?>();
        foreach (var name in Names)
        {
            var value = key?.GetValue(name);
            var expected = name == "AutoLogonCount" ? RegistryValueKind.DWord : RegistryValueKind.String;
            if (value is not null && key!.GetValueKind(name) != expected) throw new PolicyException("LOGIN_EXISTING_CONFIGURATION: 原登录值类型不支持安全恢复");
            values[name] = value?.ToString();
        }
        return values;
    }
    public void SetValue(string name, string? value)
    {
        if (!Names.Contains(name)) throw new PolicyException("LOGIN_REGISTRY_SCOPE");
        using var machine = Machine(); using var key = machine.OpenSubKey(Winlogon, true) ?? throw new PolicyException("LOGIN_REGISTRY_UNAVAILABLE");
        if (value is null) key.DeleteValue(name, false);
        else if (name == "AutoLogonCount") key.SetValue(name, int.Parse(value, System.Globalization.CultureInfo.InvariantCulture), RegistryValueKind.DWord);
        else key.SetValue(name, value, RegistryValueKind.String);
        key.Flush();
    }
    public LoginAccount Validate(LoginCredentials credentials)
    {
        string user = credentials.Username.Trim(), domain = credentials.Domain.Trim();
        if (user.Contains('\\')) { var parts = user.Split('\\'); if (parts.Length != 2) throw new PolicyException("LOGIN_ACCOUNT_INVALID"); domain = parts[0]; user = parts[1]; }
        if (domain == ".") domain = Environment.MachineName;
        if (user.Contains('@')) domain = "";
        if (string.IsNullOrWhiteSpace(user) || credentials.Password.Length == 0 || user.Contains('\0') || domain.Contains('\0') || credentials.Password.Contains('\0')) throw new PolicyException("LOGIN_ACCOUNT_INVALID");
        if (!LoginNative.LogonUser(user, domain.Length == 0 ? null : domain, credentials.Password, 2, 0, out var token))
            throw new PolicyException("LOGIN_CREDENTIALS_REJECTED: Windows 拒绝账号或密码，请检查登录密码与账号；PIN 不能用作自动登录密码");
        using (token) using (var identity = new WindowsIdentity(token.DangerousGetHandle()))
            return new(user, domain, identity.User!.Value);
    }
    public void StorePassword(string password) => LoginNative.StoreSecret(password);
    public void ClearPassword() => LoginNative.StoreSecret(null);
    public bool DesktopReady(string sid)
    {
        if (!LoginNative.WTSEnumerateSessions(IntPtr.Zero, 0, 1, out var pointer, out var count)) return false;
        try
        {
            var size = Marshal.SizeOf<LoginNative.Session>();
            for (int i = 0; i < count; i++)
            {
                var session = Marshal.PtrToStructure<LoginNative.Session>(IntPtr.Add(pointer, i * size));
                if (session.State != 0 || session.Id == 0 || !LoginNative.WTSQueryUserToken(session.Id, out var token)) continue;
                using (token) using (var identity = new WindowsIdentity(token.DangerousGetHandle()))
                {
                    if (identity.User?.Value != sid) continue;
                    foreach (var process in Process.GetProcessesByName("explorer"))
                        using (process) { try { if (process.SessionId == session.Id) return true; } catch (InvalidOperationException) { } }
                }
            }
            return false;
        }
        finally { LoginNative.WTSFreeMemory(pointer); }
    }
}

internal static class LoginNative
{
    [StructLayout(LayoutKind.Sequential)] internal struct Session { public uint Id; public IntPtr Name; public int State; }
    [DllImport("wtsapi32.dll", CharSet = CharSet.Unicode, SetLastError = true)] internal static extern bool WTSEnumerateSessions(IntPtr server, int reserved, int version, out IntPtr sessions, out int count);
    [DllImport("wtsapi32.dll")] internal static extern void WTSFreeMemory(IntPtr pointer);
    [DllImport("wtsapi32.dll", SetLastError = true)] internal static extern bool WTSQueryUserToken(uint sessionId, out SafeAccessTokenHandle token);
    [DllImport("advapi32.dll", CharSet = CharSet.Unicode, SetLastError = true)] internal static extern bool LogonUser(string username, string? domain, string password, int type, int provider, out SafeAccessTokenHandle token);
    [StructLayout(LayoutKind.Sequential)] struct LsaString { public ushort Length; public ushort MaximumLength; public IntPtr Buffer; }
    [StructLayout(LayoutKind.Sequential)] struct LsaAttributes { public uint Length; public IntPtr Root; public IntPtr Name; public uint Attributes; public IntPtr Security; public IntPtr Quality; }
    [DllImport("advapi32.dll")] static extern uint LsaOpenPolicy(IntPtr system, ref LsaAttributes attributes, uint access, out IntPtr policy);
    [DllImport("advapi32.dll")] static extern uint LsaStorePrivateData(IntPtr policy, ref LsaString key, IntPtr data);
    [DllImport("advapi32.dll")] static extern uint LsaRetrievePrivateData(IntPtr policy, ref LsaString key, out IntPtr data);
    [DllImport("advapi32.dll")] static extern uint LsaClose(IntPtr policy);
    [DllImport("advapi32.dll")] static extern uint LsaFreeMemory(IntPtr memory);
    [DllImport("advapi32.dll")] static extern uint LsaNtStatusToWinError(uint status);
    static void Check(uint status) { if (status != 0) throw new Win32Exception((int)LsaNtStatusToWinError(status)); }
    static LsaString String(string value) => new() { Length = checked((ushort)(value.Length * 2)), MaximumLength = checked((ushort)((value.Length + 1) * 2)), Buffer = Marshal.StringToHGlobalUni(value) };
    static IntPtr Open(uint access) { var attributes = new LsaAttributes { Length = (uint)Marshal.SizeOf<LsaAttributes>() }; Check(LsaOpenPolicy(IntPtr.Zero, ref attributes, access, out var handle)); return handle; }
    internal static bool SecretExists()
    {
        var policy = Open(4); var key = String("DefaultPassword"); IntPtr data = IntPtr.Zero;
        try { var status = LsaRetrievePrivateData(policy, ref key, out data); if (status == 0xC0000034) return false; Check(status); return true; }
        finally { if (data != IntPtr.Zero) LsaFreeMemory(data); Marshal.FreeHGlobal(key.Buffer); LsaClose(policy); }
    }
    internal static void StoreSecret(string? password)
    {
        var policy = Open(32); var key = String("DefaultPassword"); LsaString secret = default; IntPtr data = IntPtr.Zero;
        try
        {
            if (password is not null) { secret = String(password); data = Marshal.AllocHGlobal(Marshal.SizeOf<LsaString>()); Marshal.StructureToPtr(secret, data, false); }
            Check(LsaStorePrivateData(policy, ref key, data));
        }
        finally { if (secret.Buffer != IntPtr.Zero) Marshal.ZeroFreeGlobalAllocUnicode(secret.Buffer); if (data != IntPtr.Zero) Marshal.FreeHGlobal(data); Marshal.FreeHGlobal(key.Buffer); LsaClose(policy); }
    }
}
