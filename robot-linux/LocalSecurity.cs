using System.Security.Cryptography;
using System.Text.Json;
using System.Text.Json.Nodes;
namespace ManagedRobot;
public static class LocalSecurity
{
    public static void ProtectDirectory(string path)
    {
        var full = PathPolicy.Lexical(path, ["/"]);
        if (!OperatingSystem.IsLinux()) throw new PlatformNotSupportedException("Linux state protection requires Linux");
        LinuxNative.ProtectDirectory(full);
    }
    static byte[] Read(string path) { using var h = LinuxNative.Open(path); using var stream = new FileStream(h, FileAccess.Read); if (stream.Length > 65536) throw new PolicyException("Secret exceeds size limit"); using var buffer = new MemoryStream(); stream.CopyTo(buffer); return buffer.ToArray(); }
    static void Save(string target, byte[] bytes)
    {
        var temp = target + "." + Guid.NewGuid().ToString("N");
        using (var h = LinuxNative.Open(temp, write: true, createNew: true))
        using (var stream = new FileStream(h, FileAccess.ReadWrite)) { stream.Write(bytes); stream.Flush(true); }
        try { File.Move(temp, target, true); } finally { if (File.Exists(temp)) File.Delete(temp); }
    }
    public static DeviceIdentity? LoadIdentity(string directory)
    {
        var target = Path.Combine(directory, "identity.bin");
        return !File.Exists(target) ? null : JsonSerializer.Deserialize<DeviceIdentity>(Read(target), Wire.Json) ?? throw new PolicyException("Invalid stored identity");
    }
    public static void SaveIdentity(string directory, DeviceIdentity identity)
    {
        using var rsa = RSA.Create(); rsa.ImportFromPem(identity.SigningPublicKey);
        if (rsa.KeySize < 2048 || string.IsNullOrEmpty(identity.DeviceToken) || string.IsNullOrEmpty(identity.RobotId)) throw new PolicyException("Invalid enrollment identity");
        ProtectDirectory(directory); Save(Path.Combine(directory, "identity.bin"), JsonSerializer.SerializeToUtf8Bytes(identity, Wire.Json));
    }
    public static void ClearEnrollmentToken(string? path)
    {
        if (path is null || !File.Exists(path)) return;
        var node = JsonNode.Parse(Read(path))!.AsObject(); node.Remove("EnrollmentToken");
        Save(path, JsonSerializer.SerializeToUtf8Bytes(node, new JsonSerializerOptions { WriteIndented = true }));
    }
}
