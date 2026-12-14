# Development Supervisor, Git & Line Editing

`run_supervisor.py` orchestrates deterministic software development, independent QA review, test generation, test repair, implementation repair, checkpoints, and host-side Git versioning for Rust crates.

Always run commands from the repository root inside `.venv`. A running supervisor holds an exclusive lock on `--runs-dir`; do not edit the active project directory manually during a run.

## Workflow Modes

### Development Mode (`--mode development`)
Runs the full pipeline:
1. **Initial development** (`DeveloperAgent`) in the developer workspace.
2. **Independent test generation** (`TestGenerator`) in a fresh snapshot, appending focused tests to `tests/independent_tests.rs` without replacing existing tests.
3. **Independent review** (`TestingAgent`) in a read-only snapshot.
4. **Targeted repair loop** (`TestRepairAgent` for verified `test_defect`, `DeveloperAgent` for verified `implementation_defect`) up to `--max-repairs`, followed by fresh reviews.

```bash
python -u run_supervisor.py \
  --project generic_stack --mode development \
  --max-repairs 3 --min-tests 37 \
  --task-file tasks/queue.txt
```

### Maintenance Mode (`--mode maintenance`, default)
Reviews and repairs an existing crate against its latest successful independent review seed (or an explicit `--previous-review SNAPSHOT_NAME`):

```bash
python -u run_supervisor.py \
  --project generic_stack --mode maintenance \
  --max-repairs 2 --min-tests 37 \
  --task-file tasks/maintenance.txt
```

## Supervisor CLI Options

| Option | Description |
|---|---|
| `--project NAME` | Crate directory name in the Rust developer workspace (required for new runs) |
| `--mode {development,maintenance}` | Workflow mode (default: `maintenance`) |
| `--task-file PATH` | Read a multiline UTF-8 task prompt from file (without it, reads a single line from stdin) |
| `--previous-review NAME` | Explicit independent review snapshot from the testing workspace |
| `--max-repairs N` | Legacy shared repair limit (ignores `config/supervisor.yaml`; cannot be combined with split budget flags) |
| `--max-implementation-repairs N` | Override `supervisor.yaml` implementation repair budget for a new run (allows `0`) |
| `--max-test-repairs N` | Override `supervisor.yaml` test repair budget for a new run (allows `0`) |
| `--max-review-rounds N` | Override `supervisor.yaml` review round limit for a new run (minimum `1`) |
| `--min-tests N` | Minimum passing test count required (default: `1`) |
| `--runs-dir PATH` | Checkpoint & observability directory (default: `runs`) |
| `--versions-dir PATH` | Local bare Git history directory (default: `versions`) |
| `--auto-rollback` | Opt-in conservative rollback when comparable test counts worsen after repair (default: off) |
| `--resume RUN_ID` | Resume a paused/interrupted run using its saved settings |
| `--enable-research` | Opt-in: expose `request_research(question)` to `DeveloperAgent` |
| `--research-max-requests {1..5}` | Maximum distinct research requests per supervisor run (default: `2`) |

Exit codes: `0` on `passed`, `1` otherwise (`130` on `KeyboardInterrupt`). Even a `needs_review` run may contain useful partial changes; inspect snapshots and Git diffs.

## Split Budgets & Budget Awareness

New runs load separate per-run limits from `config/supervisor.yaml` (`max_implementation_repairs: 3`, `max_test_repairs: 2`, `max_review_rounds: 6`) unless overridden on the CLI or replaced by the legacy `--max-repairs` flag:

- **Non-transferable budgets**: Implementation repair slots and test repair slots are tracked independently and never transferred between categories.
- **Counting rules**: Initial development and initial test generation do not consume repair or review budgets. A review attempt is counted **before** invoking `TestingAgent` (so an interrupted review still consumes a slot). A repair starts only if at least one subsequent review round remains.
- **Terminal statuses**: Exhausting the relevant repair budget ends the run with `repair_limit`; exhausting the review budget ends with `review_limit`.
- **Checkpoint compatibility**: Split runs store the three limits in `checkpoint.json` under `settings` (keeping `max_repairs` as their sum for compatibility) plus `review_attempts` and `budget_status`. Older checkpoints resume with their original shared limits. Finished runs (including `repair_limit` / `review_limit`) cannot be reopened with `--resume`; start a new maintenance run with `--previous-review` instead.

### Host-Injected `BudgetContext`

