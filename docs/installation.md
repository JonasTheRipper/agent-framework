# Installation & Environment Setup

Reference environment: Arch Linux, AMD Radeon 8060S with 128 GB RAM, `llama.cpp` with Vulkan, Qwen GGUF model, rootless Podman, and Python 3.14. Other Linux distributions are possible, though `GitManager.restore()` requires Linux `renameat2(RENAME_EXCHANGE)` support.

## 1. System Prerequisites

As administrator (not the unprivileged agent user):

```bash
sudo pacman -Syu --needed git python python-pip podman curl unzip cmake ninja gcc vulkan-headers vulkan-radeon vulkan-tools
```

Ensure the unprivileged agent user (reference: `jb`) has valid `/etc/subuid` and `/etc/subgid` mappings and working user namespaces for rootless Podman. Do **not** grant broad `sudo` access to the agent user.

## 2. Repository & Python Virtual Environment

As the unprivileged user (`jb`):

```bash
podman info
mkdir -p ~/projects && cd ~/projects
git clone git@github.com:JonasTheRipper/agent-framework.git
cd agent-framework
python -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

Verify SQLite FTS5 support (included in Python's standard library on Arch, required by the persistent ResearchAgent knowledge store):

```bash
python - <<'PY'
import sqlite3
with sqlite3.connect(':memory:') as db:
    db.execute('CREATE VIRTUAL TABLE test USING fts5(body)')
    print('FTS5 available')
PY
```

## 3. Local LLM Server (`llama.cpp` / Qwen)

Build `llama.cpp` with Vulkan support (check out and record a tested commit):

```bash
git clone https://github.com/ggml-org/llama.cpp.git
cd llama.cpp
cmake -S . -B build -G Ninja -DGGML_VULKAN=ON -DCMAKE_BUILD_TYPE=Release
cmake --build build -j 4
build/bin/llama-server --help
```

Obtain a GGUF model from a trusted source (reference: `Qwen4-35B-A3B-Q8_0`) and start `llama-server` bound to localhost only:

```bash
build/bin/llama-server \
  -m /PATH/TO/model.gguf \
  --alias qwen --host 127.0.0.1 --port 8080 \
  -ngl 99 -c 131072
```

For persistent operation, run `llama-server` under a dedicated unprivileged systemd service (`qwen.service`) with read-only model access and local-only binding. Verify connectivity:

```bash
systemctl status qwen.service
curl -fsS http://127.0.0.1:8080/health
curl -fsS http://127.0.0.1:8080/v1/models | python -m json.tool
```

## 4. Mounted Agent Workspaces & Sandbox Images

Development and testing workspaces **must be separate mounted filesystems**, not just subdirectories. The reference layout uses bounded ext4 loop filesystems:

- `/srv/agent-workspaces/python` (2 GiB)
- `/srv/agent-workspaces/rust` (10 GiB)
- `/srv/agent-workspaces/testing` (10 GiB)

Example setup as administrator (only when the target image and mount do not already exist):

```bash
sudo mkdir -p /srv/agent-workspaces /srv/agent-images /srv/agent-workspaces/rust
sudo test ! -e /srv/agent-images/rust.img && \
  sudo fallocate -l 10G /srv/agent-images/rust.img && \
  sudo mkfs.ext4 /srv/agent-images/rust.img && \
  sudo mount -o loop,nodev,nosuid /srv/agent-images/rust.img /srv/agent-workspaces/rust && \
  sudo chown jb:jb /srv/agent-workspaces/rust
```

Repeat for `testing` (10G) and `python` (2G), and persist mounts in `/etc/fstab` with `loop,nodev,nosuid`. Verify as the normal user:

```bash
for name in python rust testing; do
  mountpoint /srv/agent-workspaces/"$name"
  findmnt --mountpoint /srv/agent-workspaces/"$name"
  df -h /srv/agent-workspaces/"$name"
done
```

Pull the exact digest-pinned images listed in `config/sandboxes.yaml` (the runtime uses `--pull=never` and `--network=none`):

```bash
cat config/sandboxes.yaml
podman images --digests
podman pull '<registry/image@sha256:...>'
```

## 5. SearXNG for ResearchAgent (Optional for Pure Dev)

Run SearXNG in a separate rootless Podman container as `jb`, outside the agent project, bound to `127.0.0.1:8888` only. Do **not** mount project directories or expose this port via LAN or Cloudflare Tunnel:

```bash
mkdir -p "$HOME/.config/agent-searxng"
chmod 700 "$HOME/.config/agent-searxng"
if [ ! -e "$HOME/.config/agent-searxng/settings.yml" ]; then
  (umask 077
  secret=$(python -c 'import secrets; print(secrets.token_hex(32))')
  cat > "$HOME/.config/agent-searxng/settings.yml" <<YAML
use_default_settings: true
server:
  secret_key: "$secret"
  limiter: false
  image_proxy: false
search:
  formats:
    - html
    - json
YAML
  )
fi
podman pull docker.io/searxng/searxng:latest
image=$(podman image inspect --format '{{index .RepoDigests 0}}' docker.io/searxng/searxng:latest)
podman run -d --name agent-searxng --pull=never \
  -p 127.0.0.1:8888:8080 \
  --memory=1g --cpus=2 --pids-limit=256 \
  --security-opt=no-new-privileges \
  -v "$HOME/.config/agent-searxng:/etc/searxng:rw" \
  "$image"
```

Verify JSON search:

```bash
curl --get 'http://127.0.0.1:8888/search' \
  --data-urlencode 'q=Rust ownership' --data 'format=json' | python -m json.tool
```

Manage the container with `podman start agent-searxng`, `podman stop agent-searxng`, and `podman logs --tail 80 agent-searxng`.

## 6. Isolated PDF Parser Image (`Containerfile.pdf`)

`ResearchAgent` extracts PDF text inside a dedicated offline, read-only Podman container containing Poppler (`pdftotext`) — separate from the Python/Rust sandboxes and SearXNG:

```bash
podman build -t localhost/agent-pdf:1 -f Containerfile.pdf .
podman image inspect --format '{{.Id}}' localhost/agent-pdf:1
```

Paste the printed `sha256:...` digest into `research.pdf_image` in `config/research.yaml`. Without `pdf_image`, PDF tools are not registered and HTML research continues to work normally.

Optional smoke test with a local PDF:

```bash
image=$(podman image inspect --format '{{.Id}}' localhost/agent-pdf:1)
podman run --rm -i --pull=never --network=none --userns=keep-id \
  --cap-drop=ALL --security-opt=no-new-privileges --read-only \
  --memory=512m --cpus=1 --pids-limit=64 --timeout 40 \
  --http-proxy=false --log-driver=none \
  "$image" -f 1 -l 1 -layout -enc UTF-8 - - < paper.pdf
```

## 7. Dedicated Workspaces for Planned Execution (Optional)

If you use `run_planned_supervisor.py`, provision two additional empty mounted ext4 filesystems (separate from the baseline `/srv/agent-workspaces/rust` and `/srv/agent-workspaces/testing` mounts) so planned runs cannot see baseline crates:

```bash
df -h /srv/agent-images
sudo bash setup_planned_workspaces.sh jb
```

This creates and mounts `/srv/agent-workspaces/planned-rust` (4 GiB) and `/srv/agent-workspaces/planned-testing` (8 GiB) without overwriting existing images or mountpoints. Reattach the same images after a host reboot before continuing a planned run.
