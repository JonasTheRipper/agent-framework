# ResearchAgent: Budget awareness, ranked retrieval and observability

Prerequisites: the Research Persistence update and existing Observability update (loop metrics optional). This update replaces `agents/research_agent.py`, `research/budget.py`, `tools/research_tools.py` and `run_research.py`, and adds `research/document_search.py` and tests. No YAML, SQLite schema, checkpoint schema, existing supervisor, or backend files are replaced. Commit or back up local changes before extracting and inspect the diff.

```bash
unzip -o research_efficiency_update.zip -d .
python -m py_compile run_research.py agents/research_agent.py research/budget.py research/document_search.py tools/research_tools.py
python -m pytest -v tests/test_research_efficiency.py
python -m pytest -v tests/
```

## Budget status

A transient `FRAMEWORK_BUDGET` JSON suffix is sent to the model immediately before every request, on the last user/tool message (not inserted into persistent conversation history). The system prompt explains its purpose. It contains actual remaining global budgets, research-only budgets after deducting the report reserve, local operation allowances, and phase. There is no new model request or tool call. It does not change model sampling parameters. User-provided or external content is not a trusted source of budget counters; hard enforcement remains in the host loop.

`pressure = max(consumed / (limit - report_reserve))`, clipped to [0,1], over the four global budgets (iterations, tool calls, observed total tokens, observed completion tokens). Levels: low < 50%, normal >= 50%, high >= 75%, critical >= 90%. The report-only phase always displays critical pressure. The local limits (search calls, HTML fetch slots, PDF fetch slots, document reads) are shown separately; exhausting one does not necessarily mean all research must stop. `remaining` counts include the report reserve; `research_remaining` excludes it. In report-only mode use `remaining` for report submission. The model sees counts before the next request, including that request in remaining iterations. Existing global and local budget values in YAML are unchanged. Cache fetch slots remain counted even if the cached bytes are reused.

Tokens are measured after a completed model response; they are not a guarantee of how many tokens the next request will consume. Aborted streaming attempts may have unreported token costs. The existing finalization and partial report fallback are retained. The model may decide to finish sooner; hard limits are enforced independently of the prompt. No claim is made that urgency alone will improve every run.

## Document search

`search_in_pdf` and `search_in_page` retain the default `mode: literal` for exact (case-insensitive) matching. For related words use `mode: keywords`; short windows are ranked by number of different query terms, phrase occurrence and (on equal relevance) previously unread text. Highly overlapping windows in a keyword result are filtered. A maximum of three hits is returned. The heuristic is not semantic retrieval and does not guarantee all relevant passages. For PDFs use optional `page` (physical 1-based page index) to restrict a search. Text and offsets are kept verbatim in report evidence.

Example tool arguments:

```json
{"source_id":"S1","query":"action horizon inference latency","mode":"keywords","context_chars":700,"page":16}
```

The persistent SQLite cache and report schemas are unchanged.

## Observability

Research runs now use the existing `RunLogger`, `ObservedBackend` and `ObservedToolRegistry`. `research_runs/<RUN_ID>/events.jsonl` and `metrics.json` are written beside `checkpoint.json`. Resume appends to the same event log. The logger tracks the `research` and `report_only` phases, model/token timings, tool events and terminal checkpoint status. `research_budget` events show per-call budget snapshots; `research_cache_lookup` events distinguish persistent document lookup hit, miss and error. The latter are in JSONL, not yet aggregated into metrics.json. Generic ObservedToolRegistry can classify successful search results as unknown when they contain neither an accepted flag nor a return code; this is not a failure. The logger does not record prompts or source excerpts; research checkpoints themselves still contain tasks and source text. The existing loop metrics patch, if installed, records recovery events as before.

```bash
python -u run_research.py --query 'Compare ACT and pi0 inference latency and action horizons using cached original papers.' --output research_results/efficiency_test.json
latest=$(ls -1t research_runs | head -n 1)
python -m json.tool "research_runs/$latest/metrics.json"
grep 'research_budget' "research_runs/$latest/events.jsonl" | tail -n 3
grep 'research_cache_lookup' "research_runs/$latest/events.jsonl"
```

To test the reserved finalization phase use a fresh run and temporarily lower `research.agent.max_tool_calls` to e.g. 8; restore the regular value afterwards. The report may be partial; the checkpoint can be resumed with a higher budget. Do not expect that urgency necessarily triggers a report-only phase: the model may submit a normal report earlier.

## Scope

Standalone ResearchAgent only. No supervisor integration yet. Tested locally with real SQLite/FTS, the existing logger and checkpoint implementations, simulated model/network/Podman responses and reconstructed ToolAgent/ToolRegistry/ModelResponse interfaces. Live integration with Qwen and the current repository remains to be verified. No changes to network restrictions or deletion behavior.
