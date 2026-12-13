# Windows Robot 0.2.0

Version 0.2.0 adds centrally governed agent turns. Signed heartbeats carry bounded
read-only tool commands. The worker revalidates each command, claims it from the
central service, executes the managed tool, and persists the result before upload.
Result upload retries do not repeat tool execution. Robot roles, instructions,
tool grants, conversation context, and model access remain centrally managed.
See `../docs/agent-workspace.md` for the chat workflow and validation limits.

This worker implements the platform protocol in `../docs/protocol.md` for PRD v1.3. It is a .NET 10 Windows `WinExe` with `AddWindowsService`; normal operation creates no console, tray UI, prompts, shell or child process. Windows service installation, signing, automatic start and recovery configuration are supplied by the repository's packaging scripts.

Build and run the tests with the installed .NET SDK:

```powershell
dotnet build robot/Robot.csproj -c Release
dotnet test robot/tests/Robot.Tests.csproj -c Release --logger 'trx;LogFileName=robot-final.trx' --results-directory robot/test-results
```

The executable is `robot/bin/Release/net10.0-windows/ManagedRobot.exe`. Copy the entire output directory if running on another path; the framework-dependent build needs .NET 10. The packaged self-contained build includes its runtime.

Copy `robot.example.json` to a protected configuration path and replace its central URL, one-time enrollment token and state directory. Production communication requires HTTPS using Windows TLS validation. Development HTTP is accepted only for a loopback URL with `AllowLoopbackHttp: true`.

```powershell
& 'D:\Project\mulit_agent\robot\bin\Release\net10.0-windows\ManagedRobot.exe' --config 'D:\Project\mulit_agent\work\robot-test.json' --foreground --once
```

`--foreground` uses the current process identity for isolated integration while keeping the executable windowless. Logs go to the protected state directory. `--once` performs enrollment if needed, one signed heartbeat, candidate planning/registration, one scheduler pass, bounded execution and event upload, then exits. Run it again with the same state directory to receive the newly signed activation. Normal service execution omits both flags and performs independent control, planning, scheduler and upload loops. The service name comes from `ServiceName`.

Configuration properties are PascalCase: `CentralUrl`, `EnrollmentToken`, `StateDirectory`, `AllowLoopbackHttp`, `ServiceName`, `Name`, `HeartbeatSeconds`, `MaxConcurrency`, and `MaxCacheBytes`. Unknown properties are rejected. Heartbeats allow 1–300 seconds; execution concurrency allows 1–5; planning concurrency is two. No production credentials are embedded. After successful enrollment, the device identity and pinned public key are saved atomically in `identity.bin`, encrypted with Windows DPAPI LocalMachine. The state directory ACL grants SYSTEM, Administrators and the process identity; a LocalSystem service therefore retains only SYSTEM/Administrators access. `EnrollmentToken` is then removed atomically from the configuration file, preserving its target ACL.

Signed envelopes use the exact Base64-decoded UTF-8 bytes and RSA SHA256 PKCS1. Protocol version is numeric `1` on enrollment. Device target, signature, expiration, snapshot ordering, parent authorization, control sequence and terminal state are checked before execution. Signed metadata fields are preserved; the managed DSL and its parameters remain closed. A registration receipt never activates a trigger. Only a later signed heartbeat snapshot does so.

SQLite WAL with FULL synchronous writes persists assignments, trigger definitions, control sequences, disabled tombstones, checkpoints, occurrences, execution IDs, event outbox, repair budget and device operations. The occurrence is recorded before execution; overlapping and duplicate occurrences are suppressed. An interrupted reserved/executing occurrence becomes `outcome_unknown` on recovery and is never replayed. UTC plus a monotonic clock bounds leases; after service restart, execution waits for new signed clock/lease synchronization. Ordinary CPU/process/service reading may continue during a transport outage within its lease. File/log reading and write intents require the online state.

The payload cache defaults to 200 MiB. Already acknowledged read payloads are removed under pressure. Terminal read-only occurrences older than one hour are automatically reclaimed only after all associated events have been acknowledged and the persisted checkpoint covers them; an atomic per-trigger/revision watermark preserves protection against old schedule replay. Unacknowledged evidence, write/unknown outcomes, controls, tombstones and checkpoints are retained; unreclaimable quota exhaustion stops new starts and requires central/operator action. Audit has a bounded 1 MiB emergency reserve, and SQLite pages/WAL have a separate 16 MiB overhead allowance. The occurrence ledger is bounded to 100,000 entries and the outbox to 10,000. Tool output is limited to 256 KiB per execution. The worker never deletes business files to free space.

