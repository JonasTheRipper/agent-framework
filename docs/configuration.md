# Configuration Reference

All runtime configuration lives in YAML files under `config/`. Always preserve existing custom prompts, allowlists, and pinned image digests when editing.

## `config/backends.yaml`

Configures the local OpenAI-compatible `QwenBackend`:

```yaml
backends:
  qwen:
    type: qwen
    base_url: http://127.0.0.1:8080/v1
    model: qwen
    max_tokens: 8192
    timeout: 600
    max_generation_retries: 1
    stream: true
    show_reasoning: true
    temperature: 0.6
    repeat_penalty: 1.05
    repeat_last_n: 1024
    dry_multiplier: 0.8
    dry_base: 1.75
    dry_allowed_length: 4
    dry_penalty_last_n: 2048
```

- `max_tokens` caps a single model response; agent budgets cap cumulative session usage.
- `show_reasoning` controls terminal display only (it does not disable model thinking).
- `max_generation_retries` (0–2) bounds automatic retries by `GenerationRecovery` when `LoopDetector` detects an exact repetition in streamed reasoning.

## `config/agents.yaml`

Defines role prompts and budgets for `developer`, `rust_developer`, and `rust_testing`:

| Key | Purpose |
|---|---|
| `max_iterations` | Maximum LLM request/tool rounds per agent invocation |
| `max_tool_calls` | Maximum total tool calls per invocation |
| `max_total_tokens` | Cumulative prompt + completion token ceiling |
| `max_completion_tokens` | Cumulative generated token ceiling |
| `require_approval` | Require interactive confirmation before executing tools |
| `system_prompt` | Role instructions (extended at runtime by `Supervisor` for review, test generation, and test repair) |

Optional prompt hint for line-based editing (tool schemas already guide the model, so YAML edits are optional):

```text
For existing code, prefer read_lines and replace_lines using compiler line
numbers. Use insert_lines for additions. Do not copy entire files just to fix
one line. After editing, run the relevant compiler or test. If a revision is
stale or an edit fails, read the specific range again before retrying.
```

## `config/sandboxes.yaml`

Defines rootless Podman containers and mounted workspaces for `python`, `rust`, and `rust_testing`:

| Key | Purpose |
|---|---|
| `image` | Digest-pinned container image (`registry/image@sha256:...`), used with `--pull=never` |
| `workspace` | Mounted directory path (`/srv/agent-workspaces/...`) |
| `memory`, `cpus`, `pids_limit` | Container resource limits |
| `timeout` | Per-command execution timeout in seconds |
| `network` | Must be `none` (enforced by `PodmanSandbox`) |
| `max_output_bytes` | Stdout/stderr capture cap per execution (default `65536`) |

`sandboxes.rust_testing.workspace` must be a **separate mountpoint** from `sandboxes.rust.workspace`. Never mount sensitive host directories into any sandbox.

## `config/supervisor.yaml`

Sets default split repair and review budgets for **new** `Supervisor` runs:

```yaml
supervisor:
  max_implementation_repairs: 3
  max_test_repairs: 2
  max_review_rounds: 6
```

- Repair limits allow `0`; `max_review_rounds` must be at least `1`.
- Can be overridden per new run via `--max-implementation-repairs`, `--max-test-repairs`, and `--max-review-rounds`.
- Passing the legacy `--max-repairs N` flag switches to a single shared repair budget with no separate review-round limit and ignores `config/supervisor.yaml` (cannot be combined with the three split flags).
- Resumed runs (`--resume RUN_ID`) always use the limits saved in `checkpoint.json`, never the current `config/supervisor.yaml`.

## `config/progress.yaml`

Configures `ProgressDetector` for supervised developer, testing, test-generation, and test-repair invocations (does not affect standalone `ResearchAgent`):

```yaml
progress:
  enabled: true
  warn_after: 3
  stop_after: 6  # null = warnings only
  window: 24
```

- Counts are observations within the last `window` tool outcomes (separate per phase invocation, pattern, tool, and target).
- Set `enabled: false` to disable progress checks temporarily, or `stop_after: null` to keep warnings without hard stops.

## `config/context.yaml`

Configures `ContextManager` compaction of superseded historical tool outputs in the temporary model-facing message view (read when `Supervisor` creates its `BudgetContext`; does not affect standalone `ResearchAgent`):

```yaml
context:
  enabled: true
  keep_recent_tool_batches: 2
  min_tool_chars: 800
  soft_limit_chars: 160000
```

- `keep_recent_tool_batches`: number of most recent assistant tool-call batches (and all sibling tool responses) always protected from compaction.
- `min_tool_chars`: minimum character length of an original tool result before compaction is considered (applied only if replacement shrinks it).
- `soft_limit_chars`: advisory character target measured on the serialized message list before appending `FRAMEWORK_BUDGET` (exceeding it is reported, not refused). Note that compacting older messages can change the prompt prefix and affect KV/prompt-cache hits; measure actual savings on `llama-server`.

## `config/planning.yaml`

Configures `PlanningAgent` request caps and structural limits for generated task DAGs:

```yaml
planning:
  backend: qwen
  planning_limits:
    max_attempts: 3
    max_request_tokens: 6144
    max_completion_tokens: 16000
    max_task_chars: 24000
  plan_limits:
    max_tasks: 12
    min_task_completion_tokens: 1000
    max_task_completion_tokens: 15000
    max_planned_completion_tokens: 100000
```

## `config/research.yaml`

Configures SearXNG, HTML/PDF fetching, the SQLite FTS5 knowledge store, and the `ResearchAgent`:

```yaml
research:
  search_port: 8888
  search_timeout: 20
  max_results: 6
  max_searches: 8
  max_fetches: 8
  page_timeout: 15
  max_page_chars: 12000
  max_document_reads: 40
  pdf_image: "sha256:..."
  max_pdf_fetches: 4
  knowledge_max_mib: 128
  knowledge_ttl_days: 30
  knowledge_max_entries: 256
  allowed_hosts:
    - doc.rust-lang.org
    - docs.python.org
    - docs.ros.org
    - docs.pytorch.org
    - pytorch.org
    - huggingface.co
    - arxiv.org
    - export.arxiv.org
    - openaccess.thecvf.com
    - proceedings.mlr.press
    - openreview.net
    - docs.searxng.org
    - github.com
    - docs.github.com
  agent:
    max_iterations: 32
    max_tool_calls: 48
    max_total_tokens: 600000
    max_completion_tokens: 18000
    report_reserved_tokens: 4096
    report_reserved_total_tokens: 24000
    require_approval: false
    system_prompt: |
      ...
```

Key notes:
- `allowed_hosts` uses **exact hostname matching** (subdomains are not implicitly allowed).
- `max_page_chars` limits the initial HTML preview returned to the model; the full extracted text (within the 2 MiB network limit) is cached locally for `search_in_page` and `read_page_section`.
- `pdf_image` must be a 64-hex-digit `sha256:...` Podman image ID built from `Containerfile.pdf`. Omitting it disables PDF tools.
- `report_reserved_tokens` (default `4096`) and `report_reserved_total_tokens` (default `24000`) reserve completion/total token headroom for the final `submit_research_report` phase.

## Git Hygiene (`.gitignore`)

Local state, run logs, checkpoints, caches, and agent project Git histories must stay out of the framework repository:

```gitignore
.venv/
__pycache__/
*.pyc
.pytest_cache/
.env
.env.*
*.log
versions/
runs/
plans/
task_states/
task_workspace_claims/
research_results/
research_knowledge/
research_runs/
*.zip
*.pre_*
```
