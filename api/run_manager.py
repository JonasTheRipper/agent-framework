"""Background run lifecycle manager with SSE broadcasting, cancellation, and approvals."""
from __future__ import annotations

import json
import queue
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

import yaml

from agents.developer_agent import DeveloperAgent
from agents.research_agent import ResearchAgent
from agents.testing_agent import TestingAgent
from agents.tool_agent import ToolAgent
from backends.qwen_backend import QwenBackend
from observability.checkpoints import ObservedCheckpointManager
from observability.instrumentation import ObservedBackend, ObservedToolRegistry
from observability.run_logger import RunLogger
from orchestration.checkpoint_manager import CheckpointManager
from orchestration.git_manager import GitManager
from orchestration.review_seed import latest_review_seed
from orchestration.supervisor import Supervisor
from orchestration.test_generation import register_generation_tools
from orchestration.test_repair import register_repair_tools
from orchestration.workspace_manager import WorkspaceManager
from research.searxng_provider import SearXNGProvider
from research.webpage_reader import WebpageReader
from runtime.events import EventSink, RunCancelledError
from sandboxes.python_sandbox import PythonSandbox
from sandboxes.rust_sandbox import RustSandbox
from tools.filesystem_tools import create_filesystem_tools
from tools.research_tools import ResearchTools
from tools.rust_tools import create_rust_tools
from tools.tool_registry import ToolRegistry

PROJECT_ROOT = Path(__file__).resolve().parent.parent
RUN_ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,95}$")


class BroadcastEventSink(EventSink):
    """Thread-safe EventSink that buffers recent events and fans out to SSE subscribers."""

    def __init__(self, max_history: int = 2000):
        self._lock = threading.Lock()
        self._history: list[dict[str, Any]] = []
        self._max_history = max_history
        self._subscribers: list[queue.Queue[dict[str, Any] | None]] = []
        self._closed = False
        self._seq = 0

    def publish(self, event_type: str, data: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            self._seq += 1
            event = {
                "seq": self._seq,
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "type": event_type,
                "data": data,
            }
            self._history.append(event)
            if len(self._history) > self._max_history:
                self._history = self._history[-self._max_history:]
            for sub in list(self._subscribers):
                try:
                    sub.put_nowait(event)
                except queue.Full:
                    pass
            return event

    def close(self) -> None:
        with self._lock:
            self._closed = True
            for sub in list(self._subscribers):
                try:
                    sub.put_nowait(None)
                except queue.Full:
                    pass

    def subscribe(self) -> tuple[list[dict[str, Any]], queue.Queue[dict[str, Any] | None], bool]:
        q: queue.Queue[dict[str, Any] | None] = queue.Queue(maxsize=1024)
        with self._lock:
            snapshot = list(self._history)
            closed = self._closed
            if not closed:
                self._subscribers.append(q)
        return snapshot, q, closed

    def unsubscribe(self, q: queue.Queue[dict[str, Any] | None]) -> None:
        with self._lock:
            if q in self._subscribers:
                self._subscribers.remove(q)

    def on_iteration(self, iteration: int, max_iterations: int) -> None:
        self.publish("iteration", {"iteration": iteration, "max_iterations": max_iterations})

    def on_usage(
        self,
        total_tokens: int,
        max_total_tokens: int,
        completion_tokens: int,
        max_completion_tokens: int,
        timings: dict,
    ) -> None:
        self.publish("usage", {
            "total_tokens": total_tokens,
            "max_total_tokens": max_total_tokens,
            "completion_tokens": completion_tokens,
            "max_completion_tokens": max_completion_tokens,
            "timings": timings,
        })

    def on_stream_start(self) -> None:
        self.publish("stream_start", {})

    def on_stream_delta(self, channel: str, text: str) -> None:
        self.publish("stream_delta", {"channel": channel, "text": text})

    def on_stream_tool_call(self) -> None:
        self.publish("stream_tool_call", {})

    def on_stream_end(self) -> None:
        self.publish("stream_end", {})

    def on_tool_call(self, tool_call: dict) -> None:
        self.publish("tool_call", {"tool_call": tool_call})

    def on_tool_result(self, tool_call: dict, tool_response: dict) -> None:
        self.publish("tool_result", {"tool_call": tool_call, "tool_response": tool_response})

    def on_phase(self, phase: str, detail: str = "") -> None:
        self.publish("phase", {"phase": phase, "detail": detail})

    def on_git_checkpoint(self, commit: str, label: str, changed: bool) -> None:
        self.publish("git_checkpoint", {"commit": commit, "label": label, "changed": changed})

    def on_recovery(self, message: str) -> None:
        self.publish("recovery", {"message": message})


@dataclass
class PendingApproval:
    call_id: str
    tool_call: dict[str, Any]
    created_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    event: threading.Event = field(default_factory=threading.Event)
    approved: bool | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "call_id": self.call_id,
            "tool_call": self.tool_call,
            "created_at": self.created_at,
        }


