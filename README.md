# Agent Framework

Lokales, modular aufgebautes Multi-Agenten-Framework für autonome Softwareentwicklung, unabhängige Qualitätssicherung und quellenbasierte Recherche mit einem selbst gehosteten LLM. Die Agenten teilen sich einen Qwen-Server; ihre Rollen, Werkzeuge, Budgets und Kontexte sind getrennt.

> Stand: 14. Dezember 2026. Dokumentiert den bisherigen Framework-Stand einschließlich des optionalen Research-Document-Updates. Diese README basiert auf den bisherigen Update-Archiven und der getesteten Installation, nicht auf einem vollständigen Checkout des aktuellen Git-Repositories. Die tatsächlich vorhandenen Konfigurationsdateien und `--help`-Ausgaben sind maßgeblich. Platzhalter für Modellpfade und Sandbox-Images müssen lokal ergänzt werden.

## Inhalt

- [Architektur](#architektur)
- [Installation](#installation)
- [Konfiguration](#konfiguration)
- [Entwicklungsaufträge](#entwicklungsaufträge)
- [Checkpoints und Git](#checkpoints-und-git)
- [ResearchAgent](#researchagent)
- [Metriken](#metriken)
- [Tests und Fehlerbehebung](#tests-und-fehlerbehebung)
- [Sicherheit und Grenzen](#sicherheit-und-grenzen)

## Architektur

```mermaid
flowchart TD
  U[User / CLI] --> S[Supervisor]
  U --> R[ResearchAgent]
  S --> D[DeveloperAgent]
  S --> G[TestGenerator]
  S --> T[TestingAgent]
  S --> F[TestRepairAgent]
  D --> W[Development workspace]
  G --> V[Independent review workspace]
  T --> V
  F --> V
  D --> B[QwenBackend]
  G --> B
  T --> B
  F --> B
  R --> B
  B --> L[LoopDetector / GenerationRecovery]
  L --> Q[llama-server / Qwen]
  R --> X[SearXNG / controlled HTTPS reader]
  R --> P[ResearchReport JSON]
  S --> C[CheckpointManager / GitManager / RunLogger]
```

| Komponente | Aufgabe |
|---|---|
| QwenBackend | OpenAI-kompatible Modellanfragen, Streaming, Tool Calls, Usage und Timings |
| ToolAgent | Generierungs- und Werkzeugschleife mit Iterations- und Tokenbudgets |
| DeveloperAgent | Implementierung und Reparatur von Code |
| TestGenerator | Unabhängige Tests anhängen, bestehende Tests erhalten |
| TestingAgent | Tests ausführen, Befunde kategorisieren, strukturierte TestReports |
| TestRepairAgent | Verifizierte Defekte unabhängiger Tests korrigieren |
| Supervisor | Deterministische Orchestrierung, Review, Reparatur, Abbruch/Resume |
| WorkspaceManager | Getrennte Entwicklungs- und Review-Snapshots |
| GitManager | Lokale Code-Versionierung, Diff und manuelles bzw. optional automatisches Rollback |
| CheckpointManager | Persistenter Laufzustand und exklusive Supervisor-Sitzung |
| RunLogger | Strukturierte Laufereignisse und aggregierte Metriken |
| LoopDetector | Exakte Wiederholungen im gestreamten Thinking erkennen |
| GenerationRecovery | Begrenzter Neuversuch mit angepasstem Sampling |
| ResearchAgent | Eigenständige Web- und Paper-Recherche mit Quellen-IDs |

Aktuell werden Entwicklungs- und Rechercheaufträge getrennt gestartet. Eine automatische Rechercheanfrage aus dem DeveloperAgent, PDF-Analyse, persistentes Wissen und parallele Agenten sind noch nicht integriert.

### Projektstruktur (relevante Teile)

```text
agent-framework/
├── agents/                 # Rollen und Agentenschleife
├── backends/               # Qwen, LoopDetector
├── config/                 # backends.yaml, agents.yaml, sandboxes.yaml, research.yaml
├── orchestration/          # Supervisor, Snapshots, Checkpoints, Git
├── sandboxes/              # Rootless Podman, Python und Rust
├── tools/                  # Validierte Werkzeuge und Registry
├── reports/                # TestReport, ResearchReport
├── observability/          # Events, Metriken und Instrumentierung
├── research/               # Suchprovider und Webseitenleser
├── tests/
├── tasks/                  # Multiline-Aufträge
├── runs/                   # Laufzustände und Metriken (lokal)
├── versions/               # Lokale Git-Historien der Agentenprojekte
├── research_results/       # Optionaler Speicherort für Rechercheberichte
├── run_supervisor.py
├── run_git_checkpoint.py
└── run_research.py
```

## Installation

### 1. Voraussetzungen

Referenzsystem: Arch Linux, Framework Desktop mit AMD Radeon 8060S und 128 GB RAM, llama.cpp mit Vulkan, Qwen-GGUF, rootless Podman. Python 3.14 wurde in der bestehenden Installation verwendet. Andere Systeme sind möglich, aber nicht vollständig getestet; der Git-Restore verwendet Linux-spezifische Funktionen.

Auf Arch als Administrator (nicht als Agentenbenutzer):

```bash
sudo pacman -Syu --needed git python python-pip podman curl unzip cmake ninja gcc vulkan-headers vulkan-radeon vulkan-tools
```

Für rootless Podman muss der normale Benutzer über passende Subuid/Subgid-Zuordnungen und funktionierende User-Namespaces verfügen. Bei Bedarf durch den Administrator einrichten; dem Agentenbenutzer keinen pauschalen sudo-Zugriff geben.

Als normaler Benutzer (Referenz: `jb`):

```bash
podman info
mkdir -p ~/projects
cd ~/projects
git clone git@github.com:JonasTheRipper/agent-framework.git
cd agent-framework
python -m venv .venv
source .venv/bin/activate
python -m pip install pyyaml jsonschema pytest
```

SSH-Zugriff zum Repository muss bereits eingerichtet sein. Falls das Repository ein gepflegtes `requirements.txt` enthält, bevorzugt dieses installieren (`python -m pip install -r requirements.txt`). Kein erneutes `git init` in einem vorhandenen Checkout.

Die Updates wurden bisher als ZIP-Dateien verteilt. Bei einer Neuinstallation sollte der aktuelle vollständige Repository-Stand alle Updates bereits enthalten. Einzelne ZIPs sind **keine vollständige Installation**. Vor dem Überschreiben vorhandener Dateien Änderungen sichern und Diff prüfen. Installationsskripte für Observability/Loop-Metriken nur ausführen, wenn die Instrumentierung noch nicht installiert ist:

```bash
python enable_observability.py --check
python enable_observability.py
python enable_loop_metrics.py --check
python enable_loop_metrics.py
```

### 2. Lokales Modell starten

Falls llama.cpp noch nicht installiert ist, kann der Administrator es mit Vulkan-Unterstützung aus dem offiziellen Quellrepository bauen. Einen getesteten Commit auschecken und dokumentieren; aktuelle Build-Optionen mit der jeweiligen Projektversion prüfen.

```bash
git clone https://github.com/ggml-org/llama.cpp.git
cd llama.cpp
cmake -S . -B build -G Ninja -DGGML_VULKAN=ON -DCMAKE_BUILD_TYPE=Release
cmake --build build -j 4
build/bin/llama-server --help
```

GGUF-Modell separat aus einer vertrauenswürdigen Quelle beziehen, Modellpfad und Quantisierung dokumentieren. Referenz: Qwen4-35B-A3B-Q8_0. Beispiel für einen manuellen Start mit dem vorhandenen Modell:

```bash
build/bin/llama-server \
  -m /PFAD/ZUM/model.gguf \
  --alias qwen --host 127.0.0.1 --port 8080 \
  -ngl 99 -c 131072
```

Kontextgröße und GPU-Offload sind hardwareabhängig; die Referenzkonfiguration setzt ausreichend verfügbaren GPU-Speicher voraus. Kein zweiter manueller Start, wenn bereits `qwen.service` auf Port 8080 läuft.

```bash
systemctl status qwen.service
curl -fsS http://127.0.0.1:8080/health
curl -fsS http://127.0.0.1:8080/v1/models | python -m json.tool
```

Für dauerhaften Betrieb empfiehlt sich ein vom Administrator eingerichteter systemd-Dienst unter einem separaten, unprivilegierten Servicebenutzer. Modellverzeichnis nur lesbar für den Dienst, lokaler Bind, kein öffentliches Modell-API. Service-Konfiguration ist installationsabhängig; mit `systemctl cat qwen.service` prüfen. Reasoning-Budget nur über die von der installierten llama.cpp-Version tatsächlich unterstützten Optionen setzen.

### 3. Arbeitsbereiche und Sandbox-Images

Entwicklungs- und Testarbeitsbereiche müssen getrennte, tatsächlich gemountete Dateisysteme sein, nicht nur unterschiedliche Verzeichnisse. In der Referenzinstallation sind dies `/srv/agent-workspaces/python`, `/srv/agent-workspaces/rust` und `/srv/agent-workspaces/testing` (separate ext4-Loop-Dateisysteme mit begrenzter Kapazität). Der Administrator richtet sie einmalig ein und vergibt Schreibrechte nur an den Agentenbenutzer. Keine vorhandenen Datenträger formatieren oder Mountpoints blind ersetzen.

Beispiel für einen neuen, leeren Workspace; **nur als Administrator**, nur wenn Datei und Ziel nicht bereits existieren. Entsprechend für Rust (10G), Testing (10G) und Python (2G) wiederholen. Die Mounts müssen nach einem Neustart durch den Administrator wiederhergestellt werden, z. B. via `/etc/fstab` mit `loop,nodev,nosuid`.

```bash
# Beispiel: rust (neue Installation)
sudo mkdir -p /srv/agent-workspaces /srv/agent-images
sudo mkdir -p /srv/agent-workspaces/rust
# Nur wenn der folgende Test erfolgreich ist:
sudo test ! -e /srv/agent-images/rust.img && \
  sudo fallocate -l 10G /srv/agent-images/rust.img && \
  sudo mkfs.ext4 /srv/agent-images/rust.img && \
  sudo mount -o loop,nodev,nosuid /srv/agent-images/rust.img /srv/agent-workspaces/rust && \
  sudo chown jb:jb /srv/agent-workspaces/rust
```

Prüfen (als normaler Benutzer):

```bash
for name in python rust testing; do
  mountpoint /srv/agent-workspaces/"$name"
  findmnt --mountpoint /srv/agent-workspaces/"$name"
  df -h /srv/agent-workspaces/"$name"
done
```

Die Python- und Rust-Images müssen lokal vorhanden sein, die benötigte Runtime enthalten und auf einen Digest festgelegt werden. Die exakten Image-Referenzen der Referenzinstallation stehen in `config/sandboxes.yaml` (sie lagen für diese README nicht vollständig vor). Nutze diese Referenzen, statt beliebige neue Images einzusetzen:

```bash
cat config/sandboxes.yaml
podman images --digests
# Für ein fehlendes Image, Platzhalter durch die konfigurierte Referenz ersetzen:
podman pull '<registry/image@sha256:...>'
```

Die Laufzeit lädt keine Images automatisch nach (`--pull=never`), führt Code offline aus (`--network=none`) und setzt Ressourcenlimits. Rust benötigt für Cargo-Offline-Builds vorab verfügbare Abhängigkeiten; die bisherigen Rust-Beispiele verwenden nur die Standardbibliothek.

### 4. SearXNG für Recherche

Für reine Entwicklung optional. Der ResearchAgent benötigt zusätzlich den lokalen JSON-Suchdienst. Ausführen als normaler Benutzer in der aktivierten Python-Umgebung. Bestehende Konfiguration nicht überschreiben:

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
printf '%s\n' "$image"
```

Für reproduzierbare Installationen den ausgegebenen Digest aufbewahren. Nur wenn noch kein Container dieses Namens existiert:

```bash
podman run -d --name agent-searxng --pull=never \
  -p 127.0.0.1:8888:8080 \
  --memory=1g --cpus=2 --pids-limit=256 \
  --security-opt=no-new-privileges \
  -v "$HOME/.config/agent-searxng:/etc/searxng:rw" \
  "$image"
```

Der Container muss die gemountete Konfiguration lesen können. Falls Berechtigungsprobleme auftreten, Container-UID und rootless UID-Mapping prüfen; nicht pauschal das Verzeichnis öffentlich beschreibbar machen. Keine Agentenprojekte, Zugangsdaten oder privaten Dateien in diesen Container mounten.

```bash
curl --get 'http://127.0.0.1:8888/search' \
  --data-urlencode 'q=Rust ownership' --data 'format=json' | python -m json.tool
podman logs --tail 80 agent-searxng
# Bestehenden gestoppten Container wieder starten:
podman start agent-searxng
# Bei Bedarf stoppen:
podman stop agent-searxng
```

JSON muss aktiviert sein. Der Suchdienst ist ausschließlich lokal erreichbar; insbesondere keinen Cloudflare-Tunnel für den Suchdienst anlegen. Externe Suchmaschinen erhalten die Suchanfragen. Sie können Anfragen begrenzen oder blockieren.

## Konfiguration

### `config/backends.yaml`

Beispiel entsprechend dem bisherigen Qwen-Backend (Sampling ist experimentell, keine optimale allgemeingültige Einstellung):

```yaml
backends:
  qwen:
    base_url: http://127.0.0.1:8080/v1
    model: qwen
    temperature: 0.6
    max_tokens: 8192
    timeout: 600
    stream: true
    show_reasoning: true
    repeat_penalty: 1.05
    repeat_last_n: 1024
    dry_multiplier: 0.8
    dry_base: 1.75
    dry_allowed_length: 4
    dry_penalty_last_n: 2048
    max_generation_retries: 1
```

`max_tokens` begrenzt eine einzelne Modellantwort. Die Agentenbudgets begrenzen kumulative Nutzung. `show_reasoning` steuert nur die Anzeige, nicht das Thinking. Loop-Recovery ist im bisherigen QwenBackend nur für Streaming integriert; sie erkennt exakte Wiederholungen im Reasoning, keine beliebigen semantischen Schleifen. Ein Retry ist keine garantierte erfolgreiche Reparatur.

### `config/agents.yaml`

Die Einträge `agents.rust_developer` und `agents.rust_testing` steuern Systemprompt, `max_iterations`, `max_tool_calls`, `max_total_tokens`, `max_completion_tokens`, `require_approval`. Die bisherige Rust-Konfiguration verwendet beispielsweise 30 Iterationen, 60 Tool Calls, 300.000 kumulative und 25.000 Completion-Tokens. Diese Werte sind konfigurierbar; die komplette eigene Prompt-Konfiguration erhalten. Der Supervisor erzeugt zusätzliche rollenspezifische Prompts für Review, Testgenerierung und Testreparatur.

### `config/sandboxes.yaml`

Die Einträge `sandboxes.python`, `sandboxes.rust` und `sandboxes.rust_testing` benötigen die zur jeweiligen Sandbox-Klasse passenden Parameter. Die Supervisor-CLI übernimmt die beiden Rust-Workspace-Pfade und setzt sie auch für ihre Dateisystemwerkzeuge ein. Die Testing-Konfiguration muss auf einen separaten Mount zeigen. Keine sensitiven Pfade in den Agentencontainer mounten. Die bestehenden Image-Digests und Limits beibehalten.

### `config/research.yaml`

```yaml
research:
  search_port: 8888
  search_timeout: 20
  max_results: 6
  max_searches: 8
  max_fetches: 8
  page_timeout: 15
  max_page_chars: 12000
  max_document_reads: 24  # optional, erst mit Research-Document-Update
```

Dieser Ausschnitt ersetzt nicht die vollständige Datei: `allowed_hosts` (exakte Hostnamen) und `agent` mit Budgets/Systemprompt müssen erhalten bleiben. `max_page_chars` ist das Limit für den initialen Textauszug, nicht das Netzwerk-Byte-Limit. `max_document_reads` ist ein separates Budget für lokale Abschnittsabrufe; weiterhin gilt das allgemeine Agenten-Tool-Limit (bisher 24).

## Entwicklungsaufträge

Alle Befehle aus dem Projektroot in aktivierter `.venv` starten. Ein laufender Supervisor hält einen exklusiven Checkpoint-Lock. Keine manuellen Veränderungen am aktiven Projekt während eines Laufs.

```bash
python run_supervisor.py --help
python run_git_checkpoint.py --help
python run_research.py --help
```

### Neues Feature oder neues Rust-Projekt

```bash
mkdir -p tasks
cat > tasks/queue.txt <<'TASK'
Extend the generic_stack crate with a generic FIFO queue using two stacks.
Implement new, enqueue, dequeue, peek, len and is_empty.
Support non-Clone and non-Copy values. Preserve existing APIs and tests.
Use only the Rust standard library. Document public methods.
Add focused tests and avoid unrelated changes.
TASK

python -u run_supervisor.py \
  --project generic_stack --mode development \
  --max-repairs 3 --min-tests 37 \
  --task-file tasks/queue.txt
```

Im Development-Modus: initiale Implementierung → unabhängige Testgenerierung → Review → gegebenenfalls Reparatur und erneuter Review. Ohne vorhandenen erfolgreichen Review kann ein neues Projekt ohne Seed beginnen. Bei einem bestehenden Projekt ohne erfassten erfolgreichen Checkpoint einen bekannten unabhängigen Review-Seed explizit angeben, um bestehende externe Tests nicht zu verlieren. Die Mindestanzahl an Tests projektspezifisch festlegen; reine Anzahl ist kein Qualitätsnachweis.

### Bestehendes Projekt überprüfen und reparieren

```bash
printf '%s\n' 'Review the current implementation and repair verified defects. Preserve APIs and independent tests.' > tasks/maintenance.txt
python -u run_supervisor.py \
  --project generic_stack --mode maintenance \
  --max-repairs 2 --min-tests 37 --task-file tasks/maintenance.txt
```

Maintenance ist der Standardmodus. Der letzte erfolgreiche Review-Seed wird automatisch gesucht. Wenn keiner vorhanden ist, muss ein vorhandener Snapshot aus dem Testing-Workspace mit `--previous-review SNAPSHOT_NAME` übergeben werden. Ohne `--task-file` liest die CLI eine einzelne Eingabezeile. Multiline-Aufträge immer per Datei übergeben.

### Supervisor-Optionen

| Option | Bedeutung |
|---|---|
| `--project NAME` | Projektverzeichnis im Rust-Workspace (für neue Läufe erforderlich) |
| `--mode development` | Neue Features entwickeln und unabhängige Tests ergänzen |
| `--mode maintenance` | Bestehende Implementierung prüfen/reparieren, Standard |
| `--task-file PATH` | UTF-8-Textdatei für mehrzeilige Aufträge |
| `--previous-review NAME` | Expliziter unabhängiger Review-Seed aus Testing-Workspace |
| `--max-repairs N` | Reparaturgrenze, standardmäßig 2 |
| `--min-tests N` | Mindestens erwartete bestandene Tests, standardmäßig 1 |
| `--runs-dir PATH` | Checkpoint-Verzeichnis, standardmäßig `runs` |
| `--versions-dir PATH` | Git-Verzeichnis, für neue Läufe standardmäßig `versions` |
| `--auto-rollback` | Optionales konservatives Rollback bei vergleichbarer Verschlechterung; standardmäßig aus |
| `--resume RUN_ID` | Unterbrochenen Lauf mit gespeicherten Einstellungen fortsetzen |

`--auto-rollback` ersetzt keine inhaltliche Prüfung. Es setzt nicht pauschal jede schlechte Änderung zurück, insbesondere nicht zwingend die initiale Feature-Implementierung. Die gespeicherten Snapshots und Git-Events prüfen. Die Supervisor-Rückgabe ist 0 bei `passed`, sonst 1; KeyboardInterrupt kann 130 ergeben. Auch ein `needs_review`-Lauf kann teilweise erfolgreiche Änderungen enthalten.

## Checkpoints und Git

```bash
python - <<'PY'
import json
from pathlib import Path
for p in sorted(Path('runs').glob('*/checkpoint.json')):
    s = json.loads(p.read_text())
    print(p.parent.name, s.get('phase'), s.get('status'))
PY
```

Einen pausierten Lauf fortsetzen:

```bash
python -u run_supervisor.py --resume RUN_ID
# Bei einem eigenen Run-Verzeichnis:
python -u run_supervisor.py --runs-dir my_runs --resume RUN_ID
```

Keine ursprünglichen Projekt-, Mode-, Task- oder Budgetargumente gleichzeitig mit `--resume` angeben. Resume stellt den Workflowzustand wieder her, nicht den exakten Modellkontext. Eine unterbrochene Phase kann erneut begonnen werden. Teilweise veränderte Entwicklerdateien können erhalten bleiben; nicht freigegebene Testkandidaten werden nicht als erfolgreicher Seed übernommen.

### Versionsverwaltung des erzeugten Codes

Die folgenden Befehle betreffen die Projekt-Historie unter `versions`, nicht die Git-Historie des Framework-Repositories. Alle Agenten für das betroffene Projekt vorher stoppen.

```bash
python run_git_checkpoint.py --project generic_stack save --message 'Known working state'
python run_git_checkpoint.py --project generic_stack log
python run_git_checkpoint.py --project generic_stack diff BEFORE_COMMIT AFTER_COMMIT
# Achtung: ersetzt das Arbeitsprojekt; Sicherungspfad wird ausgegeben.
python run_git_checkpoint.py --project generic_stack restore COMMIT --yes
```

`--versions-dir PATH` steht vor dem Unterbefehl. Manuelles Restore ist nur für die projektbezogene Historie gedacht; Snapshots und Runs werden nicht automatisch zurückgesetzt. Backups belegen Workspace-Speicher. Den Zustand nach einem Restore erneut testen.

## ResearchAgent

### Anfragen starten

```bash
python -u run_research.py --query 'Explain Rust ownership using official documentation.'
mkdir -p research_results
python -u run_research.py \
  --query 'Research action chunking in VLA models.' \
  --output research_results/action_chunking.json
```

`--output` erstellt eine neue Datei und überschreibt bestehende Reports absichtlich nicht. Elternverzeichnis vorher anlegen. Ohne Output wird der Bericht im Terminal ausgegeben. `--query` und `--task-file` schließen sich gegenseitig aus.

```bash
cat > tasks/action_chunking.txt <<'TASK'
Compare ACT, pi0 and real-time action chunking (RTC).
Prefer original papers. Cite exact identifiers and distinguish prediction
horizon, execution horizon and inference latency. Discuss limitations.
TASK
python -u run_research.py --task-file tasks/action_chunking.txt \
  --output research_results/action_chunking_comparison.json
python -m json.tool research_results/action_chunking_comparison.json
```

### Recherchewerkzeuge

Diese Werkzeuge ruft der Agent intern auf; es sind keine zusätzlichen Shell-Kommandos.

| Tool | Parameter | Aufgabe |
|---|---|---|
| `search_web` | `query` | Allgemeine Websuche |
| `search_papers` | `query` | SearXNG-Wissenschaftskategorie, abhängig von Suchdiensten |
| `search_documentation` | `query`, `ecosystem` | Rust, Python, ROS, PyTorch, Hugging Face |
| `fetch_webpage` | `source_id` | Allowlisted HTTPS-Quelle abrufen, gekürzte Vorschau |
| `search_in_page`* | `source_id`, `query`, optional `context_chars` | Literale Textsuche im gecachten Dokument, bis zu drei Treffer |
| `read_page_section`* | `source_id`, `start`, optional `length` | Abschnitt ab Zeichenoffset, maximal 6.000 Zeichen |
| `submit_research_report` | `summary`, `findings`, `limitations` | Abschließenden strukturierten Bericht abgeben |

\* Nach Installation des Research-Document-Updates verfügbar. Der Cache ist pro Recherchelauf im RAM; er wird zwischen Läufen verworfen. Ein Seitenabruf muss erfolgreich sein, bevor innerhalb der Seite gesucht werden kann. Die Dokumente bleiben durch das bestehende Netzwerk-Byte-Limit begrenzt. Gefundene Abschnitte werden mit Zeichenoffsets im Bericht gespeichert. Es gibt keine PDF-Auswertung und keinen persistenten Dokumentencache.

### Report verstehen

- `question`, `summary`: Auftrag und Synthese.
- `findings`: Behauptungen, zugeordnete Quellen-IDs und Modell-Konfidenz.
- `sources`: tatsächlich registrierte URLs, Titel, Zugriff (`snippet`/`page`), Zeitstempel, Vorschau, Kürzungsflag, optional gelesene `sections`.
- `limitations`: vom Modell angegebene Grenzen.

Quellen-IDs sind lokal zum einzelnen Recherchelauf. `access: page` bedeutet nicht, dass die gesamte Quelle im Modellkontext gelesen wurde. `truncated: true` betrifft den initialen Auszug. Hohe Konfidenz verlangt mindestens eine abgerufene Seite, beweist aber keine sachliche Richtigkeit. Quellen und Zahlen vor wissenschaftlicher Verwendung nachprüfen. ResearchReports noch nicht automatisiert an Entwickleragenten weiterreichen.

## Metriken

Bei instrumentierten Supervisor-Läufen:

```text
runs/<RUN_ID>/checkpoint.json
runs/<RUN_ID>/events.jsonl
runs/<RUN_ID>/metrics.json
```

```bash
# RUN_ID durch einen tatsächlichen Lauf ersetzen:
python -m json.tool runs/RUN_ID/metrics.json
tail -f runs/RUN_ID/events.jsonl
```

Erfasst werden unter anderem Modellanfragen, Prompt-/Completion-Tokens, gecachte Tokens, Generierungsgeschwindigkeit, Laufzeiten, Werkzeugfehler, Reparaturen, Reviews, Rollbacks sowie (nach Loop-Metrik-Update) erkannte Schleifen, Retries und Recovery-Ergebnisse. `by_phase` trennt Agentenphasen, nicht zwingend einzelne Agenteninstanzen. Fehlende Tokenangaben sind `null`; insbesondere Reasoning-Tokens und Tokens verworfener Streams können fehlen. Kumulative Prompt-Tokens zählen wiederholt übergebenen Kontext mehrfach. Resume-Sitzungen werden aggregiert. Standalone-Recherche besitzt bisher keine vollständige RunLogger-Integration.

## Tests und Fehlerbehebung

```bash
source .venv/bin/activate
python -m pytest -v tests/
python -m pytest -v tests/test_loop_detector.py
python -m pytest -v tests/test_research.py
# Mit Research-Document-Update:
python -m pytest -v tests/test_document_research.py
python -m py_compile run_supervisor.py run_research.py backends/qwen_backend.py
```

Die Anzahl der Tests hängt vom installierten Stand ab. Erfolgreiche Unit-Tests ersetzen keinen Live-Test mit Qwen, Podman und SearXNG.

| Symptom | Prüfung / Vorgehen |
|---|---|
| Modell nicht erreichbar | `curl http://127.0.0.1:8080/health`, `systemctl status qwen.service`, Service-Logs als berechtigter Nutzer |
| Antwort abgeschnitten | `max_tokens`, Agentenbudgets und `finish_reason` prüfen; pausierten Lauf nach Behebung fortsetzen |
| Thinking-Schleifen | Streaming aktiv? LoopDetector im Reasoning-Pfad? Recovery-Metriken und Sampling prüfen |
| Workspace-Fehler | `mountpoint`, `findmnt`, `df -h` und Eigentümer prüfen |
| Cargo offline schlägt fehl | Image und vorinstallierte Abhängigkeiten prüfen; nicht unkontrolliert Netzwerk aktivieren |
| SearXNG liefert 403 / leere Ergebnisse | JSON-Format, Container-Logs und upstream Rate-Limits prüfen |
| Fetch fehlgeschlagen | HTTPS, exakter erlaubter Host, DNS, HTTP-Status, Content-Type und Antwortlimits prüfen; Redirects/PDF sind noch nicht unterstützt |
| Kein Report | Modell-/Toolbudgets, finale Berichtsabgabe und Fehlermeldungen prüfen |
| Kein metrics.json | Observability-Installation und konkretes Run-Verzeichnis prüfen; Standalone-Research ist noch nicht instrumentiert |

## Sicherheit und Grenzen

- Unprivilegierter Benutzer, rootless Podman, Offline-Code-Sandboxes, Ressourcenlimits und getrennte Workspaces sind Schutzschichten, keine formale Sicherheitsgarantie.
- Container können im bisherigen Layout auf weitere Dateien innerhalb desselben gemounteten Workspace zugreifen. Projektbezogene Isolation und ein stärker isolierter Netzwerk-Worker sind noch offen.
- ResearchAgent besitzt keine Ausführungs- oder Projektdatei-Werkzeuge. Sein HTTP-Leser läuft bisher trotzdem auf dem Host unter dem normalen Benutzer. SearXNG erhält Internetzugriff. Keine Zugangsdaten, privaten Projektinhalte oder Secrets in Suchanfragen geben.
- Der öffentliche Webseitenabruf prüft genaue erlaubte Hostnamen, DNS-Adressen und TLS, pinnt die geprüfte öffentliche IPv4-Adresse, blockiert Redirects und nutzt Größen-/Zeitlimits. DNS- und Header-Auflösung haben nicht zwingend ein hartes Gesamtzeitlimit.
- Externe Inhalte können Prompt-Injection enthalten. Sie sind Belege, keine Anweisungen. Eine gültige Quellen-ID beweist weder Wahrheit noch Relevanz der Aussage.
- Code, Tests, Berichte und Rollbacks benötigen bei kritischen Änderungen menschliche Kontrolle. Kein unbeschränkter Shell-, Netzwerk- oder sudo-Zugriff für die Agenten.
- `runs/` enthält auch Aufgaben und Checkpointdaten; `research_results/` enthält gelesene Quellenauszüge. Vor Git-Commits auf vertrauliche Daten prüfen. Lokale Workspaces, Modellgewichte, Secrets, `.venv`, Laufdaten und Projekt-Git-Historien nicht versehentlich veröffentlichen.

## Roadmap

1. Gezielte Dokumentensuche und Abschnittsabruf (Research-Document-Update).
2. PDF-Unterstützung in isoliertem, ressourcenbegrenztem Parser; genaue Seitenreferenzen.
3. ResearchAgent-Observability und persistente, quellenbasierte Wissensablage.
4. Supervisor-Integration und kontrolliertes `request_research` mit Budgets und klarer Datenfreigabe.
5. Projektbezogene Sandbox-Isolation, bessere Evaluationsmetriken, Planung und Parallelisierung.

Eine Lizenz wird hier nicht erfunden: maßgeblich ist die im Repository vorhandene LICENSE-Datei, sofern vorhanden.
