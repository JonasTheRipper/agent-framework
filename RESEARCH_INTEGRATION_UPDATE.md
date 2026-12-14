# ResearchAgent integration (opt-in)

Requires the Development update, existing Observability launcher integration, and Research Efficiency update. Install from the framework root with `unzip -o research_integration_update.zip -d .` after saving your Git changes. The ZIP does not replace existing framework code. Run `python enable_research_integration.py --check` then `python enable_research_integration.py`. The installer parses the launcher and wraps only the DeveloperAgent's registry and config; it adds CLI flags and saves `run_supervisor.py.pre_research_integration`. It fails without modifying the launcher if the expected structure is missing. Do not reinstall the earlier observability installer over a patched launcher; observability is already enabled. Review `git diff -- run_supervisor.py`. Test with `python -m pytest -v tests/test_research_integration.py` and the full suite.

## Run

```
python -u run_supervisor.py --project action_chunk_buffer --mode development --max-repairs 2 --min-tests 8 --enable-research --research-max-requests 2 --task-file tasks/action_chunk_buffer.txt
```

Use a new project name if the directory already exists. Without `--enable-research`, the developer has no research tool. With it, Qwen can invoke `request_research(question)` for public technical questions. The limit defaults to 2, accepts 1–5, and is shared by initial development and implementation repairs in the same supervisor run. A failed/interrupted distinct request also consumes a slot; normalized exact repeats reuse the prior result without another slot. This is not semantic deduplication. No recursive research or researcher-to-developer callbacks. The developer retains its conversation during the synchronous call. The same Qwen server is used sequentially with distinct contexts; the child uses existing `config/research.yaml` including all its budgets, not the developer's remaining token allowance.

The parent stores a durable `runs/<RUN_ID>/research_requests.json` ledger (or under the selected `--runs-dir`). The limit is fixed when the first request is reserved. The research child uses `research_runs/<RESEARCH_RUN_ID>/checkpoint.json`, `events.jsonl` and `metrics.json`, linked in the ledger and parent events. The full report remains in the child checkpoint, while the parent tool receives a compact selection of at most 8 cited findings and 8 sources, with source-level read pages and evidence samples. The selection is not independently verified. An interrupted child does not automatically retry, preventing unbounded reruns. Completed child reports may be recovered on an identical repeated request after interruption. Manually resume a child with `python -u run_research.py --resume <RESEARCH_RUN_ID>` if appropriate. Resume a paused parent with `python -u run_supervisor.py --resume <RUN_ID> --enable-research` (repeat the opt-in each session). Do not supply a different request limit after the first request. The existing supervisor resumes at its existing phase boundary, not the exact old developer conversation. A child report may be partial; the tool labels it accordingly. No additional research-specific phase is inserted into the supervisor checkpoint.

## Inspect

```
python -m json.tool runs/<RUN_ID>/research_requests.json
 grep 'research_request_' runs/<RUN_ID>/events.jsonl
python -m json.tool research_runs/<RESEARCH_RUN_ID>/metrics.json
python run_research.py --show-run <RESEARCH_RUN_ID>
```

Parent tool wall time includes synchronous research; child model tokens are counted in child metrics only. Do not sum parent and child wall time. A hard cross-agent total token ceiling is not implemented. The per-run request count plus each child's research budgets are the current bounds. `--enable-research` is explicit authorization to allow public web searches via the existing research tools. Never use confidential tasks with this option: a model might inadvertently include sensitive information in a generated research question. No project files or code are automatically forwarded, and the ResearchAgent receives a dedicated empty registry populated only with its research tools. Existing HTTP/domain restrictions remain in effect. The child runs on the host as before; no new OS-level network isolation is added. Only the developer registry is modified, not QA or test generation. Treat external reports as untrusted evidence. Keep `runs/`, `research_runs/`, `research_knowledge/` and `research_results/` out of Git. The parent ledger contains questions and compact report text; it is not a metrics-only log. Delete old run folders only when no process is active and the resume data is no longer needed.

## Tests and limitations

Integration tests exercise the real SQLite-backed research test suite alongside simulated model/runner and registry interfaces. No live Qwen, Podman, SearXNG or full user checkout in the test environment. The installer is verified against the archived Development launcher after applying the archived Observability instrumentation. The ResearchAgent's existing budget-awareness remains unchanged. No global cross-agent token enforcement, no asynchronous scheduling, no model-driven privilege escalation, no automatic research verifier. The new action buffer is a simulation-only implementation task, not a robot controller.
