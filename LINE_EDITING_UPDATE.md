# Line Editing Update

Ergänzt `read_lines`, `replace_lines` und `insert_lines` zur vorhandenen
`create_filesystem_tools(sandbox)`-Factory. Alte Tools bleiben unverändert.
Kein Update von YAML, Agenten, Supervisor, Research, Checkpoints oder Backend.

## Installation

Laufende Agenten zuerst mit Ctrl+C beenden und bisherigen Git-Stand sichern.
Aus dem Framework-Hauptverzeichnis:

```bash
unzip -o line_editing_update.zip -d .
python enable_line_editing.py --check
python enable_line_editing.py
python -m py_compile tools/filesystem_tools.py tools/line_editing.py
python -m pytest -v tests/test_line_editing.py
python -m pytest -v tests/
```

Das Installationsskript prüft die bekannte Factory-Struktur, legt eine exklusive
Sicherung `tools/filesystem_tools.py.pre_line_editing` an und ergänzt nur den
Factory-Return. Bei inkompatiblen Änderungen bricht es ab. Es ist idempotent.
Die neuen Tools erhalten automatisch alle Agenten, die die Factory ungefiltert
verwenden (insbesondere Rust-Developer). Die bestehenden Allowlisten für
TestingAgent, TestGenerator und TestRepairAgent bleiben unverändert. Dort
werden die drei neuen Tools nicht registriert. Vor dem Installieren bei eigenen
Registrierungsänderungen bitte die vorhandenen Allowlisten kontrollieren.

## Tool-Verwendung

`read_lines(path, start_line=1, end_line=None)` liest 1-basiert, inklusiv;
Standard 60 Zeilen, höchstens 100 und 6000 Bytes Quelltext. Ein über EOF
hinausgehendes Ende wird gekürzt; der Start muss existieren (leere Datei: 1).
`next_start_line` verweist auf den nächsten Bereich. Zeilennummern sind
reine Anzeige. Eine ganze Datei muss nicht an Qwen geschickt werden.

Beispiel (Revisionsnummer ist nur beispielhaft):

```json
{"path":"action_chunk_buffer/src/lib.rs","start_line":218,"end_line":225}
```

```json
{"path":"action_chunk_buffer/src/lib.rs","start_line":222,"end_line":222,"new_content":"        self.current_step = self.current_step.saturating_add(n);","revision":1}
```

`replace_lines` ersetzt inklusive Grenzen, leeres `new_content` löscht den
Bereich. `insert_lines(path, before_line, new_content, revision)` fügt vor einer
Zeile ein; `total_lines+1` hängt an, auch bei leerer Datei. Neue Dateien wie
bisher mit `write_file` erstellen. Einrückung explizit mitgeben; keine
Zeilennummern in `new_content`. LF als Eingabe, CRLF-Zeilenenden werden beim
Bearbeiten berücksichtigt. Eine abschließende LF dient als Terminator, nicht
als zusätzliche leere Zeile. `\n` als Inhalt erzeugt eine leere Zeile.
Maximal 100 alte/neue Zeilen und 8000 neue Zeichen pro Änderung; Datei max.
32768 Bytes. Bei außergewöhnlich langen Zeilen bleibt `read_file` verfügbar.

## Revision und Sicherheit

Revisionen sind kurze, pro Editor-Instanz gespeicherte numerische Handles,
gebunden an den exakten Pfad und SHA-256 der gesamten Datei. Qwen muss keinen
langen Hash kopieren. Der Hash wird im Sandbox-Prozess gegen die aktuelle
Datei geprüft. Nach jedem Edit-Versuch wird die Revision verworfen; erneut
lesen, bevor weiter editiert wird. Nach Resume muss erneut gelesen werden.
Die Revision garantiert nicht, dass die gewählte Zeilennummer oder der neue
Code semantisch richtig sind. Die alten Tools sind weiterhin nutzbar; eine
zwischenzeitliche Änderung durch sie wird bei abweichendem Hash erkannt.

Die Operationen laufen im bestehenden PythonSandbox-Container, unter
`/workspace`. Absolute Pfade, `..`, Symlinks, Hardlinks und Spezialdateien
werden abgelehnt. Neue Inhalte werden als Daten übergeben, nicht als Shellcode.
UTF-8 ohne NUL und LF/CRLF werden unterstützt. Geänderte Dateien werden über
eine temporäre Datei im selben Verzeichnis atomar ersetzt, mit normalen
Dateimodus-Bits. ACLs, xattrs und besondere Modusbits werden nicht erhalten.
Die erneute Prüfung unmittelbar vor dem Rename ist kein atomarer Compare-and-
Swap gegenüber gleichzeitig schreibenden Prozessen. Wie bisher einen
Workspace nicht parallel bearbeiten. Bei Timeout oder fehlgeschlagener
Rückmeldung kann eine Änderung bereits erfolgt sein; erneut lesen.
Es ist keine zusätzliche Projektisolierung und kein Syntaxprüfer.

## Optionale Prompt-Anweisung

Innerhalb des bestehenden eingerückten `system_prompt: |` ergänzen:

```text
For existing code, prefer read_lines and replace_lines using compiler line
numbers. Use insert_lines for additions. Do not copy entire files just to fix
one line. After editing, run the relevant compiler or test. If a revision is
stale or an edit fails, read the specific range again before retrying.
```

Die Tool-Beschreibungen enthalten bereits diese Hinweise; kein YAML-Edit nötig.

## Lokale Tests und Grenzen

16 Tests in getrennten Durchläufen bestanden. Die eigentliche Sandbox-Skript-
Logik läuft in echten Python-Subprozessen mit einem temporären Workspace;
Tool-Dataclass aus der rekonstruierten Schnittstelle. Der Installer wurde
zusätzlich gegen die frühere Originaldatei `filesystem_tools.py` geprüft.
Kein vollständiger Checkout, kein Live-Qwen/Podman-Test und keine Behauptung,
dass die gesamte Framework-Testsuite lokal ausgeführt wurde.
Zeilen-Editing verkürzt Tool-Argumente, behebt aber keine fehlerhafte
Modellgenerierung, Streaming-Parser-Bugs oder semantische Reasoning-Loops.
