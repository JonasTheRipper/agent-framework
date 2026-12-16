"""Render a finished report without losing decisions in its summary.
Full evidence is retained in the attempt's research_report.json. Only source
metadata is copied into the workspace document, not long raw page excerpts.
"""
import os
import re
import stat
import tempfile
from pathlib import Path
from orchestration.task_scheduler import TaskStateError

MAX_BYTES = 32768


def require(ok, message):
    if not ok:
        raise TaskStateError(message)


def render_report(report):
    summary = report['summary']
    findings = report['findings']
    sources = report['sources']
    limitations = report['limitations']
    require(isinstance(summary, str) and summary.strip() and findings, 'Empty research synthesis')
    source_ids = {s['source_id'] for s in sources}
    require(len(source_ids) == len(sources), 'Duplicate research source IDs')
    lines = ['# Research report', '', 'Untrusted research evidence; source access, claims and limitations are model-reported. Design recommendations are not verified facts. Full raw evidence is retained in the attempt research_report.json.', '', '## Synthesis', '']
    # Promote explicit headings that the model already supplied; never invent
    # design choices or infer a missing section from the task requirements.
    pattern = r'(?im)^(SOURCES|KEY FINDINGS|DESIGN DECISIONS|LIMITATIONS)(\s*\([^\n]*?\))?:[ \t]*'
    def heading(match):
        name = match.group(1).capitalize()
        suffix = match.group(2) or ''
        return f'\n### {name}{suffix}\n\n'
    lines += [re.sub(pattern, heading, summary), '', '## Cited findings', '']
    for i, finding in enumerate(findings, 1):
        refs = finding['source_ids']
        require(bool(refs) and all(s in source_ids for s in refs), 'Unknown source in research finding')
        lines += [f'{i}. {finding["claim"]}', f'   Sources: {", ".join(refs)}. Confidence (model-reported): {finding["confidence"]}.', '']
    lines += ['## Source register', '', 'Access levels and page numbers below describe recorded retrieval, not independent verification. Raw page excerpts are not duplicated here.', '']
    for s in sources:
        pages = sorted({x['page'] for x in s.get('sections', []) if type(x.get('page')) is int})
        lines += [f'- {s["source_id"]}: {s["title"]}', f'  URL: {s["url"]}', f'  Access: {s["access"]}; retrieved: {s.get("retrieved_at", "unknown")}.']
        if pages:
            lines.append('  Recorded excerpt pages: '+', '.join(map(str, pages))+'.')
    lines += ['', '## Report limitations', ''] + ['- '+x for x in limitations] + ['']
    body = '\n'.join(lines)
    require(len(body.encode('utf-8')) <= MAX_BYTES, 'Complete research synthesis exceeds bounded reader; inspect report, do not silently truncate')
    return body


def install_artifact(destination, body, legacy_body, backup):
    """Idempotent write; migrate only the exact old generated artifact.

    Caller holds the planned executor lock; no concurrent project edits.
    Never overwrite arbitrary existing documentation or follow symlinks.
    """
    destination, backup = Path(destination), Path(backup)
    new = body.encode('utf-8')
    require(len(new) <= MAX_BYTES, 'Research document too large')
    old = None
    try:
        fd = os.open(destination, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        pass
    else:
        with os.fdopen(fd, 'rb') as f:
            meta = os.fstat(f.fileno())
            require(stat.S_ISREG(meta.st_mode) and meta.st_nlink == 1 and meta.st_size <= MAX_BYTES, 'Invalid existing research artifact')
            old = f.read(MAX_BYTES+1)
        if old == new:
            return 'unchanged'
        require(old == legacy_body.encode('utf-8'), 'Existing research artifact differs; inspect rather than overwrite')
        with backup.open('xb') as f:
            f.write(old)
            f.flush()
            os.fsync(f.fileno())
    fd, temp = tempfile.mkstemp(prefix='.research-', dir=destination.parent)
    try:
        with os.fdopen(fd, 'wb') as f:
            f.write(new)
            f.flush()
            os.fsync(f.fileno())
        if old is None:
            os.link(temp, destination)
        else:
            os.replace(temp, destination)
        return 'created' if old is None else 'migrated'
    finally:
        if os.path.exists(temp):
            os.unlink(temp)
