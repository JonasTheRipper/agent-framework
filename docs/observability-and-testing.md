# Observability, Metrics & Testing

Both `Supervisor` runs (`runs/<RUN_ID>/`) and `ResearchAgent` runs (`research_runs/<RUN_ID>/`) are instrumented via `RunLogger`, `ObservedBackend`, and `ObservedToolRegistry`.

## Persisted Artifacts

```text
runs/<RUN_ID>/
├── checkpoint.json          # Supervisor workflow state & review rounds
├── events.jsonl             # Append-only structured event log (fsynced)
├── metrics.json             # Atomically replaced aggregate summary
└── research_requests.json   # Opt-in developer->research ledger (when --enable-research used)

research_runs/<RUN_ID>/
├── checkpoint.json          # Research task, sources, sections, counters & report
├── events.jsonl             # Append-only event log (includes research_budget & research_cache_lookup)
└── metrics.json             # Aggregated model, token, timing & tool metrics
```

`events.jsonl` deliberately omits raw prompts, source code, and fetched web/PDF excerpts (checkpoints and `research_requests.json` do contain tasks and evidence, so keep those directories out of Git).

## Inspecting Runs

```bash
# Inspect a Supervisor run
python -m json.tool runs/<RUN_ID>/metrics.json
tail -f runs/<RUN_ID>/events.jsonl
grep 'agent_budget_status' runs/<RUN_ID>/events.jsonl | tail -n 5
grep -E 'agent_progress_(warning|stop)' runs/<RUN_ID>/events.jsonl
grep 'agent_context_status' runs/<RUN_ID>/events.jsonl | tail -n 5
grep 'research_request_' runs/<RUN_ID>/events.jsonl

# Inspect the latest ResearchAgent run
latest=$(ls -1t research_runs | head -n 1)
python -m json.tool "research_runs/$latest/metrics.json"
grep 'research_budget' "research_runs/$latest/events.jsonl" | tail -n 3
grep 'research_cache_lookup' "research_runs/$latest/events.jsonl"
```

### What `metrics.json` Captures
- **Sessions & Wall Time**: `sessions_started`, `sessions_completed`, `completed_session_wall_seconds` (aggregated across resumes).
- **Model Calls & Tokens**: `model_calls_started`, `model_responses`, `model_exceptions`, `truncated_responses`, `prompt_tokens`, `completion_tokens`, `total_tokens`, `reasoning_tokens`, `cached_prompt_tokens`, `llama_cache_n`, `generation_tokens_per_second`. Missing counters are reported as `null`, never fabricated as `0`.
- **Loop Recovery**: `generation_loops_detected`, `generation_retries`, `generation_recovery_successes`, `generation_recovery_failures`, `generation_discarded_wall_seconds`.
- **Tools**: `tool_calls_started`, `tool_results`, `tool_exceptions`, `tool_non_success`, `tool_unknown_outcome`, `tool_calls_by_name`, `tool_wall_seconds`. (Note: search tools without a `returncode` or `accepted` boolean are classified as `unknown` outcome by `ObservedToolRegistry` — this is normal, not an error.)
- **Phase Breakdown**: `by_phase` groups metrics by workflow phase (`development_running`, `review_running`, `research`, `report_only`, etc.).
- **Parent vs. Child Research**: When `--enable-research` is used, parent `tool_wall_seconds` includes synchronous child research time, while child model tokens are recorded only in the child's `research_runs/<RESEARCH_RUN_ID>/metrics.json`. Do not sum parent and child wall times.

## Running the Test Suite

From the repository root with `.venv` activated:

```bash
# Full test suite
python -m pytest -v tests/

# Targeted suites
python -m pytest -v tests/test_loop_detector.py
python -m pytest -v tests/test_line_editing.py
python -m pytest -v tests/test_supervisor_budgets.py
python -m pytest -v tests/test_progress_detector.py
python -m pytest -v tests/test_context_manager.py
python -m pytest -v tests/test_planning_agent.py tests/test_task_scheduler.py tests/test_task_context.py tests/test_planned_supervisor.py tests/test_research_artifact.py tests/test_planned_budget.py
python -m pytest -v tests/test_research.py tests/test_document_research.py tests/test_pdf_research.py tests/test_research_persistence.py tests/test_research_efficiency.py
python -m pytest -v tests/test_research_integration.py

# Planned supervisor preflight check (offline)
python run_planned_supervisor.py --check

# Syntax / bytecode check
python -m py_compile run_supervisor.py orchestration/supervisor.py orchestration/supervisor_budget.py run_research.py backends/qwen_backend.py tools/filesystem_tools.py tools/line_editing.py
```

Unit tests use real SQLite/FTS5, real temporary filesystems, and mocked network/Podman/LLM responses. Passing unit tests do not replace live smoke tests against `llama-server`, rootless Podman, and SearXNG.

## Troubleshooting

| Symptom | Checks & Resolution |
|---|---|
| Model unreachable | Check `curl http://127.0.0.1:8080/health`, `systemctl status qwen.service`, and service logs |
| Truncated response (`finish_reason == "length"`) | Check `max_tokens` in `backends.yaml` and agent budgets; resume paused run after adjusting |
| Reasoning loops | Confirm `stream: true` in `backends.yaml`; inspect `generation_loops_detected` and sampling parameters |
| Workspace mount error | Verify `mountpoint`, `findmnt`, `df -h`, and ownership of `/srv/agent-workspaces/{python,rust,testing}` |
| Cargo offline build fails | Check digest-pinned Rust image and pre-cached dependencies; do not enable container networking |
| SearXNG returns 403 or empty results | Verify `formats: [html, json]` in `settings.yml`, inspect `podman logs --tail 80 agent-searxng`, check upstream rate limits |
| Web/PDF fetch fails | Check HTTPS on port 443, exact `allowed_hosts` match, public IPv4 DNS, HTTP 200 (redirects are blocked), content type, and size/timeout limits |
| PDF tools missing | Confirm `research.pdf_image` is set to the 64-hex `sha256:...` ID from `podman build -f Containerfile.pdf` |
| Stale revision on `replace_lines` / `insert_lines` | Re-read the target line range with `read_lines` before retrying; revisions are invalidated on every edit attempt and after resume |
| Partial research report (exit code 2) | Budget reserve triggered `report_only` finalization; increase `research.agent` budgets in `config/research.yaml` and `--resume RUN_ID` if needed |
