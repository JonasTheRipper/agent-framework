#!/usr/bin/env python3
"""Read-only export of supervisor runs for offline evaluation (schema v1)."""
import argparse
from collections import Counter, defaultdict
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import sys

VERSION = 1
ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,95}\Z")
TOKEN_KEYS = ("prompt_tokens", "completion_tokens", "total_tokens", "reasoning_tokens", "cached_prompt_tokens", "llama_cache_n")
STATE_KEYS = ("version", "run_id", "created_at", "updated_at", "settings", "task", "phase", "status", "reason", "development_started", "development_done", "generation_done", "repairs", "test_repairs", "review_attempts", "budget_status", "review_seed", "test_candidate", "active_snapshot", "pending_git", "git_events", "rounds")
CONFIG_FIELDS = {
    "backends": ("model", "temperature", "max_tokens", "timeout", "stream", "show_reasoning", "repeat_penalty", "repeat_last_n", "dry_multiplier", "dry_base", "dry_allowed_length", "dry_penalty_last_n", "max_generation_retries", "top_p", "top_k", "min_p", "seed", "reasoning_budget"),
    "agents": ("max_iterations", "max_tool_calls", "max_total_tokens", "max_completion_tokens", "require_approval"),
    "sandboxes": ("memory", "cpus", "pids_limit", "timeout", "max_output_bytes", "image"),
}


def mapping(value):
    return value if isinstance(value, dict) else {}


def select(data, keys):
    return {k: data[k] for k in keys if k in data}


def number(x):
    return type(x) in (int, float) and x >= 0


def sum_known(values):
    vals = [v for v in values if number(v)]
    return sum(vals) if vals else None


def ratio(a, b):
    return round(100 * a / b, 3) if number(a) and number(b) and b > 0 else None


def safe_id(value):
    return isinstance(value, str) and bool(ID.fullmatch(value))


def read_bytes(path, limit):
    if path.is_symlink() or not path.is_file():
        raise OSError("missing, non-regular or symlinked file")
    with path.open("rb") as f:
        data = f.read(limit + 1)
    if len(data) > limit:
        raise ValueError(f"file exceeds {limit} bytes")
    return data


def read_json(path, warnings, label, optional=False, limit=64*1024*1024):
    if optional and not path.exists() and not path.is_symlink():
        return None
    try:
        result = json.loads(read_bytes(path, limit))
        if not isinstance(result, dict):
            raise ValueError("expected JSON object")
        return result
    except (OSError, ValueError, UnicodeError) as e:
        warnings.append(f"{label}: {type(e).__name__}: {e}")
        return None


def events_from(path, warnings, label):
    try:
        raw = read_bytes(path, 64*1024*1024)
    except (OSError, ValueError) as e:
        warnings.append(f"{label}: {e}")
        return None
    events = []
    for i, line in enumerate(raw.splitlines(), 1):
        if not line.strip():
            continue
        try:
            event = json.loads(line)
            if not isinstance(event, dict) or not isinstance(event.get("type"), str) or not isinstance(event.get("data"), dict):
                raise ValueError("invalid event shape")
            events.append(event)
        except (ValueError, UnicodeError):
            warnings.append(f"{label}: unreadable event at line {i}; skipped")
    return events


def measured(events):
    responses = [e["data"] for e in events if e["type"] == "model_response"]
    counts = Counter(e["type"] for e in events)
    tokens = {k: sum_known(mapping(r.get("tokens")).get(k) for r in responses) for k in TOKEN_KEYS}
    paired = [mapping(r.get("tokens")) for r in responses if number(mapping(r.get("tokens")).get("prompt_tokens")) and number(mapping(r.get("tokens")).get("cached_prompt_tokens"))]
    timed = [r for r in responses if number(r.get("predicted_n")) and number(r.get("predicted_ms")) and r["predicted_ms"] > 0]
    return {
        "event_counts": dict(counts), "tokens": tokens,
        "token_reporting_responses": {k: sum(number(mapping(r.get("tokens")).get(k)) for r in responses) for k in TOKEN_KEYS},
        "cache_hit_percent_paired": ratio(sum(r["cached_prompt_tokens"] for r in paired), sum(r["prompt_tokens"] for r in paired)),
        "generation_tokens_per_second": round(1000*sum(r["predicted_n"] for r in timed)/sum(r["predicted_ms"] for r in timed), 3) if timed else None,
        "completed_session_wall_seconds": sum_known(e["data"].get("seconds") for e in events if e["type"] == "session_end"),
        "model_wall_seconds": sum_known(e["data"].get("seconds") for e in events if e["type"] in ("model_response", "model_exception")),
        "tool_wall_seconds": sum_known(e["data"].get("seconds") for e in events if e["type"] in ("tool_result", "tool_exception")),
        "tool_outcomes_by_name": {name: dict(Counter(e["data"].get("outcome", "exception") for e in events if e["type"] in ("tool_result", "tool_exception") and e["data"].get("name") == name)) for name in sorted({str(e["data"].get("name")) for e in events if e["type"] in ("tool_result", "tool_exception")})},
        "finish_reasons": dict(Counter(str(r.get("finish_reason", "unknown")) for r in responses)),
    }


