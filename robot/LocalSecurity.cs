using System.Security.AccessControl;
using System.Security.Cryptography;
using System.Security.Principal;
using System.Text.Json;
using System.Text.Json.Nodes;
namespace ManagedRobot;

public static class LocalSecurity
{
    public static void ProtectDirectory(string path)
    {
        if (!System.IO.Path.IsPathFullyQualified(path) || path.StartsWith("\\\\")) throw new PolicyException("StateDirectory must be absolute local path");
        Directory.CreateDirectory(path);
        var current = new DirectoryInfo(path);
        for (var ancestor = current; ancestor is not null; ancestor = ancestor.Parent)
            if ((ancestor.Attributes & FileAttributes.ReparsePoint) != 0) throw new PolicyException("StateDirectory reparse points prohibited");
        var security = new DirectorySecurity(); security.SetAccessRuleProtection(true, false);
        var principals = new[] { new SecurityIdentifier(WellKnownSidType.LocalSystemSid, null), new SecurityIdentifier(WellKnownSidType.BuiltinAdministratorsSid, null), WindowsIdentity.GetCurrent().User! };
        foreach (var principal in principals.Distinct()) security.AddAccessRule(new FileSystemAccessRule(principal, FileSystemRights.FullControl, InheritanceFlags.ContainerInherit | InheritanceFlags.ObjectInherit, PropagationFlags.None, AccessControlType.Allow));
        current.SetAccessControl(security);
    }
    public static DeviceIdentity? LoadIdentity(string directory)
    {
        var path = System.IO.Path.Combine(directory, "identity.bin"); if (!File.Exists(path)) return null;
        var bytes = ProtectedData.Unprotect(File.ReadAllBytes(path), null, DataProtectionScope.LocalMachine);
        return JsonSerializer.Deserialize<DeviceIdentity>(bytes, Wire.Json) ?? throw new PolicyException("Invalid stored identity");
    }
    public static void SaveIdentity(string directory, DeviceIdentity identity)
    {
        using var rsa = RSA.Create(); rsa.ImportFromPem(identity.SigningPublicKey); if (rsa.KeySize < 2048 || identity.RobotId.Length == 0 || identity.DeviceToken.Length == 0) throw new PolicyException("Invalid enrollment response");
        var bytes = ProtectedData.Protect(JsonSerializer.SerializeToUtf8Bytes(identity, Wire.Json), null, DataProtectionScope.LocalMachine);
        var target = System.IO.Path.Combine(directory, "identity.bin"); var temp = target + ".new";
        using (var stream = new FileStream(temp, FileMode.Create, FileAccess.Write, FileShare.None)) { stream.Write(bytes); stream.Flush(true); }
        File.Move(temp, target, true);
    }
    public static void ClearEnrollmentToken(string? configPath)
    {
        if (configPath is null || !File.Exists(configPath)) return;
        var node = JsonNode.Parse(File.ReadAllText(configPath))!.AsObject(); node.Remove("EnrollmentToken");
        var temp = configPath + ".new";
        using (var stream = new FileStream(temp, FileMode.Create, FileAccess.Write, FileShare.None))
        using (var writer = new StreamWriter(stream)) { writer.Write(node.ToJsonString(new() { WriteIndented = true })); writer.Flush(); stream.Flush(true); }
        // Retain the exact ACL and use same-directory replacement. ReplaceFile can fail
        // while merging metadata on protected deployment directories.
        var acl = new FileInfo(configPath).GetAccessControl();
        new FileInfo(temp).SetAccessControl(acl);
        File.Move(temp, configPath, true);
    }
}
