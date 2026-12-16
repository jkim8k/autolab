# AutoLab

AutoLab is a source preview of an autonomous Physical AI research platform. The local CPU example assembles a pinned experiment, runs a simulated worker, seals its evidence, and shows the result in a read-only web view.

## Run the example

Install from the repository root with Python 3.8 or later. This installs the basic edition; see the top-level README for AutoLab-P.

```sh
python -m pip install .
autolab demo --work-dir .autolab-demo
autolab view --work-dir .autolab-demo
```

Open the loopback address printed by the view command. The example intentionally records a task timeout and a missing official judgement. Rerunning the same study and slot returns the existing run. Use `--slot 2` for a new run.

```sh
autolab status RUN_ID --work-dir .autolab-demo
autolab replay RUN_ID --work-dir .autolab-demo
autolab history --study demo --work-dir .autolab-demo
autolab audit RUN_ID --work-dir .autolab-demo
python -B -m unittest discover -s tests -p 'test_autolab_*.py'
```

The sample runs locally without GPU resources, model services, or an account. CPU runs and results are stored in SQLite under the chosen work directory. The read server is loopback-only and opens the run database in read-only mode. Its API exposes progress before sealing, and returns an evidence manifest only once evidence is sealed.

An agent on the operator MCP locates experiment records with `run_history` and checks them with `run_audit`. The web view shows study and slot in the experiment list and links each run to the same audit. The audit compares the composition, sealed file hashes, evaluator pin, and official verdict. Pending evidence and historical records with weaker binding have their own audit states. The result describes record integrity, alongside the run's separate task result.

## Registered profiles

AutoLab registers two CPU profiles. `autolab/cpu-basic@1` is the basic edition and needs no physical extension. The second profile is the AutoLab-P example. It pins a synthetic observation module and binds the robot observation and the message room to the same run. `autolab demo` uses the basic profile.

```sh
autolab catalog
autolab submit --work-dir .autolab-demo --study demo --slot 3 --profile PROFILE_ID --digest COMPOSITION_DIGEST
```

`submit` runs only when the digest equals the registered plan's `composition_digest`. A different digest, an unregistered profile, or a missing extension is refused before the work directory is touched. A study and slot stay bound to the first composition. Repeating the same request returns the same run. A different profile for that slot is refused without starting a worker.

## Preserve and compare records

```sh
autolab backup --work-dir .autolab-demo --out autolab-backup.tar
autolab verify-backup autolab-backup.tar
autolab restore autolab-backup.tar --work-dir restored-demo
autolab compare RUN_A RUN_B --work-dir .autolab-demo
```

`backup` takes a write lock on each existing store, and re-checks which stores exist until every one is locked. That moment is the backup's point in time. A store that did not exist then had no data yet, and anything written later falls after the point. It copies the locked stores, then releases them, and publishes the archive with an atomic link that never replaces an existing file. Experiments keep reading meanwhile, and a writer waits up to SQLite's timeout (5 s by default). The copy is refused if the stores disagree, for example a worker record for a run that the run store lacks. The manifest records each run's composition, evidence and verdict identifiers. `restore` first checks the archive entries, file hashes, manifest digest and the cross-store relations. It then audits every restored run and compares its identifiers with the manifest. Only then does it create the target directory atomically and fill it. If the directory appears in the meantime, even empty, the restore is refused and the directory is left as it is. Any failure leaves nothing behind. These guarantees cover stores written through AutoLab on one local filesystem. The backup is not signed: a forger who also recomputes every evidence and verdict digest is out of scope. Retention and deletion policy is not implemented yet.

`compare` (also MCP `run_compare` and `/compare?a=RUN_A&b=RUN_B` in the web view) shows which pinned modules and case files differ between two runs, next to both runs' identifiers.

The reviewed-digest contract applies to `submit` and MCP `run_submit` only. `demo`, `run` and MCP `run_launch` are the local example path.

## MCP call log and connection probe

Each `tools/call` to the operator MCP or the robot MCP adds one row to `WORK_DIR/mcp-calls.sqlite`. A row holds the server, the run (when the call names a run UUID or the server is bound to one), the robot (robot MCP), the tool name, the UTC time, ok or error, a fixed error code and the origin (`operation` or `probe`). Arguments, responses and exception text are never stored. A frame that cannot be read as a tool call is a separate transport row with no tool name: `parse_error`, `invalid_request`, `not_initialized`, `method_not_found` or `unknown_tool`. Normal `initialize`, `tools/list` and `ping` are not recorded. A failed log write never changes a tool response; the console shows "호출 기록 불가" instead.

```sh
autolab mcp-probe --work-dir .autolab-demo --run-id RUN_ID
autolab view --work-dir .autolab-demo --probe-interval 60
```

A probe starts each server, lists its tools and makes one fixed call: `run_audit`, which must return `integrity: verified` for the run, or `skill_observe`, whose run and robot must match. `mcp-probe` returns its own cycle, selected by its `probe_id`. `/manage/status` field `mcp_probe` shows the latest started cycle. `cycle_state` is the verdict for the whole cycle: `verified`, `failed`, `incomplete`, `unchecked` (older than 120 s or no cycle) or `unavailable` (call log unreadable). A cycle is verified only when its end row exists and every server verified. In an incomplete cycle every check's `state` is `unavailable`, and a server's own result appears only as `observed`. An incomplete cycle never falls back to an earlier result. An unreadable call log marks MCP evidence unavailable while the experiment views keep working. The tool counts are registrations, not successes. On `/manage`, an MCP connection shows the probe result only when the latest cycle is complete, fresh and for the latest run, and links to it; registered tools and calls by origin are counted apart. `/manage/inventory` shows each tool as never called, recent success or recent error. The last call by sequence decides, so an error is never hidden by an earlier success in the same second.

