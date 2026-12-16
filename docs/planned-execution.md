# Planned Execution (PlanningAgent, TaskScheduler & PlannedSupervisor)

For large multi-step projects, the framework provides a structured, sequential **Planned Execution** pipeline that decomposes a task into a validated DAG of subtasks, executes each task in a fresh subprocess with a clean conversation context, and independently verifies every acceptance criterion before advancing.

```mermaid
flowchart LR
  Task[Task File] --> PA[PlanningAgent<br/>run_planning.py]
  PA --> Plan[Validated Plan JSON<br/>plans/]
  Plan --> TS[TaskStateStore<br/>run_task_scheduler.py]
  TS --> TC[TaskContextBuilder<br/>run_task_context.py]
  TS --> PS[PlannedSupervisor<br/>run_planned_supervisor.py]
  TC --> PS
  PS -->|Research Task| RW[Research Worker]
  PS -->|Code / Integration Task| CW[Development Supervisor Worker]
  PS --> Ver[Read-Only Criterion Verifier]
```

## 1. Planning (`run_planning.py`)

`PlanningAgent` generates a proposed, structurally validated task plan from a specification without accessing workspaces, shell, or network tools. Only `submit_plan` is advertised; rejected proposals are retried with bounded validation feedback.

```bash
# Generate a proposed plan (never overwrites an existing --output path)
python -u run_planning.py --project job_shop_scheduling \
  --task-file tasks/job_shop_scheduling.txt \
  --output plans/job_shop_scheduling_plan.json

# Offline structural validation against current config/planning.yaml limits
python run_planning.py --validate plans/job_shop_scheduling_plan.json
```

### Structural Guarantees
- `2–12` tasks by default (`config/planning.yaml`), unique IDs, valid acyclic prerequisites, nonempty acceptance criteria, and bounded project-relative `file_hints` (advisory only).
- At least one implementation task and **exactly one** final integration task that transitively depends on all other tasks.
- Stores the original task with a SHA-256 checksum, stable topological ordering, and per-task proposed completion token allocations (`1,000–15,000` per task, total `<= 100,000` by default).
- All generated plans start as `proposed` and should be reviewed by a human before execution.

## 2. Task State & Scheduling (`run_task_scheduler.py`)

`TaskStateStore` persists an immutable snapshot of the validated plan, its canonical SHA-256, host limits, per-task attempt cap (`1..5`, default `2`), and an append-only transition journal. All transitions are serialized via Linux `flock` on an adjacent `.lock` file and published atomically with `fsync`.

```bash
python run_task_scheduler.py --init plans/job_shop_scheduling_plan.json \
  --state task_states/job_shop_scheduling.json
python run_task_scheduler.py --status --state task_states/job_shop_scheduling.json
python run_task_scheduler.py --next --state task_states/job_shop_scheduling.json
```

- **Sequential single-active-task execution**: Releases the first `ready` task in stable topological order.
- **Fail-stops scheduling**: Any failed task blocks all subsequent tasks (even independent ones) until explicitly retried.
- **No automatic retry of interrupted work**: An active `running` / `verifying` task stays active across restarts until an operator confirms the worker has stopped and explicitly fails/retries it.

## 3. Fresh Task Contexts (`run_task_context.py`)

`TaskContextBuilder` builds a clean prompt from scratch for every task attempt — no prior conversation history, raw tool logs, or old reasoning is carried forward.

```bash
# Read-only preview of the next runnable task context
python run_task_context.py --state task_states/job_shop_scheduling.json
python run_task_context.py --state task_states/job_shop_scheduling.json --prompt-only

# Inspect a claimed attempt in execution or verification stage
python run_task_context.py --state task_states/job_shop_scheduling.json \
  --active-task T1 --attempt-id <ATTEMPT_ID> --stage verification
```

- Includes the verbatim original requirements, current task fields, and validated host attestations for all direct and transitive prerequisites (unrelated completed siblings are excluded).
- Enforces a configurable UTF-8 prompt byte cap (`--max-prompt-bytes`, default `65,536`, range `1,024..262,144`), prioritizing direct dependency evidence over transitive evidence and failing closed if mandatory fields exceed the cap.

## 4. Planned Supervisor (`run_planned_supervisor.py`)

`PlannedSupervisor` drives end-to-end sequential execution of a validated plan using dedicated empty mounted workspaces and fresh child subprocesses per task.

### Dedicated Workspaces

