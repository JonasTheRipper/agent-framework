"""Add opt-in research delegation without replacing the supervisor launcher."""
import argparse
import ast
import os
import tempfile
from pathlib import Path

MARKER = '# research-integration:v1'
IMPORT = 'from orchestration.research_coordinator import with_research_tool, research_developer_config'


def instrument(source):
    tree = ast.parse(source)
    if MARKER in source:
        if IMPORT not in source or 'with_research_tool(' not in source or 'research_developer_config(' not in source:
            raise ValueError('Incomplete existing integration')
        return source
    if IMPORT in source or 'with_research_tool(' in source:
        raise ValueError('Custom integration detected')
    if 'ObservedCheckpointManager' not in source or 'ObservedToolRegistry' not in source:
        raise ValueError('Enable existing Observability update first')
    funcs = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}
    main = funcs['main']; run = funcs['run']
    assignments = [n for n in ast.walk(run) if isinstance(n, ast.Assign)
        and any(isinstance(t, ast.Name) and t.id == 'developer' for t in n.targets)
        and isinstance(n.value, ast.Call) and isinstance(n.value.func, ast.Name) and n.value.func.id == 'DeveloperAgent']
    if len(assignments) != 1: raise ValueError('Expected exactly one DeveloperAgent construction')
    kw = {k.arg:k.value for k in assignments[0].value.keywords}
    if not {'config','tool_registry'} <= kw.keys(): raise ValueError('Unknown DeveloperAgent signature')
    parse = [n for n in main.body if isinstance(n, ast.Assign) and isinstance(n.value, ast.Call)
        and isinstance(n.value.func, ast.Attribute) and n.value.func.attr == 'parse_args'
        and isinstance(n.value.func.value, ast.Name) and n.value.func.value.id == 'parser']
    if len(parse) != 1: raise ValueError('Expected parser.parse_args() in main')
    if '--enable-research' in source or '--research-max-requests' in source:
        raise ValueError('CLI flag collision')
    # AST offsets are UTF-8 byte offsets, including non-ASCII source text.
    raw = source.encode('utf-8'); lines = raw.splitlines(keepends=True)
    offsets = [0]
    for line in lines: offsets.append(offsets[-1] + len(line))
    edits = []
    def wrap(node, prefix, suffix):
        start = offsets[node.lineno-1]+node.col_offset; end = offsets[node.end_lineno-1]+node.end_col_offset
        edits.append((start,end,prefix.encode()+raw[start:end]+suffix.encode()))
    wrap(kw['tool_registry'], 'with_research_tool(', ', checkpoints, Path(__file__).resolve().parent, args.enable_research, args.research_max_requests)')
    wrap(kw['config'], 'research_developer_config(', ', args.enable_research)')
    pos = offsets[parse[0].lineno-1]
    indent = ' '*parse[0].col_offset
    flags = (indent+'parser.add_argument("--enable-research", action="store_true", help="Allow the developer to delegate public Internet research")\n'
             +indent+'parser.add_argument("--research-max-requests", type=int, choices=range(1, 6), help="Research requests per run (default 2)")\n')
    edits.append((pos,pos,flags.encode()))
    # Insert import before main function, after existing imports (preserve future imports).
    pos = offsets[main.lineno-1]
    edits.append((pos,pos,(MARKER+'\n'+IMPORT+'\n\n').encode()))
    for start,end,value in sorted(edits,reverse=True): raw=raw[:start]+value+raw[end:]
    updated=raw.decode('utf-8'); ast.parse(updated)
    return updated


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true')
    args=parser.parse_args(); path=Path('run_supervisor.py')
    try:
        source=path.read_text(encoding='utf-8'); updated=instrument(source)
        if source==updated: print('Research integration already enabled.'); return 0
        if args.check: print('Launcher compatible. No files changed.'); return 0
        backup=path.with_suffix('.py.pre_research_integration')
        with backup.open('x',encoding='utf-8') as f: f.write(source)
        fd,tmp=tempfile.mkstemp(prefix='.research-integration-',dir=path.parent)
        try:
            with os.fdopen(fd,'w',encoding='utf-8') as f:
                f.write(updated); f.flush(); os.fsync(f.fileno())
            os.chmod(tmp,path.stat().st_mode & 0o777); os.replace(tmp,path)
        finally:
            if os.path.exists(tmp): os.unlink(tmp)
        print(f'Research integration installed; backup: {backup}'); return 0
    except (OSError, ValueError, SyntaxError, KeyError) as error: parser.error(str(error))

if __name__=='__main__': raise SystemExit(main())
