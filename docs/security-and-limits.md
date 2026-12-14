# Security Model, Limits & Roadmap

The framework applies defense in depth across host permissions, rootless containers, offline execution, network allowlists, and atomic persistence. These controls are **defense in depth, not a formal VM or hardware security boundary**.

## Execution & Filesystem Isolation

- **Unprivileged host user**: Neither the framework nor sandboxes may run as `root` (`PodmanSandbox` refuses `euid == 0`).
- **Offline code sandboxes**: Python and Rust sandboxes enforce `--network=none`, `--pull=never`, `--userns=keep-id`, `--cap-drop=ALL`, `--security-opt=no-new-privileges`, `--read-only`, `--http-proxy=false`, `--log-driver=none`, plus memory/CPU/PID/timeout/output caps.
- **Separated workspaces**: Developer (`/srv/agent-workspaces/rust`) and testing (`/srv/agent-workspaces/testing`) must be distinct mounted filesystems. Current limitation: a container still sees other crates inside its own mounted workspace; per-project bind-mount isolation is future work.
- **Host-controlled Git & checkpoints**: `GitManager` stores bare repositories in `versions/` outside all workspaces, disables Git hooks/config inheritance, checks `O_NOFOLLOW` / regular-file / single-link invariants, uses compare-and-swap `update-ref`, and restores atomically via Linux `renameat2(RENAME_EXCHANGE)` while preserving `.rollback-*` backups.
- **Line editing**: Runs inside `PythonSandbox` under `/workspace`; rejects absolute paths, `..`, symlinks, hardlinks, and special files; verifies full-file SHA-256 before atomic same-directory rename. Not a concurrent compare-and-swap against external writers — never edit a workspace concurrently.

## Network & Research Boundaries

- **SearXNG**: Runs in its own rootless Podman container bound to `127.0.0.1:8888` with no project mounts. Do **not** expose it over LAN or a Cloudflare Tunnel (`limiter: false` is intended for local-only use). Search queries leave the host to upstream engines — never send credentials, secrets, or confidential project data in queries (including when using `--enable-research`).
- **Pinned HTTPS reader (`research/network.py`)**:
  - HTTPS on port 443 only, no environment proxies, no IP literals, no credentials in URLs.
  - Exact administrator `allowed_hosts` match.
  - Public IPv4 DNS validation (rejects loopback, private, link-local, multicast, reserved, IPv4-mapped addresses) and connects directly to the checked IP while verifying TLS against the original hostname.
  - Rejects redirects, compressed responses, and unsupported content types; enforces response byte and read-deadline bounds.
  - Known limit: DNS resolution and header reads are not covered by a single hard end-to-end wall-clock timeout, and the Python HTTP downloader runs as the host user (`jb`).
- **Isolated PDF parser (`research/pdf_reader.py`)**:
  - Runs `pdftotext` inside a dedicated offline, read-only rootless Podman container (`512 MiB` RAM, `1` CPU, `64` PIDs, `40s` timeout, no project mounts).
  - PDF bytes are piped via stdin from a temporary file (never mounted into the container, never parsed on the host).
  - Hard bounds: `32 MiB` max PDF size, `60` physical pages extracted, `1 MiB` max text output (fails closed if exceeded).
  - Known limit: no OCR, figure/equation understanding, or reliable multi-column table reconstruction.

## Untrusted Content & Human Oversight

- **Prompt injection**: External web pages, PDFs, and search snippets are untrusted evidence, never instructions.
- **No automated truth verification**: Valid source IDs (`S1`, `S2`, …) and high-confidence gates check provenance and whether a page/passage was read, **not** whether the model's claim actually follows from the source.
- **Knowledge cache trust**: `research_knowledge/knowledge.sqlite3` is modifiable by any local process with file access and is not a trust boundary against a compromised host.
- **Human review**: Code changes, generated tests, research reports, and rollbacks still require human review for critical work.

## Known Limitations & Roadmap

1. **Per-project sandbox isolation**: Mount only the active crate directory instead of the entire language workspace.
2. **Isolated network worker**: Move outbound HTTP fetching out of the host user process into a dedicated egress-filtered worker.
3. **Cross-agent budget & verification**: Global cross-agent token ceilings when `--enable-research` is enabled, plus automated source-entailment / claim verification.
4. **Interactive frontend**: Web-based control plane for launching runs, live streaming reasoning/tool calls, interactive approvals, report inspection, and Git diffs.
5. **Parallelism & planning**: Multi-crate / concurrent agent execution and structured planning phases.