def event_summary(events):
    if events is None:
        return None
    sessions = defaultdict(list)
    phases = defaultdict(list)
    context = []
    budgets = []
    interventions = []
    timeline = []
    for e in events:
        session, phase = str(e.get("session", "unknown")), str(e.get("phase", "unknown"))
        sessions[session].append(e)
        phases[phase].append(e)
        kind, data = e["type"], e["data"]
        item = {**select(e, ("timestamp", "session", "phase", "type")), "data": data}
        if kind == "agent_context_status":
            context.append(item)
        elif kind == "agent_budget_status" or kind.startswith("research_budget"):
            budgets.append(item)
        elif kind.startswith(("agent_progress_", "generation_recovery", "agent_loop_", "cross_response_", "loop_", "research_request_")):
            interventions.append(item)
        elif kind in ("model_response", "model_exception", "tool_result", "tool_exception", "checkpoint", "session_start", "session_end"):
            timeline.append(item)
    rows = [e["data"] for e in context]
    before = sum_known(r.get("input_chars_before") for r in rows)
    removed = sum_known(r.get("removed_chars") for r in rows)
    return {
        "event_count": len(events), "first_timestamp": events[0].get("timestamp") if events else None,
        "last_timestamp": events[-1].get("timestamp") if events else None,
        "measured": measured(events), "by_session": {k: measured(v) for k,v in sessions.items()},
        "by_phase": {k: measured(v) for k,v in phases.items()},
        "by_session_and_phase": {sid: {phase: measured([e for e in items if str(e.get("phase", "unknown")) == phase]) for phase in sorted({str(e.get("phase", "unknown")) for e in items})} for sid,items in sessions.items()},
        "context_summary": {"observations": len(rows), "sum_input_chars_before": before,
            "sum_removed_chars_across_requests": removed, "removed_percent": ratio(removed, before),
            "max_input_chars_before": max((r["input_chars_before"] for r in rows if number(r.get("input_chars_before"))), default=None),
            "soft_limit_exceeded_count": sum(r.get("soft_limit_exceeded") is True for r in rows),
            "compaction_requests": sum(number(r.get("removed_chars")) and r["removed_chars"] > 0 for r in rows)},
        "context_events": context, "budget_events": budgets, "interventions": interventions, "timeline": timeline,
    }


def load_run(directory, warnings, label, research=False):
    if directory.is_symlink() or not directory.is_dir():
        warnings.append(f"{label}: run directory missing or symlinked")
        return {}
    cp = read_json(directory / "checkpoint.json", warnings, label+" checkpoint")
    metrics = read_json(directory / "metrics.json", warnings, label+" metrics")
    events = events_from(directory / "events.jsonl", warnings, label+" events")
    if cp and cp.get("run_id") != directory.name:
        warnings.append(f"{label}: checkpoint run ID mismatch")
    if cp and cp.get("version") != 1:
        warnings.append(f"{label}: unknown checkpoint schema")
    stats = event_summary(events)
    if metrics and stats and metrics.get("model_responses") != stats["measured"]["event_counts"].get("model_response",0):
        warnings.append(f"{label}: metrics and events have different response counts (active or incomplete export)")
    if research:
        keys = ("version", "run_id", "task", "status", "counts", "report", "reason")
        cp_summary = select(cp or {}, keys)
        session = mapping(mapping(cp).get("session"))
        cp_summary["session_counts"] = session.get("counts")
        cp_summary["stored_sources"] = len(mapping(session.get("sources"))) if session else None
    else:
        cp_summary = select(cp or {}, STATE_KEYS)
    return {"checkpoint": cp_summary, "metrics": metrics, "events": stats}


