# Supervisor Budgets & Budget Awareness

Voraussetzungen: development_update, observability_update und research_integration_update sind installiert. Das Line-Editing-Update ist unabhängig und kann installiert bleiben. Stoppe vor der Installation alle Supervisor-Prozesse.

## Installation

Im vorhandenen Projektverzeichnis und mit aktivierter venv:

```bash
unzip -o supervisor_budgets_update.zip -d .
python enable_supervisor_budgets.py --check
python enable_supervisor_budgets.py
git diff -- run_supervisor.py orchestration/supervisor.py
python -m py_compile run_supervisor.py orchestration/supervisor.py orchestration/supervisor_budget.py
python -m pytest -v tests/test_supervisor_budgets.py
python -m pytest -v tests/
```

Falls `config/supervisor.yaml` schon selbst angelegt wurde, vorher sichern bzw. beim Entpacken nicht überschreiben. Das ZIP enthält keine vollständigen Ersatzdateien für den Launcher oder Supervisor. Der Installer prüft bekannte Quellcode-Anker, validiert beide Python-Dateien syntaktisch und sichert beide Originale als `*.py.pre_supervisor_budgets`, bevor er sie verändert. Vorhandene Anpassungen an anderen Stellen (einschließlich Agentenprompts, Research-Integration, Observability und Filesystem-Tools) bleiben erhalten. Bei inkompatiblem Quellcode bricht `--check` ohne Änderungen ab. Nicht mit alten Installer-Versionen über die gepatchten Dateien installieren.

## Neue Runs

`config/supervisor.yaml` enthält:

```yaml
supervisor:
    max_implementation_repairs: 3
    max_test_repairs: 2
    max_review_rounds: 6
```

Die getrennten Reparaturbudgets werden nicht untereinander übertragen. Initiale Implementierung und initiale Testgenerierung zählen nicht als Reparaturen oder Reviews. Ein gestarteter Review zählt vor der Agentenausführung; ein unterbrochener Review verbraucht also ebenfalls einen Versuch. Eine Reparatur beginnt nur, wenn noch ein anschließender Review möglich ist. Die bisherige Fehlerklassifikation, Routing-Logik, Git- und Regression/Rollback-Logik bleibt unverändert. Ein erschöpftes relevantes Reparaturbudget beendet den Run mit `repair_limit`; ein erschöpftes Review-Budget mit `review_limit`. Die Budgets gelten pro Supervisor-Run, nicht pro Projekt.

Beispiel für einen neuen Entwicklungsrun:

```bash
python -u run_supervisor.py --project NEW_PROJECT --mode development \
    --min-tests 8 --task-file tasks/YOUR_TASK.txt --enable-research
```

CLI-Overrides für neue Runs:

```bash
--max-implementation-repairs 3 --max-test-repairs 2 --max-review-rounds 6
```

Reparaturbudgets erlauben 0; das Review-Limit muss mindestens 1 sein. `--max-repairs N` bleibt als Legacy-Modus verfügbar: gemeinsames Budget, kein zusätzliches Review-Limit, YAML ignoriert. Nicht mit den neuen drei Optionen kombinieren; den alten Flag bei neuen Runs entfernen, wenn die YAML-Werte gelten sollen.

## Resume und Checkpoints

Neue Runs speichern die drei Limits in `checkpoint.json` unter `settings`. Der bisherige Schlüssel `max_repairs` enthält dabei die Summe beider Teilbudgets zur Kompatibilität, `repairs` zählt weiterhin die Summe der Versuche; `test_repairs` ist separat, Implementierungsversuche = `repairs - test_repairs`. Zusätzlich werden `review_attempts` und `budget_status` gespeichert; im Ergebnis-JSON stehen `implementation_repairs`, `review_attempts` und `budget_status`.

Alte Checkpoints behalten die originalen gemeinsamen Limits. Die Version der Checkpoint-Datei bleibt 1; bereits gespeicherte Zähler bleiben erhalten. Bei alten Checkpoints ohne Review-Zähler sind frühere unterbrochene Reviews nicht rekonstruierbar, daher beginnt der Zähler dort mit der Zahl abgeschlossener Reviews. Bei Split-Runs werden unterbrochene Versuche persistent gezählt. `--resume` verwendet die gespeicherten Werte, nicht die aktuelle supervisor.yaml; Overrides sind nicht erlaubt. Abgeschlossene Runs (`phase=finished`, auch `repair_limit`) werden durch Resume nicht wieder geöffnet. Für eine neue Wartungsrunde kann explizit ein existierender Review-Snapshot als `--previous-review` angegeben werden; dabei entsteht ein neuer Run mit neuen Budgets. Keine bestehenden Checkpoints manuell ändern.

