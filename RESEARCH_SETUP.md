# ResearchAgent (standalone MVP)

Extract into the existing agent-framework root without replacing folders. Existing code/configuration is not modified. Requires the existing Python virtual environment (PyYAML, jsonschema), QwenBackend, ToolAgent, ToolRegistry and a locally running SearXNG instance with JSON search enabled. No new Python dependencies. Use a separate rootless Podman container for SearXNG; do not expose its port publicly or mount project files into it.

## SearXNG (run as jb, outside the agent project)

```bash
mkdir -p "$HOME/.config/agent-searxng"
chmod 700 "$HOME/.config/agent-searxng"
secret=$(python -c 'import secrets; print(secrets.token_hex(32))')
cat > "$HOME/.config/agent-searxng/settings.yml" <<EOF
use_default_settings: true
server:
  secret_key: "$secret"
  limiter: false
  image_proxy: false
search:
  formats:
    - html
    - json
EOF
unset secret
podman pull docker.io/searxng/searxng:latest
image=$(podman image inspect --format '{{index .RepoDigests 0}}' docker.io/searxng/searxng:latest)
podman run -d --name agent-searxng --pull=never \
  -p 127.0.0.1:8888:8080 --memory=1g --cpus=2 --pids-limit=256 \
  --security-opt=no-new-privileges \
  -v "$HOME/.config/agent-searxng:/etc/searxng:rw" \
  "$image"
```

If a container named agent-searxng already exists, inspect it rather than replacing it blindly. JSON search may fail if upstream engines rate-limit you. Inspect `podman logs --tail 80 agent-searxng`. The search service sends queries to external engines. Do not send sensitive project data or credentials. The limiter is disabled for this local-only setup; do not expose it via Cloudflare Tunnel or the LAN.

```bash
curl --get 'http://127.0.0.1:8888/search' --data-urlencode 'q=Rust ownership' --data 'format=json' | python -m json.tool
python -m pytest -v tests/test_research.py
python run_research.py --help
python -u run_research.py --query 'Explain Rust ownership using official documentation.'
```

`--task-file` reads multiline tasks; `--output` creates a JSON report at an explicit new path. No report is automatically transmitted to the DeveloperAgent. Search and fetch limits are in config/research.yaml. Fetching is restricted to exact allowlisted HTTPS hostnames, public IPv4 connections pinned to checked DNS results, normal certificate verification, no redirects, no proxy, and bounded response sizes. Pages requiring JavaScript, PDF extraction, compression or redirects are not supported. Search snippets from other domains can be cited with lower confidence; distinguish them from fetched pages. The science category is not a dedicated paper database; it depends on configured SearXNG engines. Socket timeouts and body deadlines are not a hard end-to-end deadline (DNS/header reads in particular). These controls are defense in depth, not a fully isolated network boundary: the Python reader runs on the host as jb, and the SearXNG service has outbound access. Keep code execution sandboxes offline. A separate restricted network worker and egress filtering are future work. Source IDs verify provenance of references, not the truth or relevance of the model's claims. Web content is untrusted and may contain prompt injection. Research reports should be checked before supplying them to another agent.