def current_config(root, warnings):
    out = {}
    workspaces = {}
    try:
        import yaml
    except ImportError:
        warnings.append("PyYAML unavailable: current configuration omitted; use the framework venv")
        return out, workspaces
    for name in ("backends", "agents", "sandboxes", "supervisor", "progress", "context", "research", "loop_detector"):
        path = root / "config" / (name+".yaml")
        if not path.exists():
            continue
        try:
            raw = read_bytes(path, 1024*1024)
            data = mapping(mapping(yaml.safe_load(raw)).get(name))
            if name in CONFIG_FIELDS:
                config = {k: select(v, CONFIG_FIELDS[name]) for k,v in data.items() if isinstance(v, dict)}
                if name == "sandboxes":
                    workspaces = {k:v.get("workspace") for k,v in data.items() if isinstance(v,dict) and isinstance(v.get("workspace"),str)}
            elif name == "research":
                config = {k:v for k,v in data.items() if k.startswith("max_") and type(v) in (int,float)}
                config["agent"] = select(mapping(data.get("agent")), CONFIG_FIELDS["agents"])
            else:
                # Only scalar settings, not prompts, secrets or arbitrary nested objects.
                config = {k:v for k,v in data.items() if type(v) in (int,float,bool) or v is None}
            out[name] = {"sha256": hashlib.sha256(raw).hexdigest(), "settings": config}
        except (OSError, ValueError, UnicodeError, yaml.YAMLError) as e:
            warnings.append(f"config/{name}.yaml: {type(e).__name__}")
    return out, workspaces