@dataclass
class ActiveRun:
    run_id: str
    kind: str  # "supervisor" | "research"
    project: str | None
    mode: str
    task: str
    sink: BroadcastEventSink
    cancel_event: threading.Event
    created_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    status: str = "running"
    reason: str | None = None
    pending_approvals: dict[str, PendingApproval] = field(default_factory=dict)
    thread: threading.Thread | None = None
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def request_approval(self, tool_call: dict[str, Any]) -> bool:
        call_id = str(tool_call.get("id") or uuid4().hex[:12])
        pending = PendingApproval(call_id=call_id, tool_call=tool_call)
        with self._lock:
            self.pending_approvals[call_id] = pending
        self.sink.publish("approval_required", pending.to_dict())
        try:
            while not pending.event.wait(timeout=0.25):
                if self.cancel_event.is_set():
                    raise RunCancelledError("Cancelled while waiting for tool approval.")
            return bool(pending.approved)
        finally:
            with self._lock:
                self.pending_approvals.pop(call_id, None)

    def resolve_approval(self, call_id: str, approved: bool) -> bool:
        with self._lock:
            pending = self.pending_approvals.get(call_id)
            if pending is None:
                return False
            pending.approved = approved
            pending.event.set()
        self.sink.publish("approval_resolved", {"call_id": call_id, "approved": approved})
        return True

    def list_pending_approvals(self) -> list[dict[str, Any]]:
        with self._lock:
            return [p.to_dict() for p in self.pending_approvals.values()]