## Editions and MCP caller grants

A run made from the basic edition (`autolab/cpu-basic@1`, no `physical` module) never reaches the robot MCP or the message rooms: `robot-mcp` refuses to start for it, and the operator's room tools refuse it. Without the AutoLab-P extension installed, `operator-mcp` serves no room tools and `robot-mcp` is unavailable.

A work directory is open (local demo, no caller check) until `autolab grant init --work-dir DIR` makes it enforced. In an enforced work directory, every MCP server needs a caller token in the environment variable `AUTOLAB_CALLER_TOKEN`; tokens are never accepted on the command line.

    autolab grant issue --work-dir DIR --caller NAME --tool autolab-operations:run_status --run RUN [--study S] [--robot ROBOT] [--ttl-seconds 3600]
    autolab grant revoke --work-dir DIR --grant-id ID
    autolab grant list --work-dir DIR

Each grant names tools, studies, runs and robots; `*` must be written explicitly. Tools are granted per server as `SERVER:TOOL` or `SERVER:*` (the server names are listed by `autolab inventory`), so the room tools both servers serve are granted separately. The policy is read again on every call: `grant init` applies at once to servers already running, and a session that started enforced is refused if the policy can no longer be read as enforced. Backups include `access.sqlite`, so a restored work directory stays enforced with the same grants. Every call is checked before the tool runs, including expiry and revocation:

- Creating a run needs its study.
- Using a run needs that run or its study.
- Reading across studies needs `*`.
- The robot MCP needs the run and the robot, and refuses to start otherwise.

A refused call changes no experiment record and is logged as `denied`. Only token hashes are stored. `mcp-probe` passes the caller's environment to the servers, so in an enforced work directory it needs a token granted `run_audit` on the operator server and `skill_observe` on the robot server. For a basic-edition run, or without the AutoLab-P extension, the robot MCP checks are `not_applicable` and start no process; the cycle is verified when every applicable check is. The console shows the policy and the grants, never a token.

## Mock GPU lane (mock only)

`autolab lane` runs a reviewed run through a mock GPU lane. No GPU is used: every slot, lease and report is labelled `mode: mock`, and the console shows the lane as "모의(mock) · 실제 GPU 아님".

    autolab lane submit  --work-dir DIR --study S --slot 1 --profile autolab/cpu-basic@1 --digest DIGEST
    autolab lane approve --work-dir DIR --run-id RUN --gpu-slot mock-gpu0 --granted-by NAME [--ttl-seconds 600 --max-seconds 300]
    autolab lane claim   --work-dir DIR --run-id RUN --gpu-slot mock-gpu0 --approval-id ID [--lease-seconds 30]
    autolab lane run     --work-dir DIR --run-id RUN
    autolab lane cancel  --work-dir DIR --run-id RUN
    autolab lane status  --work-dir DIR [--run-id RUN]

The lane enforces these rules:

- `--ttl-seconds`, `--max-seconds` and `--lease-seconds` must be finite positive numbers; infinity, NaN, zero and negatives are refused before anything is written.
- A claim needs an unexpired approval that names the run and covers the slot.
- Each slot has at most one active lease, and every grant raises that slot's fence.
- Only the current fence may renew, report or end; a stale fence is refused.
- Cancel, timeout (`max_seconds`) and an unrenewed lease free the slot; the next claim is a new attempt.
- The mock worker's report counts only after its lease completed with the same fence, so a writer that lost its lease leaves nothing that collection reads.

Refusals are recorded in `lane.sqlite`. Every lane decision reads the clock only after it holds the write lock, so an approval that expires while a claim waits is refused. The web view reads the lane read-only and shows an overdue lease as it will settle without writing. The current holder of each slot comes from all active leases, not from the recent list.

A run is bound to one execution mode when it is submitted: `lane submit` binds it to `mock` (`mock-gpu`), the CPU paths to `cpu`. A request through the other mode's submit, claim, run, cancel or collect is refused before anything is written. Backups include `lane.sqlite` and `mock-worker.sqlite`. Each run's manifest entry carries its mode and, for a mock run, the slot, attempt and fence of the completed lease. Backup and restore refuse a mock run whose lease and report do not match.

## Connect the local MCP endpoints

Start these commands as separate stdio servers from an MCP client. Use an absolute work directory shared with the CLI. The operator can plan, launch, collect, inspect, and post as the human participant. The robot MCP server receives its run and robot as startup arguments. Its tools read a synthetic observation and exchange messages in that run's room.

```sh
autolab operator-mcp --work-dir /absolute/path/to/.autolab-demo
autolab robot-mcp --work-dir /absolute/path/to/.autolab-demo --run-id RUN_ID --robot ROBOT
```

`autolab inventory --work-dir DIR` lists the robots of the extension profile and the tools each server serves.

The local servers expose distinct tool sets over the MCP stdio contract. The launcher selects the role, run and robot. These CPU endpoints share local files under the same OS account. The robot observation is synthetic. Production authentication, live skills and model integration require a deployment adapter.

The operator MCP also covers the UI configuration and diagnostics. On the operator MCP, `ui_plan` returns a loopback startup command and planned URLs. `ui_status` returns the module and run snapshot used by the web view. Confirm the HTTP response before reporting a UI as reachable. For local use, start or stop the web view process from its host shell.

## Inspect the composition

```sh
autolab plan autolab/data/cpu/recipe.json --lock autolab/data/cpu/lock.json
```

The lock directory is the artifact root. The planner verifies referenced paths and file contents. The composition ID is the SHA-256 of a UTF-8 JSON object with sorted keys, compact separators, and no trailing newline.

GPU providers, model decisions, and live robot control are beyond this CPU edition.