def source_tree(workspace, name, warnings, limit, content):
    if not safe_id(name):
        warnings.append("Invalid project/snapshot name; source skipped")
        return None
    directory = workspace / name
    if directory.is_symlink() or not directory.is_dir():
        warnings.append(f"Source {name}: unavailable or symlinked")
        return None
    candidates = []
    for file in ("Cargo.toml", "Cargo.lock", "README.md", "build.rs"):
        p = directory / file
        if p.exists() or p.is_symlink():
            candidates.append(p)
    for folder in ("src", "tests", "examples", "benches"):
        path = directory / folder
        if path.is_symlink():
            warnings.append(f"Source {name}/{folder}: symlink skipped")
            continue
        if path.is_dir():
            import os
            for base, dirs, files in os.walk(path, followlinks=False):
                dirs[:] = sorted(d for d in dirs if not d.startswith(".") and not (Path(base)/d).is_symlink())
                candidates.extend(Path(base)/f for f in sorted(files) if f.endswith(".rs") and not f.startswith("."))
                if len(candidates) >= 500:
                    break
    result, included, skipped = [], 0, 0
    for p in candidates[:500]:
        rel = p.relative_to(directory).as_posix()
        try:
            if any(parent.is_symlink() for parent in p.parents if parent != directory and directory in parent.parents):
                raise OSError("symlinked parent")
            raw = read_bytes(p, 256*1024)
            record = {"path": rel, "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
            if content and included + len(raw) <= limit:
                record["content"] = raw.decode("utf-8")
                included += len(raw)
            elif content:
                record["content_omitted"] = "total byte limit"
                skipped += 1
            result.append(record)
        except (OSError, ValueError, UnicodeError) as e:
            skipped += 1
            result.append({"path": rel, "error": str(e)})
    skipped += max(0,len(candidates)-500)
    return {"project":name, "files":result, "included_content_bytes":included, "omitted_or_unreadable_files":skipped,
            "note":"Current filesystem snapshot, not historical proof of the reviewed commit."}


def latest_run(root, project=None):
    choices=[]
    for directory in root.iterdir():
        if directory.is_symlink() or not directory.is_dir() or not safe_id(directory.name):
            continue
        path = directory/"checkpoint.json"
        if path.is_symlink() or not path.is_file():
            continue
        if project:
            cp = read_json(path, [], "selection")
            if mapping(mapping(cp).get("settings")).get("project") != project:
                continue
        choices.append((path.stat().st_mtime_ns, directory.name))
    if not choices:
        raise ValueError("No matching supervisor checkpoint found")
    return max(choices)[1]


def collect(args):
    root = args.root.resolve()
    run_root = (args.runs_dir or root/"runs").resolve()
    run_id = args.run_id or latest_run(run_root, args.project)
    if not safe_id(run_id):
        raise ValueError("Invalid run ID")
    warnings=[]
    directory = run_root/run_id
    parent = load_run(directory, warnings, "supervisor")
    if not parent or not parent["checkpoint"]:
        raise ValueError("Supervisor checkpoint unavailable: " + "; ".join(warnings))
    cp = parent["checkpoint"]
    project = mapping(cp.get("settings")).get("project")
    config, workspaces = current_config(root, warnings)
    ledger = read_json(directory/"research_requests.json", warnings, "research ledger", optional=True)
    children = {}
    research_root = (args.research_runs_dir or root/"research_runs").resolve()
    linked = {r.get("run_id") for r in (ledger or {}).get("requests",[]) if isinstance(r,dict) and safe_id(r.get("run_id"))}
    for e in mapping(parent.get("events")).get("interventions",[]):
        rid = mapping(e.get("data")).get("research_run_id")
        if safe_id(rid): linked.add(rid)
    for rid in sorted(linked):
        children[rid] = load_run(research_root/rid, warnings, "research "+rid, research=True)
    sources={}
    if not args.no_source:
        dev = Path(args.rust_workspace or mapping(cp.get("settings")).get("developer_workspace") or workspaces.get("rust", "/srv/agent-workspaces/rust"))
        test = Path(args.testing_workspace or mapping(cp.get("settings")).get("testing_workspace") or workspaces.get("rust_testing", "/srv/agent-workspaces/testing"))
        sources["developer"] = source_tree(dev, project, warnings, args.source_bytes, not args.manifest_only)
        rounds=cp.get("rounds",[])
        # Never guess an unrelated review by mtime. Prefer last completed review;
        # additionally preserve active/seed/candidate when distinct and present.
        last = rounds[-1].get("snapshot") if rounds and isinstance(rounds[-1],dict) else None
        seen=set()
        for role, name in (("last_completed_review", last), ("active_snapshot", cp.get("active_snapshot")), ("review_seed", cp.get("review_seed")), ("test_candidate", cp.get("test_candidate"))):
            if safe_id(name):
                if name in seen:
                    sources[role] = {"same_snapshot":name}
                else:
                    sources[role] = source_tree(test,name,warnings,args.source_bytes,not args.manifest_only)
                    seen.add(name)
    # Only add independent child token usage, not wall time (synchronous tool).
    runs = [parent,*children.values()]
    total={}
    for k in TOKEN_KEYS:
        vals=[]
        for r in runs:
            vals.append(mapping(mapping(mapping(r.get("metrics")).get("tokens")).get(k)).get("sum"))
        total[k]={"known_sum":sum_known(vals),"runs_reporting":sum(number(v) for v in vals),"runs_expected":len(runs)}
    return {"benchmark_schema_version":VERSION,"exported_at":datetime.now(timezone.utc).isoformat(),"run_id":run_id,"project":project,
            "notes":["Read-only export; no cargo, git or LLM execution.","Config is current at export, not necessarily the config used by every session.","Parent tool time includes synchronous research; do not add child wall time to it.","Cumulative prompt tokens include cached/repeated tokens; not context-window occupancy.","Event logs do not contain raw tool arguments, reasoning or developer cargo output. Review checkpoint reports supply available test evidence. Absence of a detection event is not proof of no loop.","Files may change during a live export. Prefer an ended session. Review all task/source/report text before sharing."],
            "supervisor":parent,"research_ledger":ledger,"research_runs":children,"parent_plus_linked_research_tokens":total,
            "current_config":config,"source_snapshots":sources,"warnings":warnings}


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root",type=Path,default=Path(__file__).resolve().parent)
    parser.add_argument("--run-id", "--run",dest="run_id",help="Explicit supervisor run ID; default latest updated checkpoint")
    parser.add_argument("--project",help="Filter latest checkpoint selection by project")
    parser.add_argument("--runs-dir",type=Path)
    parser.add_argument("--research-runs-dir",type=Path)
    parser.add_argument("--rust-workspace",type=Path)
    parser.add_argument("--testing-workspace",type=Path)
    parser.add_argument("--no-source",action="store_true",help="Omit source manifests and contents")
    parser.add_argument("--manifest-only",action="store_true",help="Include file names/hashes, not source contents")
    parser.add_argument("--source-bytes",type=int,default=512*1024,help="Max included source bytes per snapshot")
    parser.add_argument("--output","-o",type=Path,help="New output file (default stdout); refuses overwrite")
    args=parser.parse_args(argv)
    if args.source_bytes < 0: parser.error("--source-bytes must be nonnegative")
    try:
        report=collect(args)
        text=json.dumps(report,ensure_ascii=False,indent=2,allow_nan=False)+"\n"
        if args.output:
            with args.output.open("x",encoding="utf-8") as f: f.write(text)
            print(f"Benchmark exported: {args.output} ({len(text.encode('utf-8')):,} bytes)",file=sys.stderr)
        else: sys.stdout.write(text)
    except (OSError,ValueError,TypeError) as e:
        parser.exit(2,f"benchmark: {e}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
