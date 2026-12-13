namespace ManagedRobot;
public sealed record TriggerSignal(CpuSample? Cpu = null, string? EventKey = null, string? ServiceStatus = null, string? ResultOutcome = null, DateTimeOffset? EventAt = null);
public static class TriggerEngine
{
    public static string? Evaluate(TriggerDefinition d, TriggerCheckpoint cp, DateTimeOffset now, TriggerSignal signal)
    {
        bool cooling = cp.LastFireAt.HasValue && now < cp.LastFireAt.Value.AddSeconds(d.CooldownSeconds);
        switch (d.Type)
        {
            case "interval":
                cp.NextFireAt ??= now;
                if (now < cp.NextFireAt) return null;
                var slot = cp.NextFireAt.Value;
                long missed = (long)((now - slot).TotalSeconds / d.IntervalSeconds);
                cp.NextFireAt = slot.AddSeconds((missed + 1) * d.IntervalSeconds);
                return cooling ? null : "interval:" + slot.AddSeconds(missed * d.IntervalSeconds).ToUniversalTime().ToString("O");
            case "daily":
                var zone = TimeZoneInfo.FindSystemTimeZoneById(d.Timezone); var local = TimeZoneInfo.ConvertTime(now, zone);
                var time = TimeOnly.ParseExact(d.TimeOfDay!, "HH:mm");
                var scheduled = DateTime.SpecifyKind(local.Date + time.ToTimeSpan(), DateTimeKind.Unspecified);
                if (zone.IsInvalidTime(scheduled) || zone.IsAmbiguousTime(scheduled)) return null;
                var utc = new DateTimeOffset(TimeZoneInfo.ConvertTimeToUtc(scheduled, zone), TimeSpan.Zero);
                var key = "daily:" + utc.ToString("O");
                cp.NextFireAt = utc > now ? utc : utc.AddDays(1);
                if (now < utc || now >= utc.AddMinutes(1) || cp.LastEventKey == key) return null;
                cp.LastEventKey = key; return cooling ? null : key;
            case "condition":
                var sample = signal.Cpu;
                if (sample is null || sample.Unit != "%" || !double.IsFinite(sample.Value) || sample.Value is < 0 or > 100 || sample.WindowSeconds is < .1 or > 10 || sample.CollectedAt > now || now - sample.CollectedAt > TimeSpan.FromSeconds(3)) { cp.HighSince = null; return null; }
                if (cp.LastSampleAt.HasValue && sample.CollectedAt <= cp.LastSampleAt) return null;
                if (cp.LastSampleBootId is not null && cp.LastSampleBootId != sample.BootId) cp.HighSince = null;
                if (cp.LastSampleAt.HasValue && sample.CollectedAt - cp.LastSampleAt > TimeSpan.FromSeconds(Math.Max(3, sample.WindowSeconds * 2))) cp.HighSince = null;
                cp.LastSampleAt = sample.CollectedAt;
                cp.LastSampleBootId = sample.BootId;
                if (sample.Value <= d.RecoveryThreshold) { cp.Armed = true; cp.HighSince = null; return null; }
                if (sample.Value < d.Threshold) { cp.HighSince = null; return null; }
                if (!cp.Armed) return null;
                cp.HighSince ??= sample.CollectedAt;
                if (sample.CollectedAt - cp.HighSince < TimeSpan.FromSeconds(d.DurationSeconds) || cooling) return null;
                cp.Armed = false;
                return "condition:" + cp.HighSince.Value.ToString("O") + ":" + sample.BootId;
            case "file_change": case "task_result":
                if (signal.EventKey is null || signal.EventAt is null || signal.EventAt > now || now - signal.EventAt > TimeSpan.FromSeconds(60) || cp.LastEventKey == signal.EventKey) return null;
                cp.LastEventKey = signal.EventKey;
                return cooling || (d.Type == "task_result" && signal.ResultOutcome != d.Outcome) ? null : signal.EventKey;
            case "service_state":
                if (signal.ServiceStatus is null) return null;
                bool entered = !string.Equals(cp.LastServiceStatus, d.TargetStatus, StringComparison.OrdinalIgnoreCase) && string.Equals(signal.ServiceStatus, d.TargetStatus, StringComparison.OrdinalIgnoreCase);
                cp.LastServiceStatus = signal.ServiceStatus;
                return !entered || cooling ? null : "service:" + now.ToString("O") + ":" + signal.ServiceStatus;
            default: throw new PolicyException("Unsupported trigger");
        }
    }
}
