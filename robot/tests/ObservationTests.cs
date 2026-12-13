using ManagedRobot;
using Xunit;
namespace Robot.Tests;
public class ObservationTests
{
    readonly DateTimeOffset now = DateTimeOffset.Parse("2026-12-10T06:00:00Z");
    [Fact] public void ThreeWindowsWithinTwoSecondsCannotPromoteRepair()
    {
        var gate = new RepairObservation();
        for (int i = 0; i < 3; i++) gate.Record(now.AddSeconds(i), now.AddSeconds(i + 1), "success", [Cpu(i + 1)]);
        Assert.False(gate.Completed);
        gate.Record(now.AddSeconds(30), now.AddSeconds(31), "success", [Cpu(31)]);
        Assert.True(gate.Completed);
    }
    [Fact] public void TwoValidWindowsOverThirtySecondsStillCannotPromoteRepair()
    {
        var gate = new RepairObservation(); gate.Record(now, now.AddSeconds(1), "success", [Cpu(1)]);
        gate.Record(now.AddSeconds(30), now.AddSeconds(31), "success", [Cpu(31)]);
        Assert.False(gate.Completed); Assert.Equal(2, gate.Successes);
    }
    [Fact] public void StaleCpuObservationAndFailedRunNeverPromoteRepair()
    {
        var gate = new RepairObservation(); gate.Record(now, now.AddSeconds(1), "success", [Cpu(-60)]);
        Assert.True(gate.Failed); Assert.False(gate.Completed);
        gate = new(); gate.Record(now, now.AddSeconds(1), "error", []); Assert.True(gate.Failed);
    }
    [Fact] public void ObservationEvidenceAndBudgetStatePersistAcrossServiceRecreation()
    {
        using var temp = new TempDirectory(); var gate = new RepairObservation(); gate.Record(now, now.AddSeconds(1), "success", [Cpu(1)]);
        using (var store = new StateStore(temp.Path)) store.Set("observation:t:2", System.Text.Json.JsonSerializer.Serialize(gate, Wire.Json));
        using (var store = new StateStore(temp.Path))
        {
            var restored = System.Text.Json.JsonSerializer.Deserialize<RepairObservation>(store.Get("observation:t:2")!, Wire.Json)!;
            Assert.Equal(1, restored.Successes); Assert.False(restored.Completed); Assert.Equal(now, restored.StartedAt);
        }
    }
    ToolResult Cpu(int at) => new("cpu.sample", Wire.Element(new CpuSample(25, "%", now.AddSeconds(at), 1, "boot")));
}