class RunManager:
    """Coordinates reading run history and executing live Supervisor/Research runs."""

    def __init__(
        self,
        *,
        project_root: Path = PROJECT_ROOT,
        runs_dir: str | Path = "runs",
        versions_dir: str | Path = "versions",
    ):
        self.project_root = Path(project_root).resolve()
        self.runs_dir = (self.project_root / runs_dir).resolve() if not Path(runs_dir).is_absolute() else Path(runs_dir).resolve()
        self.versions_dir = (self.project_root / versions_dir).resolve() if not Path(versions_dir).is_absolute() else Path(versions_dir).resolve()
        self.runs_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._active: dict[str, ActiveRun] = {}

    def load_config(self, name: str) -> dict[str, Any]:
        path = self.project_root / "config" / f"{name}.yaml"
        with path.open(encoding="utf-8") as file:
            return yaml.safe_load(file)

    def has_active_supervisor(self) -> bool:
        with self._lock:
            return any(r.kind == "supervisor" and r.status == "running" for r in self._active.values())

    def get_active_run(self, run_id: str) -> ActiveRun | None:
        with self._lock:
            return self._active.get(run_id)

    def _validate_run_id(self, run_id: str) -> Path:
        if not isinstance(run_id, str) or not RUN_ID_RE.fullmatch(run_id):
            raise ValueError("Invalid run ID.")
        path = self.runs_dir / run_id
        if path.is_symlink():
            raise ValueError("Invalid run directory.")
        return path

    @staticmethod
    def _read_json(path: Path) -> dict[str, Any] | None:
        if not path.is_file() or path.is_symlink():
            return None
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    @staticmethod
    def _read_events(path: Path, limit: int = 500) -> list[dict[str, Any]]:
        if not path.is_file() or path.is_symlink():
            return []
        events = []
        try:
            with path.open(encoding="utf-8") as file:
                for line in file:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        events.append(json.loads(line))
                    except ValueError:
                        continue
        except OSError:
            return []
        return events[-limit:]

    def list_runs(self) -> list[dict[str, Any]]:
        items: dict[str, dict[str, Any]] = {}
        if self.runs_dir.is_dir():
            for entry in sorted(self.runs_dir.iterdir(), reverse=True):
                if not entry.is_dir() or entry.is_symlink() or not RUN_ID_RE.fullmatch(entry.name):
                    continue
                run_id = entry.name
                checkpoint = self._read_json(entry / "checkpoint.json")
                metrics = self._read_json(entry / "metrics.json")
                research_meta = self._read_json(entry / "research_meta.json")
                research_report = self._read_json(entry / "research_report.json")
                if checkpoint:
                    settings = checkpoint.get("settings") or {}
                    items[run_id] = {
                        "run_id": run_id,
                        "kind": "supervisor",
                        "project": settings.get("project"),
                        "mode": settings.get("mode", "maintenance"),
                        "phase": checkpoint.get("phase"),
                        "status": checkpoint.get("status") or ("running" if checkpoint.get("phase") != "finished" else "finished"),
                        "reason": checkpoint.get("reason"),
                        "task": (checkpoint.get("task") or "")[:240],
                        "created_at": checkpoint.get("created_at"),
                        "updated_at": checkpoint.get("updated_at"),
                        "repairs": checkpoint.get("repairs", 0),
                        "test_repairs": checkpoint.get("test_repairs", 0),
                        "rounds": len(checkpoint.get("rounds") or []),
                        "active": False,
                        "metrics_summary": self._metrics_summary(metrics),
                    }
                elif research_meta or research_report:
                    meta = research_meta or {}
                    items[run_id] = {
                        "run_id": run_id,
                        "kind": "research",
                        "project": None,
                        "mode": "research",
                        "phase": meta.get("phase", "finished" if research_report else "unknown"),
                        "status": meta.get("status", "passed" if research_report else "unknown"),
                        "reason": meta.get("reason"),
                        "task": (meta.get("task") or (research_report or {}).get("question") or "")[:240],
                        "created_at": meta.get("created_at"),
                        "updated_at": meta.get("updated_at"),
                        "repairs": 0,
                        "test_repairs": 0,
                        "rounds": 0,
                        "active": False,
                        "metrics_summary": self._metrics_summary(metrics),
                    }
        with self._lock:
            for run_id, active in self._active.items():
                entry = items.get(run_id, {
                    "run_id": run_id,
                    "kind": active.kind,
                    "project": active.project,
                    "mode": active.mode,
                    "phase": "running",
                    "task": active.task[:240],
                    "created_at": active.created_at,
                    "updated_at": active.created_at,
                    "repairs": 0,
                    "test_repairs": 0,
                    "rounds": 0,
                    "metrics_summary": None,
                })
                entry["active"] = active.status == "running"
                if active.status == "running":
                    entry["status"] = "running"
                elif active.reason:
                    entry["reason"] = active.reason
                entry["pending_approvals"] = len(active.list_pending_approvals())
                items[run_id] = entry

        return sorted(
            items.values(),
            key=lambda x: x.get("updated_at") or x.get("created_at") or x["run_id"],
            reverse=True,
        )

    @staticmethod
    def _metrics_summary(metrics: dict[str, Any] | None) -> dict[str, Any] | None:
        if not metrics:
            return None
        tokens = metrics.get("tokens") or {}
        return {
            "total_tokens": (tokens.get("total_tokens") or {}).get("sum"),
            "completion_tokens": (tokens.get("completion_tokens") or {}).get("sum"),
            "cached_prompt_tokens": (tokens.get("cached_prompt_tokens") or {}).get("sum"),
            "tokens_per_second": metrics.get("generation_tokens_per_second"),
            "model_responses": metrics.get("model_responses"),
            "tool_results": metrics.get("tool_results"),
            "generation_loops_detected": metrics.get("generation_loops_detected"),
            "wall_seconds": metrics.get("completed_session_wall_seconds"),
        }

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        run_dir = self._validate_run_id(run_id)
        active = self.get_active_run(run_id)
        if not run_dir.is_dir() and active is None:
            return None
        checkpoint = self._read_json(run_dir / "checkpoint.json") if run_dir.is_dir() else None
        metrics = self._read_json(run_dir / "metrics.json") if run_dir.is_dir() else None
        events = self._read_events(run_dir / "events.jsonl") if run_dir.is_dir() else []
        research_report = self._read_json(run_dir / "research_report.json") if run_dir.is_dir() else None
        research_meta = self._read_json(run_dir / "research_meta.json") if run_dir.is_dir() else None
        kind = "research" if (research_meta or research_report or (active and active.kind == "research")) else "supervisor"
        return {
            "run_id": run_id,
            "kind": kind,
            "active": active is not None and active.status == "running",
            "live_status": active.status if active else None,
            "live_reason": active.reason if active else None,
            "pending_approvals": active.list_pending_approvals() if active else [],
            "checkpoint": checkpoint,
            "research_meta": research_meta,
            "research_report": research_report,
            "metrics": metrics,
            "events": events,
        }

    def cancel_run(self, run_id: str) -> bool:
        active = self.get_active_run(run_id)
        if active is None or active.status != "running":
            return False
        active.cancel_event.set()
        active.sink.publish("cancel_requested", {"run_id": run_id})
        return True

    def resolve_approval(self, run_id: str, call_id: str, approved: bool) -> bool:
        active = self.get_active_run(run_id)
        if active is None:
            return False
        return active.resolve_approval(call_id, approved)

    def start_supervisor_run(
        self,
        *,
        project: str | None = None,
        mode: str = "maintenance",
        task: str = "",
        previous_review: str | None = None,
        max_repairs: int = 2,
        min_tests: int = 1,
        auto_rollback: bool = False,
        require_approval: bool | None = None,
        resume_id: str | None = None,
    ) -> str:
        if self.has_active_supervisor():
            raise RuntimeError("Another supervisor run is already active.")

        sandboxes = self.load_config("sandboxes")["sandboxes"]
        agents_cfg = self.load_config("agents")["agents"]
        backend_cfg = self.load_config("backends")["backends"]["qwen"]
        dev_workspace = sandboxes["rust"]["workspace"]
        test_workspace = sandboxes["rust_testing"]["workspace"]
        manager = WorkspaceManager(dev_workspace, test_workspace)
        checkpoints = ObservedCheckpointManager(self.runs_dir)

        if resume_id:
            state = checkpoints.load(resume_id)
            settings = state["settings"]
            project = settings["project"]
            previous_review = settings.get("previous_review")
            max_repairs = settings["max_repairs"]
            min_tests = settings["min_tests"]
            mode = settings.get("mode", "maintenance")
            auto_rollback = settings.get("auto_rollback", False)
            task = state["task"]
            run_id = resume_id
        else:
            if not project:
                raise ValueError("project is required for new supervisor runs.")
            if mode not in {"maintenance", "development"}:
                raise ValueError("mode must be 'maintenance' or 'development'.")
            if not task.strip():
                raise ValueError("task must not be empty.")
            if previous_review is None:
                previous_review = latest_review_seed(checkpoints, manager, project)
                if previous_review is None and mode == "maintenance":
                    raise ValueError("No successful review seed found. Specify previous_review explicitly.")
            # Pre-create run_id via CheckpointManager so the API can immediately return it.
            git_settings = {
                "project": project,
                "previous_review": previous_review,
                "max_repairs": max_repairs,
                "min_tests": min_tests,
                "developer_workspace": str(manager.developer_workspace),
                "testing_workspace": str(manager.testing_workspace),
                "versions_root": str(self.versions_dir),
                "auto_rollback": bool(auto_rollback),
            }
            if mode == "development":
                git_settings["mode"] = mode
            state = checkpoints.create(git_settings, task)
            run_id = state["run_id"]
            resume_id = run_id

        sink = BroadcastEventSink()
        cancel_event = threading.Event()
        active = ActiveRun(
            run_id=run_id,
            kind="supervisor",
            project=project,
            mode=mode,
            task=task,
            sink=sink,
            cancel_event=cancel_event,
        )
        with self._lock:
            self._active[run_id] = active

        def worker():
            try:
                with checkpoints.exclusive():
                    loaded = checkpoints.load(resume_id)
                    checkpoints.observe_resume(loaded)
                    git = GitManager(dev_workspace, self.versions_dir, testing_workspace=test_workspace)
                    raw_backend = QwenBackend(backend_cfg, event_sink=sink, cancel_event=cancel_event)
                    backend = ObservedBackend(raw_backend, checkpoints.logger)

                    def make_registry(workspace, review=False):
                        rust = RustSandbox({**sandboxes["rust"], "workspace": workspace}, cancel_event=cancel_event)
                        fs = PythonSandbox({**sandboxes["python"], "workspace": workspace}, cancel_event=cancel_event)
                        reg = ToolRegistry()
                        for tool in create_rust_tools(rust):
                            if not review or tool.name in {"cargo_test", "cargo_check"}:
                                reg.register(tool)
                        for tool in create_filesystem_tools(fs):
                            if not review or tool.name in {"list_files", "read_file"}:
                                reg.register(tool)
                        return reg

                    dev_cfg = dict(agents_cfg["rust_developer"])
                    if require_approval is not None:
                        dev_cfg["require_approval"] = bool(require_approval)
                    developer = DeveloperAgent(
                        backend=backend,
                        tool_registry=ObservedToolRegistry(make_registry(dev_workspace), checkpoints.logger),
                        config=dev_cfg,
                        event_sink=sink,
                        approval_handler=active.request_approval,
                        cancel_event=cancel_event,
                    )
                    review_cfg = dict(agents_cfg["rust_testing"])
                    review_cfg["system_prompt"] += (
                        "\nFor this supervised regression review, do not create or modify any tests "
                        "or source files. Only inspect the supplied snapshot, run its existing "
                        "tests and submit the structured report. This overrides earlier instructions "
                        "to create additional tests. Report any test defect without editing it."
                    )
                    tester = TestingAgent(
                        backend=backend,
                        tool_registry=ObservedToolRegistry(make_registry(test_workspace, review=True), checkpoints.logger),
                        config=review_cfg,
                        event_sink=sink,
                        approval_handler=active.request_approval,
                        cancel_event=cancel_event,
                    )

                    def repair_tests(snapshot, repair_task):
                        rust = RustSandbox({**sandboxes["rust"], "workspace": test_workspace}, cancel_event=cancel_event)
                        fs = PythonSandbox({**sandboxes["python"], "workspace": test_workspace}, cancel_event=cancel_event)
                        reg = ToolRegistry()
                        register_repair_tools(reg, create_rust_tools(rust), create_filesystem_tools(fs), snapshot.project)
                        cfg = {
                            **agents_cfg["rust_testing"],
                            "max_iterations": 12,
                            "max_tool_calls": 20,
                            "system_prompt": (
                                "You are a Rust test repair agent. Fix only the verified defect in the supplied "
                                "independent_tests.rs file. Preserve the tested behavior and all other tests. "
                                "Never change implementation files, skip tests, relax valid expectations or "
                                "introduce side effects outside the test's purpose. Inspect before editing. "
                                "Run cargo_test after the change. Stop with a short summary; do not repeat "
                                "unchanged failing commands or investigate optional improvements. "
                                "If uncertain, leave the test unchanged and explain the limitation."
                            ),
                        }
                        return ToolAgent(
                            backend=backend,
                            tool_registry=ObservedToolRegistry(reg, checkpoints.logger),
                            config=cfg,
                            event_sink=sink,
                            approval_handler=active.request_approval,
                            cancel_event=cancel_event,
                        ).run(repair_task)

                    def generate_tests(snapshot, gen_task):
                        fs = PythonSandbox({**sandboxes["python"], "workspace": test_workspace}, cancel_event=cancel_event)
                        reg = ToolRegistry()
                        register_generation_tools(reg, create_filesystem_tools(fs), fs, snapshot.project)
                        cfg = {
                            **agents_cfg["rust_testing"],
                            "system_prompt": (
                                "You are an independent Rust test author. "
                                "Inspect the requested task, implementation and existing tests. "
                                "Create a small set of focused integration tests. "
                                "Prefer simple deterministic tests over complex tests. "
                                "Cover the required behavior with at most six new tests. "
                                "Use a uniquely named module with its own imports. "
                                "Preserve all existing tests. Do not duplicate existing test cases. "
                                "Do not introduce Clone or Copy requirements unless explicitly required by the task. "
                                "Use append_independent_tests once to append the module. "
                                "After a successful append, finish immediately with a short summary. "
                                "Do not append corrected copies of existing tests. "
                                "The next agent will compile, execute and review the tests. "
                                "Do not speculate about test results."
                            ),
                        }
                        return ToolAgent(
                            backend=backend,
                            tool_registry=ObservedToolRegistry(reg, checkpoints.logger),
                            config=cfg,
                            event_sink=sink,
                            approval_handler=active.request_approval,
                            cancel_event=cancel_event,
                        ).run(
                            f"Create independent tests for the crate in directory {snapshot.project}.\n"
                            f"Read its Cargo.toml, source and existing tests first.\nOriginal task:\n{gen_task}"
                        )

                    supervisor = Supervisor(
                        developer, tester, manager, max_repairs, min_tests,
                        test_repairer=repair_tests, checkpoint_manager=checkpoints,
                        git_manager=git, auto_rollback=auto_rollback,
                        mode=mode, test_generator=generate_tests,
                        event_sink=sink, cancel_event=cancel_event,
                    )
                    result = supervisor.run(project, previous_review, task, resume_id=resume_id)
                    active.status = result.status
                    active.reason = result.reason
                    sink.publish("run_finished", {"status": result.status, "reason": result.reason})
            except Exception as error:
                active.status = "error"
                active.reason = str(error)
                sink.publish("run_error", {"error": str(error)})
            finally:
                sink.close()

        thread = threading.Thread(target=worker, name=f"supervisor-{run_id}", daemon=True)
        active.thread = thread
        thread.start()
        return run_id

    def start_research_run(self, *, query: str, require_approval: bool | None = None) -> str:
        task = query.strip()
        if not task:
            raise ValueError("Research query must not be empty.")
        research_cfg = self.load_config("research")["research"]
        backend_cfg = self.load_config("backends")["backends"]["qwen"]
        now = datetime.now(timezone.utc)
        run_id = f"{now:%Y%m%dT%H%M%S}_{uuid4().hex[:12]}"
        run_dir = self.runs_dir / run_id
        run_dir.mkdir(mode=0o700)

        meta = {
            "run_id": run_id,
            "kind": "research",
            "task": task,
            "phase": "research_running",
            "status": "running",
            "reason": None,
            "created_at": now.isoformat(),
            "updated_at": now.isoformat(),
        }
        (run_dir / "research_meta.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")

        sink = BroadcastEventSink()
        cancel_event = threading.Event()
        active = ActiveRun(
            run_id=run_id,
            kind="research",
            project=None,
            mode="research",
            task=task,
            sink=sink,
            cancel_event=cancel_event,
        )
        with self._lock:
            self._active[run_id] = active

        def save_meta(phase: str, status: str, reason: str | None = None):
            meta["phase"] = phase
            meta["status"] = status
            meta["reason"] = reason
            meta["updated_at"] = datetime.now(timezone.utc).isoformat()
            (run_dir / "research_meta.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")

        def worker():
            logger = RunLogger()
            logger.bind(run_dir, phase="research_running")
            try:
                raw_backend = QwenBackend(backend_cfg, event_sink=sink, cancel_event=cancel_event)
                backend = ObservedBackend(raw_backend, logger)
                registry = ObservedToolRegistry(ToolRegistry(), logger)
                session = ResearchTools(
                    SearXNGProvider(research_cfg["search_port"], research_cfg["search_timeout"], research_cfg["max_results"]),
                    WebpageReader(research_cfg["allowed_hosts"], research_cfg["page_timeout"], research_cfg["max_page_chars"]),
                    research_cfg["max_searches"],
                    research_cfg["max_fetches"],
                )
                agent_cfg = dict(research_cfg["agent"])
                if require_approval is not None:
                    agent_cfg["require_approval"] = bool(require_approval)
                agent = ResearchAgent(
                    backend,
                    registry,
                    agent_cfg,
                    session,
                    event_sink=sink,
                    approval_handler=active.request_approval,
                    cancel_event=cancel_event,
                )
                sink.on_phase("research_running", "Researching sources")
                report = agent.run_report(task)
                output = json.dumps(report.to_dict(), indent=2, ensure_ascii=False)
                (run_dir / "research_report.json").write_text(output + "\n", encoding="utf-8")
                save_meta("finished", "passed", "Research report completed.")
                logger.emit("checkpoint", phase="finished", status="passed")
                active.status = "passed"
                active.reason = "Research report completed."
                sink.publish("run_finished", {"status": "passed", "reason": active.reason})
            except RunCancelledError as error:
                save_meta("paused", "paused", str(error))
                logger.emit("checkpoint", phase="paused", status="paused")
                active.status = "paused"
                active.reason = str(error)
                sink.publish("run_finished", {"status": "paused", "reason": str(error)})
            except Exception as error:
                save_meta("finished", "error", str(error))
                logger.emit("checkpoint", phase="finished", status="error")
                active.status = "error"
                active.reason = str(error)
                sink.publish("run_error", {"error": str(error)})
            finally:
                logger.close()
                sink.close()

        thread = threading.Thread(target=worker, name=f"research-{run_id}", daemon=True)
        active.thread = thread
        thread.start()
        return run_id
