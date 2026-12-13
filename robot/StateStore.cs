using Microsoft.Data.Sqlite;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
namespace ManagedRobot;
public sealed class StateStore : IDisposable
{
    readonly SqliteConnection connection; readonly object gate = new(); readonly long cacheLimit; readonly string databasePath; readonly int occurrenceLimit; readonly TimeProvider clock;
    public StateStore(string directory, long maxCacheBytes = 200L * 1024 * 1024, int maxOccurrences = 100000, TimeProvider? time = null)
    {
        Directory.CreateDirectory(directory);
        if (maxCacheBytes < 1024) throw new PolicyException("Cache quota must be at least 1024 bytes");
        cacheLimit = maxCacheBytes; databasePath = System.IO.Path.Combine(directory, "robot.db"); bool newDatabase = !File.Exists(databasePath);
        occurrenceLimit = maxOccurrences >= 1 ? maxOccurrences : throw new PolicyException("Occurrence limit must be positive"); clock = time ?? TimeProvider.System;
        connection = new SqliteConnection(new SqliteConnectionStringBuilder { DataSource = databasePath, Pooling = false }.ToString()); connection.Open();
        if (newDatabase) Execute("PRAGMA auto_vacuum=INCREMENTAL;");
        Execute("PRAGMA journal_mode=WAL; PRAGMA synchronous=FULL; PRAGMA foreign_keys=ON; PRAGMA busy_timeout=5000; PRAGMA journal_size_limit=4194304;");
        Execute("""
            CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS assignments (id TEXT PRIMARY KEY, json TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS triggers (id TEXT PRIMARY KEY, json TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS checkpoints (id TEXT PRIMARY KEY, json TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS occurrences (id TEXT PRIMARY KEY, trigger_id TEXT NOT NULL, assignment_id TEXT NOT NULL, revision INTEGER NOT NULL, evidence_key TEXT NOT NULL, scheduled_at TEXT NOT NULL, state TEXT NOT NULL, execution_id TEXT NOT NULL, result TEXT, UNIQUE(trigger_id,revision,evidence_key));
            CREATE TABLE IF NOT EXISTS outbox (event_id TEXT PRIMARY KEY, json TEXT NOT NULL, created_at TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS repairs (assignment_id TEXT NOT NULL, revision INTEGER NOT NULL, at TEXT NOT NULL, runtime INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS candidates (id TEXT PRIMARY KEY, assignment_id TEXT NOT NULL, revision INTEGER NOT NULL, base_revision INTEGER NOT NULL, definition TEXT NOT NULL, registered INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS operations (id TEXT PRIMARY KEY, json TEXT NOT NULL);
            """);
        using (var columnQuery = Command("PRAGMA table_info(occurrences)"))
        {
            bool present = false; using (var reader = columnQuery.ExecuteReader()) while (reader.Read()) if (reader.GetString(1) == "write_action") present = true;
            if (!present) Execute("ALTER TABLE occurrences ADD COLUMN write_action INTEGER NOT NULL DEFAULT 1");
        }
    }
    SqliteCommand Command(string sql, params object?[] args)
    {
        var command = connection.CreateCommand(); command.CommandText = sql;
        for (int i = 0; i < args.Length; i++) command.Parameters.AddWithValue("$" + i, args[i] ?? DBNull.Value);
        return command;
    }
    int Execute(string sql, params object?[] args) { using var c = Command(sql, args); return c.ExecuteNonQuery(); }
    object? Scalar(string sql, params object?[] args) { using var c = Command(sql, args); return c.ExecuteScalar(); }
    List<T> JsonRows<T>(string sql, params object?[] args)
    {
        using var c = Command(sql, args); using var r = c.ExecuteReader(); var rows = new List<T>();
        while (r.Read()) rows.Add(JsonSerializer.Deserialize<T>(r.GetString(0), Wire.Json)!); return rows;
    }
    static string Json(object value) => JsonSerializer.Serialize(value, Wire.Json);
    public static string StableId(string key)
    {
        var bytes = SHA256.HashData(Encoding.UTF8.GetBytes(key)); return new Guid(bytes[..16]).ToString();
    }
    public string? Get(string key) { lock (gate) return Scalar("SELECT value FROM kv WHERE key=$0", key) as string; }
    public void Set(string key, string value) { lock (gate) Execute("INSERT INTO kv VALUES($0,$1) ON CONFLICT(key) DO UPDATE SET value=excluded.value", key, value); }
    public Dictionary<string, string> AgentResults()
    {
        lock (gate)
        {
            using var c = Command("SELECT key,value FROM kv WHERE key LIKE 'agent-result:%'");
            using var r = c.ExecuteReader(); var result = new Dictionary<string, string>();
            while (r.Read()) result[r.GetString(0)[13..]] = r.GetString(1);
            return result;
        }
    }
    public void AcknowledgeAgentResult(string id) { lock (gate) Execute("DELETE FROM kv WHERE key=$0 OR key=$1", "agent-result:" + id, "agent-started:" + id); }
    public void ApplySnapshot(Snapshot snapshot)
    {
        lock (gate)
        {
            var oldIssue = Get("issued_at");
            if (oldIssue is not null && snapshot.IssuedAt < DateTimeOffset.Parse(oldIssue)) throw new PolicyException("Replayed older signed snapshot");
            using var tx = connection.BeginTransaction();
            foreach (var a in snapshot.Assignments)
            {
                var old = JsonRows<Assignment>("SELECT json FROM assignments WHERE id=$0", a.Id).FirstOrDefault();
                if (old is not null && (a.ControlSeq < old.ControlSeq || a.TaskRevision < old.TaskRevision || Authorization.Terminal(old.DesiredState) || a.ControlSeq == old.ControlSeq && a.DesiredState != old.DesiredState)) continue;
                Execute("INSERT INTO assignments VALUES($0,$1) ON CONFLICT(id) DO UPDATE SET json=excluded.json", a.Id, Json(a));
            }
            foreach (var t in snapshot.Triggers)
            {
                var old = JsonRows<RegisteredTrigger>("SELECT json FROM triggers WHERE id=$0", t.Id).FirstOrDefault();
                if (old is not null && (t.ControlSeq < old.ControlSeq || t.Revision < old.Revision || Authorization.Terminal(old.DesiredState) || t.ControlSeq == old.ControlSeq && t.DesiredState != old.DesiredState)) continue;
                var a = JsonRows<Assignment>("SELECT json FROM assignments WHERE id=$0", t.AssignmentId).FirstOrDefault();
                string reported = Authorization.Active(t.DesiredState) ? "ENABLED" : t.DesiredState.ToUpperInvariant();
                if (a is null || !Authorization.Active(a.DesiredState)) reported = a?.DesiredState.ToUpperInvariant() == "PAUSED" ? "PAUSED" : "DISABLED";
                Execute("INSERT INTO triggers VALUES($0,$1) ON CONFLICT(id) DO UPDATE SET json=excluded.json", t.Id, Json(t with { ReportedState = reported }));
                Execute("DELETE FROM candidates WHERE id=$0 AND base_revision<$1", t.Id, t.Revision);
            }
            foreach (var a in Assignments().Where(a => !snapshot.Assignments.Any(s => s.Id == a.Id)))
                Execute("UPDATE assignments SET json=$1 WHERE id=$0", a.Id, Json(a with { DesiredState = "STOPPED" }));
            foreach (var t in Triggers().Where(t => !snapshot.Triggers.Any(s => s.Id == t.Id)))
                Execute("UPDATE triggers SET json=$1 WHERE id=$0", t.Id, Json(t with { DesiredState = "DISABLED", ReportedState = "DISABLED" }));
            Set("issued_at", snapshot.IssuedAt.ToUniversalTime().ToString("O")); tx.Commit();
        }
    }
    public List<Assignment> Assignments() { lock (gate) return JsonRows<Assignment>("SELECT json FROM assignments ORDER BY id"); }
    public List<RegisteredTrigger> Triggers() { lock (gate) return JsonRows<RegisteredTrigger>("SELECT json FROM triggers ORDER BY id"); }
    public TriggerCheckpoint Checkpoint(string triggerId) { lock (gate) return JsonRows<TriggerCheckpoint>("SELECT json FROM checkpoints WHERE id=$0", triggerId).FirstOrDefault() ?? new(); }
    public void SaveCheckpoint(string id, TriggerCheckpoint checkpoint) { lock (gate) Execute("INSERT INTO checkpoints VALUES($0,$1) ON CONFLICT(id) DO UPDATE SET json=excluded.json", id, Json(checkpoint)); }
    public void SaveCheckpointAndEvent(string id, TriggerCheckpoint checkpoint, RobotEvent value)
    {
        lock (gate)
        {
            using var transaction = connection.BeginTransaction();
            SaveCheckpoint(id, checkpoint); QueueEvent(value); transaction.Commit();
        }
    }
    public Occurrence? Reserve(RegisteredTrigger t, string evidence, DateTimeOffset now, TriggerCheckpoint cp, CpuSample? cpuEvidence = null, string executionPhase = "normal")
    {
        lock (gate)
        {
            TrimAcknowledgedPayloads();
            PruneReadLedger();
            var watermark = Get("watermark:" + t.Id + ":" + t.Revision);
            if (watermark is not null && EvidenceTime(evidence) is DateTimeOffset evidenceAt && evidenceAt <= DateTimeOffset.Parse(watermark)) return null;
            if (PayloadBytes() >= cacheLimit || FileBytes() >= cacheLimit + 16L * 1024 * 1024 || Convert.ToInt64(Scalar("SELECT COUNT(*) FROM outbox")) >= 10000 || Convert.ToInt64(Scalar("SELECT COUNT(*) FROM occurrences")) >= occurrenceLimit) throw new PolicyException("Durable cache or audit capacity reached; no new execution");
            if (Scalar("SELECT id FROM occurrences WHERE trigger_id=$0 AND revision=$1 AND evidence_key=$2", t.Id, t.Revision, evidence) is not null) return null;
            using var tx = connection.BeginTransaction();
            bool overlap = Scalar("SELECT id FROM occurrences WHERE trigger_id=$0 AND state IN ('reserved','executing') LIMIT 1", t.Id) is not null;
            var id = StableId(t.Id + ":" + t.Revision + ":" + evidence); var executionId = StableId("execution:" + id);
            var occurrence = new Occurrence(id, t.Id, t.AssignmentId, t.Revision, evidence, now, overlap ? "skipped" : "reserved", executionId);
            bool writeAction = t.Definition.Script.Steps.Count == 0 || t.Definition.Script.Steps.Any(s => Authorization.Writes(s.Tool));
            Execute("INSERT INTO occurrences(id,trigger_id,assignment_id,revision,evidence_key,scheduled_at,state,execution_id,write_action) VALUES($0,$1,$2,$3,$4,$5,$6,$7,$8)", id, t.Id, t.AssignmentId, t.Revision, evidence, now.ToString("O"), occurrence.State, executionId, writeAction ? 1 : 0);
            if (overlap) { var saved = Checkpoint(t.Id); cp.Armed = saved.Armed; cp.LastFireAt = saved.LastFireAt; }
            else cp.LastFireAt = now;
            SaveCheckpoint(t.Id, cp);
            QueueEvent(new(StableId("fired:" + id), t.AssignmentId, t.Id, id, overlap ? "trigger_skipped" : "trigger_fired", Wire.Element(new { revision = t.Revision, control_seq = t.ControlSeq, evidence_key = evidence, reason = overlap ? "overlap" : "due", execution_id = executionId, fired_at = now.ToUniversalTime(), cpu = cpuEvidence, value = cpuEvidence?.Value, collected_at = cpuEvidence?.CollectedAt, execution_phase = executionPhase })));
            tx.Commit(); return overlap ? null : occurrence;
        }
    }
    public bool Start(Occurrence o) { lock (gate) return Execute("UPDATE occurrences SET state='executing' WHERE id=$0 AND state='reserved'", o.Id) == 1; }
    public void Complete(Occurrence o, string outcome, DateTimeOffset started, DateTimeOffset finished, List<ToolResult> results, string? error = null, string executionPhase = "normal", long? controlSeq = null)
    {
        lock (gate)
        {
            using var tx = connection.BeginTransaction();
            var data = Wire.Element(new { revision = o.Revision, control_seq = controlSeq, execution_id = o.ExecutionId, started_at = started, finished_at = finished, outcome, tool_results = results, error, execution_phase = executionPhase });
            if (Encoding.UTF8.GetByteCount(data.GetRawText()) > 262144)
            {
                outcome = "error";
                data = Wire.Element(new { revision = o.Revision, control_seq = controlSeq, execution_id = o.ExecutionId, started_at = started, finished_at = finished, outcome, tool_results = Array.Empty<ToolResult>(), error = "Managed output exceeded 256 KiB; payload withheld", execution_phase = executionPhase });
            }
            Execute("UPDATE occurrences SET state=$1,result=$2 WHERE id=$0", o.Id, outcome, data.GetRawText());
            var cp = Checkpoint(o.TriggerId); cp.LastOutcome = outcome; SaveCheckpoint(o.TriggerId, cp);
            QueueEvent(new(StableId("result:" + o.Id), o.AssignmentId, o.TriggerId, o.Id, "execution_result", data)); tx.Commit();
        }
    }
    public void RecoverInterrupted(DateTimeOffset now)
    {
        lock (gate)
        {
            using var c = Command("SELECT id,trigger_id,assignment_id,revision,evidence_key,scheduled_at,state,execution_id FROM occurrences WHERE state IN ('reserved','executing')");
            var interrupted = new List<Occurrence>();
            using (var r = c.ExecuteReader()) while (r.Read()) interrupted.Add(new(r.GetString(0), r.GetString(1), r.GetString(2), r.GetInt32(3), r.GetString(4), DateTimeOffset.Parse(r.GetString(5)), r.GetString(6), r.GetString(7)));
            foreach (var o in interrupted) Complete(o, "outcome_unknown", o.ScheduledAt, now, [], "Service interrupted; operation not replayed");
        }
    }
    long PayloadBytes() => Convert.ToInt64(Scalar("SELECT COALESCE((SELECT SUM(length(CAST(json AS BLOB))) FROM outbox),0)+COALESCE((SELECT SUM(length(CAST(result AS BLOB))) FROM occurrences),0)"));
    long FileBytes() => new FileInfo(databasePath).Length + (File.Exists(databasePath + "-wal") ? new FileInfo(databasePath + "-wal").Length : 0);
    static DateTimeOffset? EvidenceTime(string evidence)
    {
        if (!(evidence.StartsWith("interval:") || evidence.StartsWith("daily:") || evidence.StartsWith("condition:"))) return null;
        var text = evidence[(evidence.IndexOf(':') + 1)..];
        if (text.Length > 33) text = text[..33];
        return DateTimeOffset.TryParse(text, out var at) ? at : null;
    }
    void PruneReadLedger()
    {
        var eligible = new List<(string Id, string Trigger, int Revision, DateTimeOffset At)>();
        using (var query = Command("""
            SELECT o.id,o.trigger_id,o.revision,o.scheduled_at FROM occurrences o
            JOIN checkpoints p ON p.id=o.trigger_id
            WHERE o.write_action=0 AND o.state IN ('success','error','skipped')
            AND julianday(o.scheduled_at)<julianday($0)
            AND julianday(json_extract(p.json,'$.last_fire_at'))>=julianday(o.scheduled_at)
            AND NOT EXISTS(SELECT 1 FROM outbox b WHERE json_extract(b.json,'$.occurrence_id')=o.id)
            ORDER BY o.scheduled_at LIMIT 1000
            """, clock.GetUtcNow().AddHours(-1).ToString("O")))
        using (var reader = query.ExecuteReader()) while (reader.Read()) eligible.Add((reader.GetString(0), reader.GetString(1), reader.GetInt32(2), DateTimeOffset.Parse(reader.GetString(3))));
        if (eligible.Count == 0) return;
        using (var transaction = connection.BeginTransaction())
        {
            foreach (var row in eligible)
            {
                var key = "watermark:" + row.Trigger + ":" + row.Revision; var existing = Get(key);
                if (existing is null || DateTimeOffset.Parse(existing) < row.At) Set(key, row.At.ToString("O"));
                Execute("DELETE FROM occurrences WHERE id=$0", row.Id);
            }
            transaction.Commit();
        }
        Execute("PRAGMA incremental_vacuum(256); PRAGMA wal_checkpoint(TRUNCATE);");
    }
    void TrimAcknowledgedPayloads()
    {
        long bytes = Convert.ToInt64(Scalar("SELECT COALESCE(SUM(length(CAST(result AS BLOB))),0) FROM occurrences WHERE result IS NOT NULL"));
        if (bytes < cacheLimit / 4) return;
        var candidates = new List<(string Id, long Bytes)>();
        using (var c = Command("SELECT id,length(CAST(result AS BLOB)) FROM occurrences o WHERE result IS NOT NULL AND state IN ('success','error') AND instr(result,'computer.reboot')=0 AND NOT EXISTS(SELECT 1 FROM outbox b WHERE json_extract(b.json,'$.occurrence_id')=o.id AND json_extract(b.json,'$.type')='execution_result') ORDER BY scheduled_at"))
        using (var r = c.ExecuteReader()) while (r.Read()) candidates.Add((r.GetString(0), r.GetInt64(1)));
        foreach (var candidate in candidates)
        {
            if (bytes < cacheLimit / 4) break;
            Execute("UPDATE occurrences SET result=NULL WHERE id=$0", candidate.Id); bytes -= candidate.Bytes;
        }
        // Payload cleanup never deletes occurrence IDs, tombstones, controls, repairs or operation evidence.
        Execute("PRAGMA incremental_vacuum(256); PRAGMA wal_checkpoint(TRUNCATE);");
    }
    public void QueueEvent(RobotEvent value)
    {
        lock (gate)
        {
            if (Scalar("SELECT event_id FROM outbox WHERE event_id=$0", value.EventId) is not null) return;
            var json = Json(value);
            if (PayloadBytes() + Encoding.UTF8.GetByteCount(json) > cacheLimit + 1024 * 1024) throw new PolicyException("Audit emergency reserve exhausted; no reliable new execution");
            Execute("INSERT OR IGNORE INTO outbox VALUES($0,$1,$2)", value.EventId, json, DateTimeOffset.UtcNow.ToString("O"));
        }
    }
    public List<RobotEvent> Outbox(int limit = 100) { lock (gate) return JsonRows<RobotEvent>("SELECT json FROM outbox ORDER BY created_at,event_id LIMIT $0", limit); }
    public void Acknowledge(string eventId) { lock (gate) { Execute("DELETE FROM outbox WHERE event_id=$0", eventId); TrimAcknowledgedPayloads(); PruneReadLedger(); } }
    public bool TryRepair(string assignmentId, int taskRevision, DateTimeOffset now, bool runtime)
    {
        lock (gate)
        {
            var lower = runtime ? now.AddHours(-24).ToString("O") : DateTimeOffset.MinValue.ToString("O");
            var count = Convert.ToInt64(Scalar("SELECT COUNT(*) FROM repairs WHERE assignment_id=$0 AND revision=$1 AND runtime=$2 AND at>$3", assignmentId, taskRevision, runtime ? 1 : 0, lower));
            if (count >= (runtime ? 6 : 3)) return false;
            if (!runtime)
            {
                var first = Scalar("SELECT MIN(at) FROM repairs WHERE assignment_id=$0 AND revision=$1 AND runtime=0", assignmentId, taskRevision) as string;
                if (first is not null && now - DateTimeOffset.Parse(first) > TimeSpan.FromMinutes(5)) return false;
            }
            if (runtime && count is > 0 && count % 3 == 0)
            {
                var last = Scalar("SELECT MAX(at) FROM repairs WHERE assignment_id=$0 AND revision=$1 AND runtime=1", assignmentId, taskRevision) as string;
                if (last is not null && now - DateTimeOffset.Parse(last) < TimeSpan.FromMinutes(30)) return false;
            }
            Execute("INSERT INTO repairs VALUES($0,$1,$2,$3)", assignmentId, taskRevision, now.ToString("O"), runtime ? 1 : 0); return true;
        }
    }
    public string? OccurrenceState(string triggerId, int revision, string evidence) { lock (gate) return Scalar("SELECT state FROM occurrences WHERE trigger_id=$0 AND revision=$1 AND evidence_key=$2", triggerId, revision, evidence) as string; }
    public void SaveCandidate(string id, Assignment a, int baseRevision, TriggerDefinition d) { lock (gate) Execute("INSERT INTO candidates(id,assignment_id,revision,base_revision,definition,registered) VALUES($0,$1,$2,$3,$4,0) ON CONFLICT(id) DO NOTHING", id, a.Id, a.TaskRevision, baseRevision, Json(d)); }
    public List<Candidate> Candidates(string assignmentId) { lock (gate) return JsonRows<Candidate>("SELECT json_object('id',id,'assignment_id',assignment_id,'task_revision',revision,'base_revision',base_revision,'definition',json(definition),'registered',json(CASE registered WHEN 1 THEN 'true' ELSE 'false' END)) FROM candidates WHERE assignment_id=$0", assignmentId); }
    public void CandidateRegistered(string id) { lock (gate) Execute("UPDATE candidates SET registered=1 WHERE id=$0", id); }
    public void Operation(RebootOperation operation) { lock (gate) Execute("INSERT INTO operations VALUES($0,$1) ON CONFLICT(id) DO UPDATE SET json=excluded.json", operation.Command.OperationId, Json(operation)); }
    public List<RebootOperation> Operations() { lock (gate) return JsonRows<RebootOperation>("SELECT json FROM operations"); }
    public (string Id, JsonElement Data)? LatestResult(string assignmentId)
    {
        lock (gate) { using var c = Command("SELECT id,result FROM occurrences WHERE assignment_id=$0 AND result IS NOT NULL AND state IN ('success','error') AND COALESCE(json_extract(result,'$.execution_phase'),'normal')='normal' ORDER BY scheduled_at DESC LIMIT 1", assignmentId); using var r = c.ExecuteReader(); if (!r.Read()) return null; return (r.GetString(0), JsonDocument.Parse(r.GetString(1)).RootElement.Clone()); }
    }
    public void Dispose() => connection.Dispose();
}
public sealed record Candidate(string Id, string AssignmentId, int TaskRevision, int BaseRevision, TriggerDefinition Definition, bool Registered);
public sealed record RebootOperation(RebootCommand Command, string OriginalBootId, string Status, DateTimeOffset? SubmittedAt = null, string? NewBootId = null, string? Error = null, string? LoginCleanup = null, bool DesktopVerified = false);