Supported triggers are interval, daily, CPU condition, file change, service state and local task result. The supported scheduling policies are skip overlap and skip missed slots. Daily DST ambiguity or a missing local time is skipped. CPU condition decisions require fresh valid samples and a continuous window; recovery, cooldown and rearm survive service recovery, while the duration window resets at a new system boot. A fresh low CPU sample atomically persists rearm and a stable `trigger_recovered` outbox event. CPU trigger events carry collection/firing time, CPU evidence, revision and control sequence. Local task result graphs are acyclic and at most eight levels deep, using normal execution results no older than 60 seconds; repair observations cannot satisfy dependencies. Scheduling rotates assignment groups and starts at most one occurrence per assignment per pass. File sources have a bounded 256-event queue, 512-entry duplicate table and 64-watcher device limit. Overflow is reported and a bounded directory baseline is reconciled without inventing lost events.

Managed tools and their parameters are:

| Tool | Parameters and behavior |
| --- | --- |
| `cpu.sample` | `window_seconds`: integer 1–30, default 1. Real `GetSystemTimes` deltas, with kernel including idle and the total kernel+user denominator. Results include value, `%`, collection time, actual window and boot ID. |
| `process.list` | `limit`: 1–500, optional `name` exact case-insensitive filter. Reports real process metadata; access errors remain explicit. |
| `service.status` | Optional `service_name`; otherwise enumerates up to 500 services. Uses ServiceController; it never starts/stops services. |
| `file.inventory` | Required authorized absolute local directory `path`, `limit`: 1–500, optional `filter`. Lists one directory and reports skipped reparse points. |
| `log.tail` | Required authorized local file `path`, `lines`: 1–500, `max_bytes`: 1–65536. Bounded UTF-8 tail; partial first lines are omitted and truncation is reported. |
| `computer.reboot` | `reason` only. Requests independent signed device authorization through `/agent/reboot-intent`; a persistent one-use budget per assignment revision prevents autonomous reboot loops. Human device-level commands are separately authorized. |

File access refuses UNC, alternate streams, unauthorized sibling-prefix paths and reparse ancestors. Log opening uses `FILE_FLAG_OPEN_REPARSE_POINT` and checks the final open-handle path before reading. Paths are rechecked at each managed invocation. Concurrent changes to an already authorized directory can still make inventory metadata unavailable; this reports an error rather than inventing a normal sample.

Reboot capability probes SeShutdownPrivilege and user sessions. Version 0.1.1 submits a machine-level request through `InitiateSystemShutdownEx`. Nonforce requests still reject potentially interactive user sessions. The `force_apps_closed` flag is accepted only from an explicitly authorized signed central command; it can close applications and lose unsaved data. Device operations use a Windows global mutex, persistent control sequence and uncertain intent before the system call. A known Windows API rejection is FAILED with the native error code. API acceptance is `SUBMITTED`; only newer Windows System Kernel-General Event 12 boot evidence can verify completion. An unknown operation is not submitted again. Command assignments never generate periodic triggers, and execution state is projected into the central task card.

Local tests cover signatures, target/expiry, authorization, strict parameter serialization, path/junction escape, leases/rollback, overlap/dedup, crash recovery, pause/disabled ordering, CPU rearm/recovery event/boot boundary, real read-only Windows CPU/process/service/log data, file deletion events, registration activation, persisted repair observation, DPAPI identity reuse, reboot mocks, cache pressure and safe ledger reclamation. `test-results` contains RED and GREEN TRX evidence. Tests do not install a service or reboot a computer.

Preparation is bounded to three repair attempts/5 minutes; runtime attempts share the persisted parent-task budget of two three-attempt groups per rolling 24 hours, separated by 30 minutes. A changed read-only candidate is revalidated and waits for signed activation, then requires at least three successful valid observations spanning at least 30 seconds before normal scheduling resumes. Observation progress survives service recreation; stale/invalid CPU windows or unknown interrupted observations cannot promote the repair. Events mark `execution_phase` as `repair_observation` or `normal`. Reboot repairs are blocked for central handling and are never trialed. The local service template monitors Spooler, and the log template selects a bounded authorized `.log` file; use a centrally generated plan for another explicit target.

Production acceptance still needs a signed installation on the supported Windows/account/policy matrix, locked/logged-out and actual boot tests, SCM failure recovery, independent CPU reference comparison, nonforce reboot and boot confirmation, sustained resource/capacity measurements, and end-to-end model-generated repair observation. These machine/tenant acceptance checks have not been performed by the local tests.
