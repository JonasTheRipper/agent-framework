# Agent Framework

Local, modular multi-agent framework for autonomous software development, independent quality assurance, and source-grounded web/PDF research powered by a self-hosted LLM (`llama-server` / Qwen). Agents share one local LLM server while keeping their roles, tools, workspaces, budgets, and conversation contexts strictly separated.

## Architecture

```mermaid
flowchart TD
  U[User / CLI] --> S[Supervisor]
  U --> R[ResearchAgent]
  S --> D[DeveloperAgent]
  S --> G[TestGenerator]
  S --> T[TestingAgent]
  S --> F[TestRepairAgent]
  D -->|opt-in request_research| RC[ResearchCoordinator]
  RC --> R
  D --> W[Development Workspace]
  G --> V[Independent Review Workspace]
  T --> V
  F --> V
  D --> B[QwenBackend]
  G --> B
  T --> B
  F --> B
  R --> B
  B --> L[LoopDetector / GenerationRecovery]
  L --> Q[llama-server / Qwen]
  R --> X[SearXNG / Pinned HTTPS Reader]
  R --> PDF[Isolated Podman PDF Parser]
  R --> KS[SQLite FTS5 Knowledge Store]
  R --> P[ResearchReport JSON + Checkpoints]
  S --> C[CheckpointManager / GitManager / RunLogger]
```

### Core Components

| Component | Responsibility |
|---|---|
| `QwenBackend` | OpenAI-compatible local inference, SSE streaming, tool calls, usage & timings |
| `LoopDetector` & `GenerationRecovery` | Detects exact repetition loops in streamed reasoning and retries with adjusted sampling |
| `ToolAgent` | Generic tool-calling agent loop with iteration, tool-call, and token budgets |
| `DeveloperAgent` | Implements and repairs Rust/Python code using sandboxed filesystem, line-editing, and Cargo tools |
| `TestGenerator` | Appends independent Rust integration tests while preserving existing tests |
| `TestingAgent` | Runs tests in an isolated snapshot, classifies findings by root cause, and submits `TestReport` |
| `TestRepairAgent` | Fixes verified defects in independent tests without touching implementation code |
| `Supervisor` | Deterministic orchestration: initial development, test generation, review, split repair/review budgets, budget awareness, checkpoints, and rollback |
| `ProgressDetector` & `ContextManager` | Detects stalled/repeated tool-outcome loops (`ProgressStalledError`) and compacts superseded historical tool outputs in the model view |
| `ResearchCoordinator` | Opt-in synchronous bridge allowing `DeveloperAgent` to call `request_research(question)` within strict limits |
| `ResearchAgent` | Standalone web & PDF research with SQLite FTS5 persistence, budget awareness, ranked search, and source-ID citations |
| `WorkspaceManager` | Atomic isolated snapshots between mounted developer and testing workspaces |
| `GitManager` | Host-controlled bare Git repositories (`versions/`) with atomic `renameat2` rollback |
| `CheckpointManager` & `RunLogger` | Atomic fsync checkpoints, exclusive run locks, append-only `events.jsonl`, and `metrics.json` |

## Project Structure

```text
agent-framework/
├── agents/                 # Agent roles (ToolAgent, Developer, Testing, Research)
├── backends/               # QwenBackend, LoopDetector, GenerationRecovery
├── config/                 # backends.yaml, agents.yaml, sandboxes.yaml, supervisor.yaml, progress.yaml, context.yaml, research.yaml
├── docs/                   # Detailed documentation
├── observability/          # RunLogger, metrics aggregation, instrumentation wrappers
├── orchestration/          # Supervisor, WorkspaceManager, CheckpointManager, GitManager, ResearchCoordinator
├── reports/                # TestReport and ResearchReport dataclasses
├── research/               # SearXNG provider, pinned HTTPS reader, PDF parser, FTS5 store, budget & search
├── sandboxes/              # Rootless Podman sandboxes (Python & Rust)
├── tools/                  # Validated tool registry, filesystem, line-editing, Cargo, report & research tools
├── tests/                  # Pytest unit and integration test suite
├── tasks/                  # Multiline task prompt files
├── Containerfile.pdf       # Isolated Poppler (`pdftotext`) container image definition
├── run_supervisor.py       # Supervised development & maintenance CLI
├── run_research.py         # Standalone research, knowledge-store & checkpoint CLI
├── run_git_checkpoint.py   # Manual project Git checkpoint/diff/restore CLI
├── runs/                   # Local supervisor checkpoints, ledgers, events & metrics (gitignored)
├── research_runs/          # Local research checkpoints, events & metrics (gitignored)
├── research_knowledge/     # Local SQLite FTS5 document cache (gitignored)
├── research_results/       # Exported JSON research reports (gitignored)
└── versions/               # Local bare Git histories for agent crates (gitignored)
```

## Quick Start

Activate the virtual environment from the repository root:

```bash
source .venv/bin/activate
```

### Run a Supervised Development Task

```bash
python -u run_supervisor.py \
  --project generic_stack --mode development \
  --max-repairs 3 --min-tests 37 \
  --task-file tasks/queue.txt
```

To allow the developer agent to delegate public technical questions to `ResearchAgent` (opt-in):

```bash
python -u run_supervisor.py \
  --project action_chunk_buffer --mode development \
  --max-repairs 2 --min-tests 8 \
  --enable-research --research-max-requests 2 \
  --task-file tasks/action_chunk_buffer.txt
```

### Run Standalone Research

```bash
python -u run_research.py \
  --query 'Explain Rust ownership using official documentation.' \
  --output research_results/rust_ownership.json
```

### Run the Test Suite

```bash
python -m pytest -v tests/
```

## Documentation

All detailed guides live in [`docs/`](docs/):

- **[Installation & Environment Setup](docs/installation.md)** — Arch Linux prerequisites, `llama.cpp`/Qwen server, mounted loop workspaces, digest-pinned Podman images, SearXNG, PDF parser image (`Containerfile.pdf`), SQLite FTS5, and update installers.
- **[Configuration Reference](docs/configuration.md)** — All options in `backends.yaml`, `agents.yaml`, `sandboxes.yaml`, `research.yaml`, and `.gitignore` hygiene.
- **[Development Supervisor, Git & Line Editing](docs/development-supervisor.md)** — Development & maintenance modes, checkpoints & resume, Git version control & rollback, opt-in `request_research` integration, and line-based file editing tools.
- **[ResearchAgent Guide](docs/research-agent.md)** — HTML & PDF research, document cache, ranked keyword search, SQLite FTS5 knowledge store, budget awareness (`FRAMEWORK_BUDGET`), checkpoints, and report schemas.
- **[Observability, Metrics & Testing](docs/observability-and-testing.md)** — `events.jsonl` and `metrics.json` for Supervisor and Research runs, loop recovery metrics, pytest commands, and troubleshooting.
- **[Security Model, Limits & Roadmap](docs/security-and-limits.md)** — Sandbox isolation, network/DNS/TLS pinning, PDF parser containment, prompt-injection boundaries, and known limitations.

## License

Licensed under the [MIT License](LICENSE).