During a run, `Supervisor` maintains a sequential `BudgetContext` and appends a compact host-generated budget status JSON to the last user/tool message before every LLM call for `DeveloperAgent`, `TestingAgent`, `TestRepairAgent`, and `TestGenerator` (without mutating persisted conversation history, adding extra requests, or granting new tools):

```json
{
  "phase": "implementation_repair",
  "urgency": "high",
  "pressure": 0.8,
  "repair_budget_mode": "split",
  "implementation_repairs_used": 2,
  "test_repairs_used": 0,
  "implementation_repairs_remaining": 1,
  "test_repairs_remaining": 2,
  "shared_repairs_remaining": null,
  "review_attempts_used": 3,
  "completed_reviews": 3,
  "review_rounds_remaining": 3,
  "remaining": {"iterations": 9, "tool_calls": 18, "total_tokens": 120000, "completion_tokens": 5000}
}
```

- Urgency levels reflect the highest local utilization ratio: `low` (< 50%), `normal` (>= 50%), `high` (>= 75%), `critical` (>= 90%).
- Currently running repair/review attempts are already deducted. Local agent budgets reset on each new agent invocation or resume; hard budget enforcement remains unchanged in the host loop.
- `ResearchAgent` retains its own separate `FRAMEWORK_BUDGET` mechanism and limits.

### Progress Detection (`ProgressDetector`)

`ProgressDetector` watches observable tool outcomes within a sliding `window` (configured in `config/progress.yaml`) per phase invocation to catch stalled loops without altering Qwen sampling or persisted conversation history:

| Pattern | Warning (`warn_after`) | Hard Stop (`stop_after`) |
|---|---|---|
| Same tool arguments and identical explicit failure | Yes | Yes |
| Same Rust primary compiler diagnostic and source location (ignoring build timing) | Yes | Yes |
| Different error text with same compiler error code(s) and file/line | Yes | No |
| Different failed edit arguments on the same path with the same error | Yes | No |
| Same successful read with unchanged data | Yes | No |
| Same line-edit request reports `changed: false` (revision ignored) | Yes | No |
| Same set of failed Rust test names | Yes | No (unless entire failure & arguments are identical) |

- Successful writes clear unchanged-read and relevant edit-failure streaks; successful Cargo runs clear prior Cargo failure streaks for the same project.
- Warnings are injected as `progress_warnings` inside the transient `FRAMEWORK_BUDGET` object (at most 3 per request).
- A hard stop only triggers **after** at least one warning has already been shown to the model and another matching outcome occurs. It raises `ProgressStalledError`, which `Supervisor` catches to pause the run via checkpoint (no automatic rollback or deletion; inspect partial edits before resuming).
- Progress history is in-memory only and resets on each new phase invocation or resume (supervisor repair/review counters remain persisted).

### Context Compaction (`ContextManager`)

Before appending `FRAMEWORK_BUDGET`, `ContextManager` (configured in `config/context.yaml`) builds a temporary compacted model-facing message list while leaving the original transcript untouched (so report parsers, `ProgressDetector`, and checkpoints still see full history):

- **Protected**: System/user messages, assistant text/reasoning, tool calls and arguments, message order/IDs, the latest `keep_recent_tool_batches` tool batches, research/report outputs, unknown tools, small outputs (`< min_tool_chars`), and unique unsuperseded reads.
- **Superseded reads**: A newer successful `read_file`, `read_lines`, or `list_files` with identical decoded arguments — or a confirmed `write_file`, `edit_file`, `replace_lines`, or `insert_lines` to the exact same path — marks older reads of that target as historical.
- **Superseded Cargo runs**: A newer complete `cargo_check`, `cargo_build`, or `cargo_test` result (not timed out/truncated/malformed) replaces older complete results for the identical command with a compact historical JSON marker retaining status and aggregate counts.
- Unmatched/duplicated call IDs or an unfinished batch leave the message view unchanged.

> [!NOTE]
> If you ever restore `run_supervisor.py.pre_supervisor_budgets` and `orchestration/supervisor.py.pre_supervisor_budgets` (only while all agents are stopped), note that split-budget checkpoints cannot be meaningfully resumed by the older supervisor.

## Checkpoints & Resume

List recorded supervisor runs:

```bash
python - <<'PY'
import json
from pathlib import Path
for p in sorted(Path('runs').glob('*/checkpoint.json')):
    s = json.loads(p.read_text())
    print(p.parent.name, s.get('phase'), s.get('status'))
PY
```

Resume a paused run (do not re-pass `--project`, `--mode`, `--task-file`, or budget flags):