Planned runs require **two separate, empty mounted filesystems** (distinct from the standard `/srv/agent-workspaces/rust` and `/srv/agent-workspaces/testing` mounts) so sandboxed Cargo cannot see unrelated baseline crates. Workspaces are claimed under `task_workspace_claims/`.

Optional administrator helper for the reference `/srv/agent-workspaces/` layout (allocates 4 GiB + 8 GiB ext4 images without overwriting existing paths):

```bash
sudo bash setup_planned_workspaces.sh jb
```

### Running a Plan

```bash
# Preflight check (verifies launcher imports, signatures & CLI without inference)
python run_planned_supervisor.py --check

# Initialize state and claim dedicated workspaces
python run_planned_supervisor.py \
  --init plans/job_shop_scheduling_plan.json \
  --state task_states/job_shop_scheduling_planned.json \
  --developer-workspace /srv/agent-workspaces/planned-rust \
  --testing-workspace /srv/agent-workspaces/planned-testing \
  --allow-public-research --min-tests 20

# Run a single task first, inspect status, then continue
python -u run_planned_supervisor.py --run --max-tasks 1 \
  --state task_states/job_shop_scheduling_planned.json
python run_planned_supervisor.py --status \
  --state task_states/job_shop_scheduling_planned.json
python -u run_planned_supervisor.py --run \
  --state task_states/job_shop_scheduling_planned.json
```

### Task Execution & Verification Lifecycle
1. **Research tasks**: Invoke the standalone research runner (requires explicit `--allow-public-research`; persistent cache disabled by default unless `--use-research-cache` is passed). A completed cited report is materialized with its full synthesis, findings, source metadata, and limitations into `docs/research.md` (subsequent research tasks use `docs/research_Tn.md`, bounded to 32,768 bytes) while raw excerpts remain archived in `research_report.json`. An empty Rust library crate is scaffolded if needed.
2. **Implementation & integration tasks**: Spawn a fresh development-mode supervisor subprocess sharing the plan's Git history and prior independent test seeds. Each child allows at most `1` implementation repair, `1` test repair, and `3` review attempts, and must finish `passed` with a nonempty test report and Git checkpoint. Git and snapshots cover `docs/` and `README.md` in addition to the standard Rust crate entries. The final integration task verifies all original requirements and defaults to `--min-tests 20`.
3. **Independent criterion verification**: Runs a fresh read-only model context against the review snapshot (default `16,000` completion tokens, `20` model calls, `350,000` total tokens, configurable via `--verification-tokens`). Tool paths are strictly scoped to the active review snapshot (invalid/unscoped/traversal requests return a failed receipt and abort after 3 violations). Code tasks require a real nonempty `cargo_test` run, and every criterion requires a valid tool receipt ID before the trusted parent commits task completion.

### Recovery & Per-Task Overrides

```bash
# Mark an interrupted active task as failed (after confirming no worker is running)
python run_planned_supervisor.py --fail-interrupted T1 --yes \
  --state task_states/job_shop_scheduling_planned.json

# Retry a failed task (reuses finished linked research; retains partial workspace for code)
python run_planned_supervisor.py --retry T2 --yes \
  --state task_states/job_shop_scheduling_planned.json

# Retry an exhausted failed task by raising the state-wide attempt cap by 1 (max 5)
python run_planned_supervisor.py --retry T1 --extend-attempts 3 --yes \
  --state task_states/job_shop_scheduling_planned.json

# Run a single code task with a one-attempt developer completion-token override (<= min(config, 60000))
python -u run_planned_supervisor.py --run --max-tasks 1 --task-budget T2=12000 --yes \
  --state task_states/job_shop_scheduling_planned.json
```

### Artifacts & Exit Codes

```text
task_states/<name>.json
task_states/<name>.execution/
├── manifest.json
├── versions/<project>.git
└── attempts/<TASK_ID>/<attempt_id>/
    ├── request.json, execution_context.json, verification_context.json
    ├── research_link.json, research_report.json        # research tasks
    ├── runs/<run_id>/{checkpoint.json, events.jsonl, metrics.json}  # code tasks
    ├── verification/{events.jsonl, metrics.json}
    ├── execution.json, criterion_submission.json, criterion_report.json
    └── attestation.json                                # written only after acceptance
```

Exit codes: `0` (plan completed or `--max-tasks` reached cleanly), `2` (paused or failed task), `1` (preflight/state/host error), `130` (interrupted).
