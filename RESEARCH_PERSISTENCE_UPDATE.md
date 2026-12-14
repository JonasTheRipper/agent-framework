# ResearchAgent – persistente Dokumente, Budget und Checkpoints

Voraussetzung: ResearchAgent mit PDF-Update. Dieses Update ersetzt ausschließlich
`agents/research_agent.py`, `tools/research_tools.py`, `research/pdf_reader.py` und
`run_research.py` und ergänzt drei Module und Tests. Keine YAML-Datei und kein
Supervisor/DeveloperAgent wird geändert. Vor dem Entpacken den Git-Stand sichern.

## Installation

```sh
unzip -o research_persistence_update.zip -d .
python -m py_compile run_research.py agents/research_agent.py
python -m pytest -v tests/test_research.py tests/test_document_research.py tests/test_pdf_research.py tests/test_research_persistence.py
python -m pytest -v tests/
```

SQLite inklusive FTS5 ist Voraussetzung (Python-Standardbibliothek, kein neues
Pip-Paket). Test:

```sh
python - <<'PY'
import sqlite3
with sqlite3.connect(':memory:') as db:
    db.execute('CREATE VIRTUAL TABLE test USING fts5(body)')
    print('FTS5 available')
PY
```

Optionale Ergänzungen unter `research:` in `config/research.yaml` (bestehende
Werte, insbesondere PDF-Image, Allowlist und Budgets, beibehalten):

```yaml
  knowledge_max_mib: 128
  knowledge_ttl_days: 30
  knowledge_max_entries: 256
```

Optionale Ergänzungen im bereits vorhandenen `research.agent:`:

```yaml
    report_reserved_tokens: 4096
    report_reserved_total_tokens: 24000
```

Die Defaults gelten auch ohne diese Ergänzungen.

## CLI

```sh
python -u run_research.py --query 'Research action chunking in VLA models.' --output research_results/action_chunking_v4.json
python -u run_research.py --task-file tasks/research.txt --output research_results/report.json
python -u run_research.py --query 'Research Rust iterators' --no-knowledge
python run_research.py --knowledge stats
python run_research.py --knowledge prune
python run_research.py --knowledge clear --yes
python run_research.py --list-runs
python run_research.py --show-run RUN_ID
python -u run_research.py --resume RUN_ID --output research_results/resumed.json
python run_research.py --delete-run RUN_ID --yes
python run_research.py --prune-runs --yes
```

`--knowledge clear --yes` löscht nur den dauerhaften Dokumentencache, danach
VACUUM. `--knowledge prune` entfernt abgelaufene/überzählige Einträge und
kompaktiert die Datei. `--no-knowledge` deaktiviert persistenten Cache für neue
Abrufe im betreffenden Lauf; bei Resume vorhandene Checkpoint-Dokumente bleiben
verfügbar. `--prune-runs` löscht nur vollständig abgeschlossene Checkpoints;
angehaltene und partielle bleiben bestehen. Vor dem Löschen bei Bedarf Bericht
exportieren. Externe JSON-Reports werden nicht gelöscht. CLI-Ausgabepfade werden
niemals überschrieben; Elternverzeichnisse werden bei Bedarf angelegt.

## Persistenz

`research_knowledge/knowledge.sqlite3`: Volltextindex über extrahierte HTML- und
PDF-Texte mit SQLite FTS5/BM25; PDF-Seiten bleiben einzeln erhalten. Keine rohen
PDF-Dateien, kein Modellgedächtnis. Neue Tool-Funktion `search_knowledge` liefert
relevante Dokumente mit frischen lauflokalen Quellen-IDs. Abrufe nutzen passende
Cache-Einträge unter aktueller Domain-Allowlist; sie behalten den ursprünglichen
Abrufzeitstempel. Ein Cache-Treffer allein ist keine neue Quellenverifikation.
Cache-TTL bezieht sich auf den ursprünglichen Abruf, nicht die letzte Nutzung.

Standard: 128 MiB SQLite-Hauptdatei (max_page_count), 256 Einträge, 30 Tage TTL,
LRU-Verdrängung, konservatives Payload-Limit von einem Drittel für den Index.
Einträge können deshalb früher als bei 128 MiB verworfen werden. Transaktions-
und VACUUM-Dateien benötigen zeitweise zusätzlichen Speicherplatz. Bei einem
bereits größeren DB-File nach Herabsetzen des Limits ggf. prune/clear ausführen.
Wenn SQLite beim Schreiben voll ist, wird der neue Cache-Eintrag ausgelassen.
Die bestehende RAM-Recherche bleibt erhalten. Der Cache ist keine vollständige
Wissensdatenbank mit semantischer Suche und enthält keine alten Reports.