## Budget Awareness

Der Supervisor übergibt den Phasenstatus an einen gemeinsamen, sequenziellen BudgetContext. Für jeden Agentenaufruf werden die lokalen Zähler neu initialisiert. DeveloperAgent, TestingAgent, TestRepairAgent und unabhängiger Testgenerator erhalten vor jedem Modellaufruf einen kompakten Hoststatus in der letzten User-/Tool-Nachricht. Die gespeicherten Nachrichten werden nicht verändert. Keine zusätzliche Modellanfrage, kein neues Tool, keine zusätzlichen Schreibrechte. ResearchAgent behält seine vorhandene eigene Budget Awareness (separate Research-Runs und Limits).

Beispiel:

```json
{
  "phase": "implementation_repair",
  "urgency": "high",
  "pressure": 0.8,
  "repair_budget_mode": "split",
  "implementation_repairs_used": 2,
  "test_repairs_used": 0,
  "implementation_repairs_remaining": 1,
  "test_repairs_remaining": 2,
  "shared_repairs_remaining": null,
  "review_attempts_used": 3,
  "completed_reviews": 3,
  "review_rounds_remaining": 3,
  "remaining": {"iterations": 9, "tool_calls": 18, "total_tokens": 120000, "completion_tokens": 5000}
}
```

Aktuell laufende Reparatur-/Review-Versuche sind bereits abgezogen. Urgency aus dem höchsten lokalen Auslastungsanteil: low <50%, normal ab 50%, high ab 75%, critical ab 90%. Tokenwerte stammen aus der vom Backend gemeldeten Usage; fehlende Werte werden als null dargestellt. Iterationen entsprechen beobachteten Backend-Aufrufen, nicht internen Retry-Versuchen; Tool-Aufrufe werden am Registry-Adapter gezählt. Bei einem neuen Agentenaufruf bzw. Resume beginnt dessen lokales Budget wie bisher neu. Die bestehende harte Agenten-Budgetprüfung bleibt unverändert. Tokenverbrauch ist erst nach der Modellantwort bekannt, deshalb kein strikt globales Tokenlimit und kein garantierter Schutz vor Überschreitung mit der nächsten Anfrage. Kein ContextManager und keine zusätzlichen Recovery-Mechanismen. Die Supervisor-Budgets dagegen werden vor dem Start der betreffenden Phase geprüft und persistiert.

Die Budgetwerte werden als `agent_budget_status` Events (ohne Prompts oder Toolinhalte) im vorhandenen `events.jsonl` protokolliert. Beispiel:

```bash
latest=$(ls -1t runs | head -n 1)
grep 'agent_budget_status' "runs/$latest/events.jsonl" | tail -n 5
python -m json.tool "runs/$latest/checkpoint.json" | head -n 80
```

## Teststand

22 neue Tests und 50 bestehende Supervisor-/Development-/Checkpoint-/Git-Tests (72 insgesamt) bestanden lokal mit rekonstruiertem Checkout aus den früheren Archiven. Die Agenten sind simuliert, die Dateisystem-, Git- und Checkpoint-Operationen echt. Das Report-Datenmodell war im verfügbaren Archiv nicht als Implementierung enthalten; für diesen lokalen Testlauf wurde dessen aus den vorherigen Tests bekannter Vertrag minimal nachgebildet. Dieses Test-Double wird nicht mitgeliefert. Die Installation wurde gegen den archivierten Launcher mit Observability- und Research-Integration geprüft. Kein Live-Test mit deiner Qwen-/Podman-Installation oder der vollständigen aktuellen Testsuite auf dem Framework; deshalb bitte dort `pytest` ausführen. Die neuen Tests verwenden dein originales Report-Datenmodell.

## Rückgängig machen

Nur bei gestoppten Agenten und vor neuen Split-Runs, wenn du den alten Launcher wiederherstellen möchtest:

```bash
cp run_supervisor.py.pre_supervisor_budgets run_supervisor.py
cp orchestration/supervisor.py.pre_supervisor_budgets orchestration/supervisor.py
```

Neue Split-Checkpoints können vom alten Supervisor nicht sinnvoll fortgesetzt werden. Bewahre die Update-Dateien und Backups auf, solange solche Runs existieren. Nicht nachträglich die Budget-Schlüssel aus den Checkpoints löschen.
