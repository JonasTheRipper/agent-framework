# Research document update

Requires the existing ResearchAgent update. No extra dependencies. This ZIP updates five existing files (reader, report dataclasses, research tools, launcher and existing test) and adds one new test file, and adds these notes. Back up or commit local changes before extracting; inspect the diff. The existing config/research.yaml is not overwritten; optional `max_document_reads: 24` can be added under `research:`. The launcher appends instructions to your configured system prompt rather than replacing it.

```bash
python -m pytest -v tests/test_research.py tests/test_document_research.py
python -u run_research.py --query 'Find the Allocation behavior section of the Rust Vec FromIterator implementation and explain its guarantees.'
```

The initial fetch stays bounded by the current network limit (2 MiB default). It now caches full extracted text within the single research session and still returns only the initial preview. Search and section read use that cache, never make network requests, require an already-fetched source ID, and are limited by the separate document-read budget as well as overall ToolAgent budgets. Literal matches (not regex supplied by the model) are case-insensitive, return at most three matches and bounded surrounding context. Offsets refer to Python Unicode character indices in extracted text, not bytes, HTML line numbers or PDF pages. Section read returns next_start for sequential access. Returned excerpts are stored with offsets in the report's source.sections, but full documents are not serialized. `truncated` still describes the initial preview.

The previous network restrictions remain unchanged. No PDF support, persistent cache, source entailment checking, or automatic handoff to developer agents. The prompt discourages incomplete claims and invented IDs, but it does not prove that the report is factually correct. Reports may contain external copyrighted text; review before sharing.
