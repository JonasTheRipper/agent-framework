# ResearchAgent – PDF support (v3)

Apply to the document-cache version of the research agent, including the corrected
`run_research.py`. Save/commit existing work before extracting. The archive does
not change `config/research.yaml`, `config/backends.yaml`, or existing test files.

## Install on Framework (rootless Podman, as jb)

```bash
unzip -o research_pdf_update.zip -d .
# Build a dedicated local image, with network only for dependency installation.
podman build -t localhost/agent-pdf:1 -f Containerfile.pdf .
podman image inspect --format '{{.Id}}' localhost/agent-pdf:1
```

The build is not reproducible by default (mutable base tag and apt packages).
For each experiment keep the exact image ID and rebuild only deliberately.
Paste the printed `sha256:...` into the existing `research:` mapping:

```yaml
research:
  # ... existing configuration ...
  pdf_image: "sha256:REPLACE_WITH_THE_REAL_64_HEX_DIGIT_ID"
  max_pdf_fetches: 4
  max_document_reads: 24
```

Do not create a second `research:` mapping. If `max_document_reads` already
exists, retain its existing value. Without `pdf_image`, the new PDF tools are
not registered and HTML research works as before. No new Python packages are
needed. `pdftotext` is installed in the container, not on the host. The PDF
image is separate from the Python/Rust sandboxes and SearXNG.

## Verify

```bash
python -m py_compile run_research.py research/pdf_reader.py tools/research_tools.py agents/research_agent.py reports/research_report.py
python -m pytest -v tests/test_research.py tests/test_document_research.py tests/test_pdf_research.py
python -m pytest -v tests/
```

Optional container smoke test with a trusted local PDF (replace `paper.pdf`):

```bash
image=$(podman image inspect --format '{{.Id}}' localhost/agent-pdf:1)
podman run --rm -i --pull=never --network=none --userns=keep-id \
  --cap-drop=ALL --security-opt=no-new-privileges --read-only \
  --memory=512m --cpus=1 --pids-limit=64 --timeout 40 \
  --http-proxy=false --log-driver=none \
  "$image" -f 1 -l 1 -layout -enc UTF-8 - - < paper.pdf
```

## Research

```bash
mkdir -p research_results
python -u run_research.py \
  --query 'Compare ACT (2304.13705), pi0 (2410.24164) and RTC (2506.07339). Read the original PDF methodology and evaluation sections. Prioritize depth over breadth. Cite actual source IDs and physical PDF page numbers for each major claim. Distinguish results and limitations.' \
  --output research_results/action_chunking_v3.json
```

Output files must not already exist. Existing CLI options are unchanged.
Expected tool sequence: search_papers / search_web -> fetch_pdf -> search_in_pdf
/ read_pdf_page -> submit_research_report. The first call downloads into memory
and extracts text; it returns metadata, not the whole paper. The other tools
read cached text. A modern arXiv abs/html/PDF result can be mapped to its
canonical /pdf/ URL; version suffixes are preserved. Other PDF links must be
returned by search. Redirects are still rejected, so some papers will fail.

## Data schema

The existing source schema now has `pdf_url`, `pdf_pages` (number extracted,
not necessarily total pages), `pdf_truncated` and `access: pdf`. Existing HTML
sections use `page: null`; PDF sections have 1-based physical page numbers
and page-local Unicode offsets. PDF downloading alone is not reading evidence.
The report records actual returned passages, not the entire cached document.
The agent's high-confidence gate accepts a retrieved HTML page or at least one
read PDF passage for a cited source; it does not verify that a claim follows
from the source. Abstract HTML pages are still pages, not full papers. Page
numbers in claims remain model-written and require checking against sections.

## Limits and safety

- Exact administrator host allowlist, HTTPS, public DNS address validation and
  pinned IP/TLS hostname; no automatic redirects or arbitrary tool URLs.
- 32 MiB max per PDF; up to 60 physical pages extracted; 1 MiB max text output.
  A document exceeding the text limit fails closed instead of returning an
  ambiguous partial output. A 61st extracted page detects page-limit truncation.
- Rootless dedicated Podman container, no project mounts, no network, read-only
  root filesystem, dropped capabilities, no-new-privileges, 512 MiB/1 CPU/64 PIDs,
  timeout 40s plus a bounded client deadline. Cleanup is best effort.
- Input bytes are passed via a temporary file as stdin; no PDF file is mounted
  inside the container. PDFs are never executed on the host by this code.
- No OCR, equation/figure understanding or reliable table reconstruction.
  Poppler extracts text only; columns and mathematical notation can be garbled.
- The network downloader still runs as the host user with the existing HTTP
  transport; its DNS/socket timeouts do not guarantee a strict whole-request
  wall-clock bound. Podman isolation is defense in depth, not a VM boundary.
- Query data leaves the host via SearXNG. External documents are untrusted.
- Local document/PDF tests use a minimal Tool dataclass harness and mocked
  network/Podman subprocesses. Local Poppler was tested with a generated
  three-page fixture. Actual rootless Podman and remote Qwen integration remain
  to be validated on the Framework.