`research_runs/<RUN_ID>/checkpoint.json`: Aufgabe, Quellen, gelesene Abschnitte,
extrahierte Dokumente, Zähler und ggf. finaler/partieller Report. Atomare
Ersetzung mit fsync. Kein vollständiger Modell-Chat und kein KV-Cache werden
persistiert. Resume erstellt einen frischen Modellkontext aus den vorhandenen
Quellen (bevorzugt gelesene Abschnitte, begrenzte Kontextgröße), erhält IDs und
Zähler und nutzt die aktuelle YAML. Unterbrochene Netzwerkoperationen können
wiederholt werden; vor Tool-/Modellaufrufen wird der Aufrufzähler gespeichert,
Tokenverbrauch eines abrupt unterbrochenen Requests ist nicht messbar.

Die Wissensdatenbank und Checkpoints sind absichtlich unabhängig: Das Leeren
des Caches entfernt keine Kopien in Checkpoints oder exportierten Reports.
Checkpoints zählen nicht zum DB-Limit. Ihre Größe hängt von den Abrufbudgets
und Zahl der Läufe ab. Bereinigung per --prune-runs bzw. --delete-run. Alle
CLI-Aktionen teilen eine exklusive Dateisperre, keine parallelen Rechercheläufe
über diesen Launcher. Der Cache kann durch lokale Benutzer mit Dateizugriff
verändert werden; er ist keine Vertrauensgrenze gegen einen kompromittierten Host.

Empfohlene .gitignore-Einträge:

```gitignore
research_knowledge/
research_runs/
research_results/
```

## Budget

Der ResearchAgent hat eine eigene Budget-Schleife; die gemeinsame ToolAgent-
Schleife für andere Agenten bleibt unverändert. Zwei Iterationen und zwei Tool-
Slots (soweit das Gesamtlimit das erlaubt) und ein konfigurierbarer Tokenpuffer
sind für die Berichtsabgabe reserviert. Wenn ein Batch die reservierten Slots
verletzen würde, wird er nicht ausgeführt. In der Abschlussphase erhält das
Modell ausschließlich das Report-Tool und kompakten Quellenkontext. Die
Anzahl der finalen Versuche ist begrenzt. Der Agent endet direkt nach erfolgreicher
Abgabe, ohne weitere Modellanfrage. Normaler Abschluss: `finished`, Exit 0.
Budgetbedingter Abschluss: `partial`, Exit 2; bei fehlender gültiger Synthese
wird eine ehrliche Fallback-Struktur mit den gesammelten Quellen ohne Findings
abgelegt. Fehler: `paused`, Exit 1 (bei abruptem Prozessabbruch ggf. `running`).

Kumulative Tokenbudgets sind keine serverseitigen harten Limits: Prompt-Usage
ist erst nach Modellantwort bekannt, abgebrochene Recovery-Versuche können
nicht vollständig gemessen werden. Das Qwen-Ausgabelimit wird pro Aufruf, wenn
verfügbar, auf den verbleibenden Completion-Spielraum begrenzt. Falls das
Gesamtlimit trotzdem überschritten wird, werden keine weiteren Tools ausgeführt.
Eine vollständige fachliche Synthese lässt sich nicht garantieren. Ein Resume
bei ausgeschöpften Budgets braucht erhöhte Werte in der YAML. Teilberichte
können nach Resume ergänzt werden; die alte Ausgabedatei bleibt unverändert.

## Testgrenzen

Lokal: 47 vorhandene Research-Tests und 10 neue Tests mit realem SQLite/FTS5,
Dateisystem-Checkpoints und simulierten Netzwerk-/Modellantworten bestanden.
Die Schnittstellen von ToolAgent, ToolRegistry und ModelResponse wurden für den
lokalen Harness minimal rekonstruiert, da der vollständige Checkout nicht vorlag.
Der echte llama.cpp-/SearXNG-/Podman-Lauf und die restliche Framework-Suite sind
auf dem Zielsystem zu prüfen. Keine Migration früherer Rechercheläufe: Vor dem
Update gestartete/abgebrochene Recherchen besitzen keine kompatiblen Checkpoints.