```bash
python -u run_supervisor.py --resume RUN_ID
# If the run used opt-in research, repeat --enable-research on resume:
python -u run_supervisor.py --resume RUN_ID --enable-research
```

Resume restores workflow phase and counters, not the exact LLM conversation history. Unpromoted test repair candidates are discarded; partial developer edits remain on disk and are re-verified.

## Host-Controlled Git Versioning (`run_git_checkpoint.py`)

Agent crates are versioned in bare repositories under `versions/<project>.git`, completely outside the agent workspaces. Stop all running agents before manual restores:

```bash
python run_git_checkpoint.py --project generic_stack save --message 'Known working state'
python run_git_checkpoint.py --project generic_stack log
python run_git_checkpoint.py --project generic_stack diff BEFORE_COMMIT AFTER_COMMIT
# Replaces the active crate atomically via renameat2 and retains a .rollback-* backup:
python run_git_checkpoint.py --project generic_stack restore COMMIT --yes
```

`--auto-rollback` in `run_supervisor.py` only restores when test counts are strictly comparable (same total tests, identical independent test digest, unchanged external test/build inputs) and stops afterward for human review.

## Opt-In Research Integration (`--enable-research`)

Without `--enable-research`, `DeveloperAgent` has no network or research tools. With `--enable-research`:

```bash
python -u run_supervisor.py \
  --project action_chunk_buffer --mode development \
  --max-repairs 2 --min-tests 8 \
  --enable-research --research-max-requests 2 \
  --task-file tasks/action_chunk_buffer.txt
```

- `DeveloperAgent` receives `request_research(question)` backed by `ResearchCoordinator`.
- The request budget (`1–5`, default `2`) is shared across initial development and implementation repairs in the same supervisor run.
- Exact normalized duplicate questions reuse the prior result without consuming another slot; failed/interrupted distinct requests still consume a slot.
- Each child `ResearchAgent` runs synchronously on the same Qwen server with a clean context, its own `config/research.yaml` budgets, and a dedicated empty `ToolRegistry` (no filesystem or Cargo tools, no recursive research).
- Parent ledger: `runs/<RUN_ID>/research_requests.json`. Child state: `research_runs/<RESEARCH_RUN_ID>/` (`checkpoint.json`, `events.jsonl`, `metrics.json`).
- The parent receives a compact selection (at most 8 cited findings and 8 sources); the full report remains in the child checkpoint.
- **Data boundary**: Never use `--enable-research` on confidential tasks, as the model could include task details in a public search query.

Inspect linked research requests:

```bash
python -m json.tool runs/<RUN_ID>/research_requests.json
grep 'research_request_' runs/<RUN_ID>/events.jsonl
python run_research.py --show-run <RESEARCH_RUN_ID>
```

## Line-Based File Editing Tools

`create_filesystem_tools(sandbox)` provides both the original tools (`list_files`, `read_file`, `write_file`, `edit_file`, `create_directory`) and three line-oriented tools (`tools/line_editing.py`) for `DeveloperAgent` (not registered for read-only QA or `TestGenerator`/`TestRepairAgent`):

| Tool | Behavior & Limits |
|---|---|
| `read_lines(path, start_line=1, end_line=None)` | 1-based inclusive line read (default 60 lines, max 100 lines / 6000 bytes). Returns `next_start_line` and a short numeric `revision` handle. |
| `replace_lines(path, start_line, end_line, new_content, revision)` | Replaces inclusive range (empty `new_content` deletes lines). Max 100 old/new lines, max 8000 new chars, max 32768-byte file. |
| `insert_lines(path, before_line, new_content, revision)` | Inserts before `before_line` (`total_lines + 1` appends, including empty files). |

Example tool calls:

```json
{"path": "action_chunk_buffer/src/lib.rs", "start_line": 218, "end_line": 225}
```

```json
{"path": "action_chunk_buffer/src/lib.rs", "start_line": 222, "end_line": 222, "new_content": "        self.current_step = self.current_step.saturating_add(n);", "revision": 1}
```

### Revision & Safety Semantics
- Each `revision` is a short per-editor integer bound to the exact path and full-file SHA-256 hash.
- The sandbox script verifies the SHA-256 against the current file before replacing via an atomic temporary file rename in the same directory.
- Every edit attempt invalidates the revision handle (re-read before making another edit, and re-read after resume).
- Pass explicit indentation without line numbers in `new_content`; LF input is normalized to preserve existing CRLF line endings when present.
