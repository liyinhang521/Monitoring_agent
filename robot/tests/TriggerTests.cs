using ManagedRobot;
using Xunit;
namespace Robot.Tests;
public class TriggerTests
{
    readonly DateTimeOffset now = DateTimeOffset.Parse("2026-12-10T06:00:00Z");
    [Fact] public void IntervalDoesNotReplayMissedSlots()
    {
        var cp = new TriggerCheckpoint(); var d = new TriggerDefinition { IntervalSeconds = 5 };
        Assert.NotNull(TriggerEngine.Evaluate(d, cp, now, new()));
        Assert.Null(TriggerEngine.Evaluate(d, cp, now.AddSeconds(1), new()));
        Assert.NotNull(TriggerEngine.Evaluate(d, cp, now.AddSeconds(31), new()));
        Assert.Equal(now.AddSeconds(35), cp.NextFireAt);
    }
    [Fact] public void CpuConditionRequiresFreshContinuousSamplesAndRecoveryBeforeRearm()
    {
        var cp = new TriggerCheckpoint(); var d = new TriggerDefinition { Type = "condition", Threshold = 80, RecoveryThreshold = 60, DurationSeconds = 2, CooldownSeconds = 10 };
        TriggerSignal Sample(double value, int at) => new(new(value, "%", now.AddSeconds(at), 1, "boot"));
        Assert.Null(TriggerEngine.Evaluate(d, cp, now, Sample(90, -30)));
        Assert.Null(TriggerEngine.Evaluate(d, cp, now, Sample(90, 0)));
        Assert.Null(TriggerEngine.Evaluate(d, cp, now.AddSeconds(1), Sample(90, 1)));
        Assert.NotNull(TriggerEngine.Evaluate(d, cp, now.AddSeconds(2), Sample(90, 2)));
        cp.LastFireAt = now.AddSeconds(2);
        Assert.Null(TriggerEngine.Evaluate(d, cp, now.AddSeconds(30), Sample(90, 30)));
        Assert.Null(TriggerEngine.Evaluate(d, cp, now.AddSeconds(31), Sample(50, 31)));
        Assert.Null(TriggerEngine.Evaluate(d, cp, now.AddSeconds(32), Sample(90, 32)));
        Assert.NotNull(TriggerEngine.Evaluate(d, cp, now.AddSeconds(34), Sample(90, 34)));
    }
    [Fact] public void DailyOccursOnceOnLocalDateAndEventDuplicatesSuppressed()
    {
        var cp = new TriggerCheckpoint(); var daily = new TriggerDefinition { Type = "daily", TimeOfDay = "14:00", Timezone = "Asia/Shanghai" };
        Assert.NotNull(TriggerEngine.Evaluate(daily, cp, now, new()));
        Assert.Null(TriggerEngine.Evaluate(daily, cp, now.AddSeconds(1), new()));
        var events = new TriggerDefinition { Type = "file_change" }; cp = new();
        Assert.NotNull(TriggerEngine.Evaluate(events, cp, now, new(EventKey: "event-1", EventAt: now)));
        Assert.Null(TriggerEngine.Evaluate(events, cp, now.AddSeconds(1), new(EventKey: "event-1", EventAt: now)));
    }
    [Fact] public void ServicePersistentFailureFiresOnlyOnEntry()
    {
        var cp = new TriggerCheckpoint(); var d = new TriggerDefinition { Type = "service_state", TargetStatus = "Stopped" };
        Assert.NotNull(TriggerEngine.Evaluate(d, cp, now, new(ServiceStatus: "Stopped")));
        Assert.Null(TriggerEngine.Evaluate(d, cp, now.AddSeconds(1), new(ServiceStatus: "Stopped")));
        Assert.Null(TriggerEngine.Evaluate(d, cp, now.AddSeconds(2), new(ServiceStatus: "Running")));
        Assert.NotNull(TriggerEngine.Evaluate(d, cp, now.AddSeconds(3), new(ServiceStatus: "Stopped")));
    }
    [Fact] public void DisabledTriggerCannotResurrectAfterNewerDefinitionOrOldSnapshot()
    {
        using var temp = new TempDirectory(); using var store = new StateStore(temp.Path);
        var a = new Assignment { Id = "a", LeaseUntil = now.AddMinutes(10) };
        var t = new RegisteredTrigger { Id = "t", AssignmentId = "a", RobotId = "r", ControlSeq = 2, DesiredState = "DISABLED" };
        store.ApplySnapshot(new("r", now, now.AddMinutes(1), [a], [t], []));
        store.ApplySnapshot(new("r", now.AddSeconds(1), now.AddMinutes(1), [a], [t with { Revision = 2, ControlSeq = 3, DesiredState = "ENABLED" }], []));
        Assert.Equal("DISABLED", Assert.Single(store.Triggers()).DesiredState);
        Assert.Throws<PolicyException>(() => store.ApplySnapshot(new("r", now.AddSeconds(-1), now.AddMinutes(1), [a], [], [])));
    }
    [Fact] public void ExplicitTaskStartAcceptsNewAssignmentWithoutRevivingStoppedIdentity()
    {
        using var temp = new TempDirectory(); using var store = new StateStore(temp.Path);
        var stopped = new Assignment { Id = "old", TaskId = "task", ControlSeq = 2, DesiredState = "STOPPED", LeaseUntil = now };
        var disabled = new RegisteredTrigger { Id = "old-trigger", AssignmentId = "old", RobotId = "r", DesiredState = "DISABLED" };
        store.ApplySnapshot(new("r", now, now.AddMinutes(1), [stopped], [disabled], []));
        var started = new Assignment { Id = "new", TaskId = "task", TaskRevision = 2, ControlSeq = 1, DesiredState = "RUNNING", LeaseUntil = now.AddMinutes(5) };
        var trigger = new RegisteredTrigger { Id = "new-trigger", AssignmentId = "new", TaskId = "task", RobotId = "r", DesiredState = "ENABLED", AuthorizationRef = "new:2" };
        store.ApplySnapshot(new("r", now.AddSeconds(1), now.AddMinutes(1), [stopped, started], [disabled, trigger], []));
        Assert.Equal("STOPPED", store.Assignments().Single(a => a.Id == "old").DesiredState);
        Assert.Equal("RUNNING", store.Assignments().Single(a => a.Id == "new").DesiredState);
        Assert.Equal("DISABLED", store.Triggers().Single(t => t.Id == "old-trigger").DesiredState);
        Assert.Equal("ENABLED", store.Triggers().Single(t => t.Id == "new-trigger").ReportedState);
    }
    [Fact] public void OccurrenceDedupOverlapAndCrashResultSurviveStoreReopen()
    {
        using var temp = new TempDirectory();
        var t = new RegisteredTrigger { Id = "t", AssignmentId = "a", Revision = 1 };
        using (var store = new StateStore(temp.Path))
        {
            Assert.NotNull(store.Reserve(t, "slot-1", now, new() { Armed = false, LastFireAt = now }));
            Assert.Null(store.Reserve(t, "slot-1", now, new()));
            Assert.Null(store.Reserve(t, "slot-2", now.AddSeconds(1), new()));
        }
        using (var store = new StateStore(temp.Path))
        {
            store.RecoverInterrupted(now.AddSeconds(2));
            Assert.Contains(store.Outbox(), e => e.Type == "execution_result" && e.Data.GetProperty("outcome").GetString() == "outcome_unknown");
            Assert.Null(store.Reserve(t, "slot-1", now.AddSeconds(3), new()));
            Assert.False(store.Checkpoint("t").Armed);
        }
    }
    [Fact] public void RepairBudgetPersistsAcrossRestartAndDoesNotResetWithNewTrigger()
    {
        using var temp = new TempDirectory();
        using (var store = new StateStore(temp.Path))
        {
            Assert.True(store.TryRepair("a", 1, now, false)); Assert.True(store.TryRepair("a", 1, now, false)); Assert.True(store.TryRepair("a", 1, now, false));
        }
        using (var store = new StateStore(temp.Path)) Assert.False(store.TryRepair("a", 1, now.AddSeconds(1), false));
    }
    [Fact] public void PauseCannotBeOverwrittenWithoutNewControlSequence()
    {
        using var temp = new TempDirectory(); using var store = new StateStore(temp.Path);
        var a = new Assignment { Id = "a", ControlSeq = 2, DesiredState = "PAUSED", LeaseUntil = now.AddMinutes(10) };
        var t = new RegisteredTrigger { Id = "t", AssignmentId = "a", ControlSeq = 2, DesiredState = "PAUSED" };
        store.ApplySnapshot(new("r", now, now.AddMinutes(1), [a], [t], []));
        store.ApplySnapshot(new("r", now.AddSeconds(1), now.AddMinutes(1), [a with { DesiredState = "RUNNING" }], [t with { DesiredState = "ENABLED" }], []));
        Assert.Equal("PAUSED", Assert.Single(store.Assignments()).DesiredState);
        Assert.Equal("PAUSED", Assert.Single(store.Triggers()).DesiredState);
    }
    [Fact] public void PendingCacheCapacityStopsNewStartsWithoutDroppingAudit()
    {
        using var temp = new TempDirectory(); using var store = new StateStore(temp.Path, 2048);
        store.QueueEvent(new("pending", "a", null, null, "execution_result", Wire.Element(new { evidence = new string('x', 3000) })));
        Assert.Throws<PolicyException>(() => store.Reserve(new() { Id = "t", AssignmentId = "a" }, "slot", now, new()));
        Assert.Equal("pending", Assert.Single(store.Outbox()).EventId);
    }
    [Fact] public void AcknowledgedPayloadMayBePrunedButOccurrenceDedupEvidenceRemains()
    {
        using var temp = new TempDirectory(); using var store = new StateStore(temp.Path, 4096);
        var trigger = new RegisteredTrigger { Id = "t", AssignmentId = "a" };
        var occurrence = store.Reserve(trigger, "slot", now, new())!;
        store.Start(occurrence); store.Complete(occurrence, "success", now, now, [new("process.list", Wire.Element(new { sample = new string('x', 3000) }))]);
        foreach (var value in store.Outbox()) store.Acknowledge(value.EventId);
        Assert.Null(store.LatestResult("a"));
        Assert.Null(store.Reserve(trigger, "slot", now.AddSeconds(5), new()));
    }
    [Fact] public void CpuDurationDoesNotCrossSystemBootBoundary()
    {
        var cp = new TriggerCheckpoint(); var d = new TriggerDefinition { Type = "condition", Threshold = 80, RecoveryThreshold = 60, DurationSeconds = 2 };
        Assert.Null(TriggerEngine.Evaluate(d, cp, now, new(new(90, "%", now, 1, "old-boot"))));
        Assert.Null(TriggerEngine.Evaluate(d, cp, now.AddSeconds(2), new(new(90, "%", now.AddSeconds(2), 1, "new-boot"))));
        Assert.NotNull(TriggerEngine.Evaluate(d, cp, now.AddSeconds(4), new(new(90, "%", now.AddSeconds(4), 1, "new-boot"))));
    }
    [Fact] public async Task AuthorizedFileDeletionIsAnEventRatherThanBufferOverflow()
    {
        using var temp = new TempDirectory(); var path = System.IO.Path.Combine(temp.Path, "delete.txt"); await File.WriteAllTextAsync(path, "fixture");
        using var source = new FileEventSource(temp.Path, "*.txt", [temp.Path]); File.Delete(path);
        TriggerSignal signal = new();
        for (int i = 0; i < 20 && signal.EventKey is null && !source.Overflowed; i++) { await Task.Delay(50); signal = source.Take(); }
        Assert.False(source.Overflowed); Assert.NotNull(signal.EventKey);
    }
    [Fact] public void AcknowledgedReadLedgerReclaimsOldEntriesButWatermarkStillRejectsOldSlots()
    {
        using var temp = new TempDirectory(); var clock = new FakeTime(now); using var store = new StateStore(temp.Path, maxOccurrences: 2, time: clock);
        var trigger = new RegisteredTrigger { Id = "t", AssignmentId = "a", Definition = new() { Script = new(1, [new("cpu.sample", Wire.Element(new { window_seconds = 1 }))]) } };
        for (int i = 0; i < 2; i++)
        {
            var at = now.AddSeconds(i * 5); var occurrence = store.Reserve(trigger, "interval:" + at.ToString("O"), at, new() { NextFireAt = at.AddSeconds(5) })!;
            store.Start(occurrence); store.Complete(occurrence, "success", at, at.AddSeconds(1), [new("cpu.sample", Wire.Element(new CpuSample(10, "%", at.AddSeconds(1), 1, "boot")))]);
            foreach (var value in store.Outbox()) store.Acknowledge(value.EventId);
        }
        clock.Advance(TimeSpan.FromHours(1) + TimeSpan.FromSeconds(10));
        Assert.NotNull(store.Reserve(trigger, "interval:" + clock.GetUtcNow().ToString("O"), clock.GetUtcNow(), new()));
        Assert.Null(store.Reserve(trigger, "interval:" + now.ToString("O"), clock.GetUtcNow(), new()));
    }
    [Fact] public void UnknownOrUnacknowledgedLedgerCannotBeReclaimedToAllowNewExecution()
    {
        using var temp = new TempDirectory(); var clock = new FakeTime(now); using var store = new StateStore(temp.Path, maxOccurrences: 1, time: clock);
        var trigger = new RegisteredTrigger { Id = "t", AssignmentId = "a", Definition = new() { Script = new(1, [new("cpu.sample", Wire.Element(new { window_seconds = 1 }))]) } };
        var occurrence = store.Reserve(trigger, "interval:" + now.ToString("O"), now, new())!;
        store.Complete(occurrence, "outcome_unknown", now, now.AddSeconds(1), []);
        foreach (var value in store.Outbox()) store.Acknowledge(value.EventId);
        clock.Advance(TimeSpan.FromHours(2));
        Assert.Throws<PolicyException>(() => store.Reserve(trigger, "new-slot", clock.GetUtcNow(), new()));
    }
}
