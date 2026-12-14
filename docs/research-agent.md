# ResearchAgent Guide

`ResearchAgent` performs source-grounded web, documentation, and PDF paper research using local SearXNG, an allowlisted HTTPS reader, an isolated Poppler PDF container, a persistent SQLite FTS5 document cache, budget awareness, and resumable checkpoints.

## CLI Usage (`run_research.py`)

```bash
# Run a research query and export report JSON (never overwrites existing --output)
python -u run_research.py \
  --query 'Compare ACT (2304.13705), pi0 (2410.24164) and RTC (2506.07339). Read original PDF methodology and evaluation sections.' \
  --output research_results/action_chunking_v3.json

# Read a multiline task from file
python -u run_research.py --task-file tasks/research.txt --output research_results/report.json

# Disable persistent knowledge cache for new fetches in this run
python -u run_research.py --query 'Research Rust iterators' --no-knowledge

# Manage persistent SQLite FTS5 knowledge store
python run_research.py --knowledge stats
python run_research.py --knowledge prune
python run_research.py --knowledge clear --yes

# Inspect, resume, or clean up research run checkpoints
python run_research.py --list-runs
python run_research.py --show-run RUN_ID
python -u run_research.py --resume RUN_ID --output research_results/resumed.json
python run_research.py --delete-run RUN_ID --yes
python run_research.py --prune-runs --yes
```

- `--prune-runs --yes` deletes only `finished` checkpoints; `paused` and `partial` runs are kept.
- `--knowledge clear --yes` clears only the persistent document cache (and runs `VACUUM`); checkpoints and exported reports remain untouched.
- All CLI operations share an exclusive lock — do not run parallel standalone research sessions against the same store.

## Research Tools

| Tool | Parameters | Purpose |
|---|---|---|
| `search_web` | `query` | General web search via local SearXNG |
| `search_papers` | `query` | SearXNG `science` category (depends on configured upstream engines) |
| `search_documentation` | `query`, `ecosystem` | Official docs for `rust`, `python`, `ros`, `pytorch`, `huggingface` |
| `search_knowledge` | `query` | Full-text BM25 search over the local SQLite FTS5 document cache; returns fresh run-local source IDs |
| `fetch_webpage` | `source_id` | Fetches an allowlisted HTTPS HTML/text source (or reuses valid cache), caches full extracted text, returns initial preview |
| `search_in_page` | `source_id`, `query`, `mode`, `context_chars` | Searches cached HTML text (`mode: "literal"` default, or `mode: "keywords"` ranked window search; max 3 hits) |
| `read_page_section` | `source_id`, `start`, `length` | Reads a Unicode character slice (max 6,000 chars) from a cached HTML page; returns `next_start` |
| `fetch_pdf` | `source_id` | Downloads PDF (up to 32 MiB) from an allowlisted host (canonicalizes modern arXiv abs/html links to `/pdf/`), extracts text in isolated Podman container (up to 60 physical pages / 1 MiB text), returns metadata |
| `search_in_pdf` | `source_id`, `query`, `mode`, `context_chars`, `page` | Searches cached PDF text (`literal` or `keywords`, optional 1-based physical `page` filter; max 3 hits) |
| `read_pdf_page` | `source_id`, `page`, `start`, `length` | Reads text from a specific 1-based physical PDF page with page-local Unicode offsets |
| `submit_research_report` | `summary`, `findings`, `limitations` | Final structured report submission in a separate final tool call |

Example ranked keyword search in a PDF:

```json
{"source_id": "S1", "query": "action horizon inference latency", "mode": "keywords", "context_chars": 700, "page": 16}
```

## Persistent Document Cache (`research_knowledge/knowledge.sqlite3`)

- Stores extracted HTML text and per-page extracted PDF text indexed with SQLite FTS5/BM25 (no raw PDF files, no model chat history, no old reports).
- Defaults: `128 MiB` SQLite max size (`max_page_count`), `256` entries, `30` days TTL (from original retrieval timestamp), LRU eviction, and a conservative 1/3 payload budget for FTS index overhead.
- Cached fetches still respect the current `allowed_hosts` allowlist and retain their original retrieval timestamp. A cache hit is not a fresh upstream verification.

## Checkpoints & Resume (`research_runs/<RUN_ID>/checkpoint.json`)

- Persists task, registered sources, read sections, extracted documents, counters, and any partial/final report via atomic fsync replacement.
- Does **not** persist raw model chat history or KV cache; `--resume` rebuilds a fresh bounded context from collected sources and read sections while preserving source IDs and counters.
- If a run stopped because budgets were exhausted, increase the relevant limits in `config/research.yaml` before resuming.

## Budget Awareness & Report Reserve

Before every model request, the framework appends a transient `FRAMEWORK_BUDGET` JSON status block to the last user/tool message (not persisted in conversation history). It reports:
- Global `remaining` and `research_remaining` counts (iterations, tool calls, total tokens, completion tokens) after reserving headroom for finalization.
- Local allowances (`searches`, `fetches`, `pdf_fetches`, `document_reads`).
- `pressure` level: `low` (< 50%), `normal` (>= 50%), `high` (>= 75%), `critical` (>= 90% or in `report_only` phase).

Hard enforcement always lives in the host loop:
- Two iterations, two tool slots, and configurable token reserves (`report_reserved_tokens`, `report_reserved_total_tokens`) are held for final report submission.
- When research headroom is exhausted, the agent transitions to `report_only` mode with only `submit_research_report` available.
- **Exit codes**:
  - `0` (`finished`): normal report submitted.
  - `2` (`partial`): budget-constrained completion (or honest fallback report containing collected sources with empty findings if synthesis failed).
  - `1` (`paused`): error or interruption (resumable via `--resume`).

## Report Schema

A saved `ResearchReport` JSON contains:
- `question`, `summary`: task and synthesis.
- `findings`: list of `{claim, source_ids, confidence}` (`high`, `medium`, `low`). High confidence requires at least one fetched HTML page or at least one read PDF passage (snippet-only claims cannot be marked `high`).
- `sources`: registered URLs, titles, `access` (`snippet` / `page` / `pdf`), timestamps, previews, `truncated`, PDF metadata (`pdf_url`, `pdf_pages`, `pdf_truncated`), and actual returned `sections` (with `page: null` for HTML or 1-based physical page for PDF, plus Unicode offsets).
- `limitations`: explicit gaps and caveats.

Source IDs (`S1`, `S2`, …) are run-local and verify reference provenance, not factual truth or entailment. Always verify citations and numbers before scientific or production use.
