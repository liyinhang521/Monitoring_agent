using System.Text.Json;
namespace ManagedRobot;
public sealed class RepairObservation
{
    public DateTimeOffset? StartedAt { get; set; }
    public DateTimeOffset? NextAt { get; set; }
    public int Successes { get; set; }
    public bool Completed { get; set; }
    public bool Failed { get; set; }
    public string? BootId { get; set; }
    public void Record(DateTimeOffset started, DateTimeOffset finished, string outcome, List<ToolResult> results)
    {
        if (Completed || Failed) return;
        if (outcome != "success" || finished < started || results.Count == 0 || results.Any(r => r.Tool == "computer.reboot")) { Failed = true; return; }
        foreach (var result in results.Where(r => r.Tool == "cpu.sample"))
        {
            try
            {
                var sample = result.Data.Deserialize<CpuSample>(Wire.Json)!;
                if (sample is null || !double.IsFinite(sample.Value) || sample.Value is < 0 or > 100 || sample.Unit != "%" || sample.WindowSeconds is < .9 or > 31 || sample.CollectedAt < started || sample.CollectedAt > finished.AddSeconds(1) || sample.WindowSeconds > (finished - started).TotalSeconds + .5 || string.IsNullOrEmpty(sample.BootId) || BootId is not null && BootId != sample.BootId) { Failed = true; return; }
                BootId = sample.BootId;
            }
            catch (JsonException) { Failed = true; return; }
        }
        StartedAt ??= started; Successes++; NextAt = finished.AddSeconds(15);
        Completed = Successes >= 3 && finished - StartedAt >= TimeSpan.FromSeconds(30);
    }
}
