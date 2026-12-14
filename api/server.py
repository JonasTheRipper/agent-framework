"""Localhost-only HTTP + SSE API server for the Agent Framework."""
from __future__ import annotations

import json
import mimetypes
import queue
import re
import shutil
import urllib.error
import urllib.request
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

from orchestration.checkpoint_manager import CheckpointManager
from orchestration.git_manager import GitManager
from orchestration.review_seed import latest_review_seed
from orchestration.workspace_manager import WorkspaceManager
from .run_manager import PROJECT_ROOT, RunManager

MAX_BODY_BYTES = 256 * 1024
PROJECT_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9_-]{0,63}$")
RUN_ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,95}$")
CALL_ID_RE = re.compile(r"^[a-zA-Z0-9_-]{1,96}$")


def _probe_http(url: str, timeout: float = 1.5) -> dict[str, Any]:
    req = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return {"ok": 200 <= resp.status < 400, "status": resp.status}
    except urllib.error.HTTPError as err:
        return {"ok": False, "status": err.code, "error": str(err.reason)}
    except Exception as err:
        return {"ok": False, "status": None, "error": type(err).__name__}


def _workspace_status(path_str: str) -> dict[str, Any]:
    path = Path(path_str)
    exists = path.exists()
    mounted = path.is_mount() if exists else False
    usage = None
    if exists:
        try:
            du = shutil.disk_usage(path)
            usage = {
                "total_bytes": du.total,
                "used_bytes": du.used,
                "free_bytes": du.free,
                "used_percent": round(100.0 * du.used / du.total, 1) if du.total else 0.0,
            }
        except OSError:
            usage = None
    return {
        "path": str(path),
        "exists": exists,
        "mounted": mounted,
        "disk": usage,
    }


def _dir_size(path: Path, max_files: int = 2000) -> int:
    total = 0
    count = 0
    try:
        for item in path.rglob("*"):
            count += 1
            if count > max_files:
                break
            if item.is_file() and not item.is_symlink():
                try:
                    total += item.stat().st_size
                except OSError:
                    pass
    except OSError:
        pass
    return total


class AgentHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        server_address: tuple[str, int],
        run_manager: RunManager,
        frontend_dir: Path,
        api_token: str | None = None,
    ):
        self.run_manager = run_manager
        self.frontend_dir = frontend_dir.resolve()
        self.api_token = api_token
        super().__init__(server_address, AgentRequestHandler)


class AgentRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:
        # Keep stdout clean; errors still surface via structured responses.
        pass

    @property
    def manager(self) -> RunManager:
        return self.server.run_manager  # type: ignore[attr-defined]

    @property
    def frontend_dir(self) -> Path:
        return self.server.frontend_dir  # type: ignore[attr-defined]

    def _allowed_hosts(self) -> set[str]:
        port = self.server.server_port
        return {f"127.0.0.1:{port}", f"localhost:{port}", "127.0.0.1", "localhost"}

    def _check_security(self, *, mutating: bool = False) -> bool:
        host = (self.headers.get("Host") or "").strip().lower()
        if host and host not in self._allowed_hosts():
            self._send_json({"error": "Forbidden Host header."}, HTTPStatus.FORBIDDEN)
            return False
        token = self.server.api_token  # type: ignore[attr-defined]
        if token and self.path.startswith("/api/"):
            auth = self.headers.get("Authorization") or ""
            header_token = self.headers.get("X-AGY-Token") or ""
            if auth != f"Bearer {token}" and header_token != token:
                self._send_json({"error": "Unauthorized."}, HTTPStatus.UNAUTHORIZED)
                return False
        if mutating:
            origin = (self.headers.get("Origin") or "").strip().lower()
            if origin:
                port = self.server.server_port
                allowed_origins = {f"http://127.0.0.1:{port}", f"http://localhost:{port}"}
                if origin not in allowed_origins:
                    self._send_json({"error": "Forbidden Origin header."}, HTTPStatus.FORBIDDEN)
                    return False
        return True

    def _send_json(self, payload: Any, status: int = HTTPStatus.OK) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def _read_json_body(self) -> dict[str, Any]:
        raw_len = self.headers.get("Content-Length")
        if raw_len is None:
            return {}
        try:
            length = int(raw_len)
        except ValueError as err:
            raise ValueError("Invalid Content-Length.") from err
        if length < 0 or length > MAX_BODY_BYTES:
            raise ValueError("Request body exceeds size limit.")
        if length == 0:
            return {}
        raw = self.rfile.read(length)
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("Expected JSON object body.")
        return data

    def _serve_static(self, rel_path: str) -> None:
        if rel_path in {"", "/"}:
            rel_path = "index.html"
        else:
            rel_path = rel_path.lstrip("/")
        if rel_path.startswith("static/"):
            rel_path = rel_path[len("static/"):]
        if ".." in Path(rel_path).parts or "\\" in rel_path or "\x00" in rel_path:
            self._send_json({"error": "Invalid static path."}, HTTPStatus.BAD_REQUEST)
            return
        target = (self.frontend_dir / rel_path).resolve()
        if not target.is_relative_to(self.frontend_dir) or not target.is_file():
            self._send_json({"error": "Not found."}, HTTPStatus.NOT_FOUND)
            return
        ctype, _ = mimetypes.guess_type(str(target))
        content = target.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", (ctype or "application/octet-stream") + ("; charset=utf-8" if (ctype or "").startswith("text/") or ctype in ("application/javascript", "application/json") else ""))
        self.send_header("Content-Length", str(len(content)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(content)

    def do_GET(self) -> None:
        if not self._check_security(mutating=False):
            return
        parsed = urlsplit(self.path)
        path = unquote(parsed.path)
        query = parse_qs(parsed.query)

        try:
            if not path.startswith("/api/"):
                self._serve_static(path)
                return

            if path == "/api/health":
                self._handle_health()
                return
            if path == "/api/config":
                self._handle_config()
                return
            if path == "/api/runs":
                self._send_json({"runs": self.manager.list_runs()})
                return
            if path == "/api/projects":
                self._handle_projects()
                return
            if path == "/api/snapshots":
                self._handle_snapshots()
                return

            parts = [p for p in path.split("/") if p]
            # /api/runs/{run_id}
            if len(parts) == 3 and parts[:2] == ["api", "runs"]:
                run_id = parts[2]
                data = self.manager.get_run(run_id)
                if data is None:
                    self._send_json({"error": "Run not found."}, HTTPStatus.NOT_FOUND)
                    return
                self._send_json(data)
                return

            # /api/runs/{run_id}/stream
            if len(parts) == 4 and parts[:2] == ["api", "runs"] and parts[3] == "stream":
                self._handle_stream(parts[2])
                return

            # /api/projects/{project}/history
            if len(parts) == 4 and parts[:2] == ["api", "projects"] and parts[3] == "history":
                self._handle_project_history(parts[2])
                return

            # /api/projects/{project}/diff
            if len(parts) == 4 and parts[:2] == ["api", "projects"] and parts[3] == "diff":
                before = (query.get("before") or [""])[0]
                after = (query.get("after") or [""])[0]
                self._handle_project_diff(parts[2], before, after)
                return

            self._send_json({"error": "Endpoint not found."}, HTTPStatus.NOT_FOUND)
        except ValueError as err:
            self._send_json({"error": str(err)}, HTTPStatus.BAD_REQUEST)
        except Exception as err:
            self._send_json({"error": str(err)}, HTTPStatus.INTERNAL_SERVER_ERROR)

    def do_POST(self) -> None:
        if not self._check_security(mutating=True):
            return
        parsed = urlsplit(self.path)
        path = unquote(parsed.path)
        parts = [p for p in path.split("/") if p]

        try:
            body = self._read_json_body()

            # POST /api/runs
            if path == "/api/runs":
                kind = body.get("kind", "supervisor")
                if kind == "research":
                    run_id = self.manager.start_research_run(
                        query=str(body.get("query") or body.get("task") or ""),
                        require_approval=body.get("require_approval"),
                    )
                    self._send_json({"run_id": run_id, "kind": "research"}, HTTPStatus.CREATED)
                    return
                if kind == "supervisor":
                    run_id = self.manager.start_supervisor_run(
                        project=body.get("project"),
                        mode=str(body.get("mode") or "maintenance"),
                        task=str(body.get("task") or ""),
                        previous_review=body.get("previous_review") or None,
                        max_repairs=int(body.get("max_repairs", 2)),
                        min_tests=int(body.get("min_tests", 1)),
                        auto_rollback=bool(body.get("auto_rollback", False)),
                        require_approval=body.get("require_approval"),
                    )
                    self._send_json({"run_id": run_id, "kind": "supervisor"}, HTTPStatus.CREATED)
                    return
                self._send_json({"error": "kind must be 'supervisor' or 'research'."}, HTTPStatus.BAD_REQUEST)
                return

            # POST /api/runs/{run_id}/resume
            if len(parts) == 4 and parts[:2] == ["api", "runs"] and parts[3] == "resume":
                run_id = parts[2]
                if not RUN_ID_RE.fullmatch(run_id):
                    raise ValueError("Invalid run ID.")
                resumed_id = self.manager.start_supervisor_run(
                    resume_id=run_id,
                    require_approval=body.get("require_approval"),
                )
                self._send_json({"run_id": resumed_id, "status": "running"}, HTTPStatus.OK)
                return

            # POST /api/runs/{run_id}/cancel
            if len(parts) == 4 and parts[:2] == ["api", "runs"] and parts[3] == "cancel":
                run_id = parts[2]
                if not RUN_ID_RE.fullmatch(run_id):
                    raise ValueError("Invalid run ID.")
                ok = self.manager.cancel_run(run_id)
                if not ok:
                    self._send_json({"error": "Run is not active."}, HTTPStatus.CONFLICT)
                    return
                self._send_json({"run_id": run_id, "cancelled": True})
                return

            # POST /api/runs/{run_id}/approvals/{call_id}
            if len(parts) == 5 and parts[:2] == ["api", "runs"] and parts[3] == "approvals":
                run_id, call_id = parts[2], parts[4]
                if not RUN_ID_RE.fullmatch(run_id) or not CALL_ID_RE.fullmatch(call_id):
                    raise ValueError("Invalid run or call ID.")
                if "approved" not in body or not isinstance(body["approved"], bool):
                    raise ValueError("'approved' boolean is required.")
                ok = self.manager.resolve_approval(run_id, call_id, body["approved"])
                if not ok:
                    self._send_json({"error": "No matching pending approval."}, HTTPStatus.NOT_FOUND)
                    return
                self._send_json({"run_id": run_id, "call_id": call_id, "approved": body["approved"]})
                return

            # POST /api/projects/{project}/restore
            if len(parts) == 4 and parts[:2] == ["api", "projects"] and parts[3] == "restore":
                project = parts[2]
                if not PROJECT_RE.fullmatch(project):
                    raise ValueError("Invalid project name.")
                if self.manager.has_active_supervisor():
                    self._send_json({"error": "Stop active supervisor runs before restoring."}, HTTPStatus.CONFLICT)
                    return
                if body.get("confirm") is not True:
                    raise ValueError("Restore requires confirm=true.")
                commit = str(body.get("commit") or "")
                sandboxes = self.manager.load_config("sandboxes")["sandboxes"]
                git = GitManager(
                    sandboxes["rust"]["workspace"],
                    self.manager.versions_dir,
                    testing_workspace=sandboxes["rust_testing"]["workspace"],
                )
                result = git.restore(project, commit)
                self._send_json({
                    "project": result.project,
                    "restored_commit": result.restored_commit,
                    "previous_commit": result.previous_commit,
                    "backup_path": str(result.backup_path),
                })
                return

            self._send_json({"error": "Endpoint not found."}, HTTPStatus.NOT_FOUND)
        except ValueError as err:
            self._send_json({"error": str(err)}, HTTPStatus.BAD_REQUEST)
        except RuntimeError as err:
            self._send_json({"error": str(err)}, HTTPStatus.CONFLICT)
        except Exception as err:
            self._send_json({"error": str(err)}, HTTPStatus.INTERNAL_SERVER_ERROR)

    def _handle_health(self) -> None:
        backends = self.manager.load_config("backends")["backends"]
        qwen_base = backends["qwen"]["base_url"].rstrip("/")
        health_url = qwen_base[:-3] + "/health" if qwen_base.endswith("/v1") else qwen_base + "/health"
        research_cfg = self.manager.load_config("research")["research"]
        searx_url = f"http://127.0.0.1:{research_cfg['search_port']}/"
        sandboxes = self.manager.load_config("sandboxes")["sandboxes"]
        workspaces = {
            name: _workspace_status(cfg["workspace"])
            for name, cfg in sandboxes.items()
            if "workspace" in cfg
        }
        self._send_json({
            "qwen": _probe_http(health_url),
            "searxng": _probe_http(searx_url),
            "workspaces": workspaces,
            "active_supervisor": self.manager.has_active_supervisor(),
        })

    def _handle_config(self) -> None:
        tasks_dir = self.manager.project_root / "tasks"
        task_files = []
        if tasks_dir.is_dir():
            for entry in sorted(tasks_dir.glob("*.txt")):
                if entry.is_file() and not entry.is_symlink():
                    try:
                        task_files.append({
                            "name": entry.name,
                            "content": entry.read_text(encoding="utf-8")[:16000],
                        })
                    except OSError:
                        pass
        self._send_json({
            "backends": self.manager.load_config("backends")["backends"],
            "sandboxes": self.manager.load_config("sandboxes")["sandboxes"],
            "research": {
                k: v for k, v in self.manager.load_config("research")["research"].items()
                if k != "agent"
            },
            "agents": {
                name: {k: v for k, v in cfg.items() if k != "system_prompt"}
                for name, cfg in self.manager.load_config("agents")["agents"].items()
            },
            "task_files": task_files,
        })

    def _handle_projects(self) -> None:
        sandboxes = self.manager.load_config("sandboxes")["sandboxes"]
        dev_ws = Path(sandboxes["rust"]["workspace"])
        test_ws = Path(sandboxes["rust_testing"]["workspace"])
        projects = []
        checkpoints = CheckpointManager(self.manager.runs_dir)
        ws_manager = None
        try:
            ws_manager = WorkspaceManager(dev_ws, test_ws)
        except Exception:
            ws_manager = None

        if dev_ws.is_dir():
            for entry in sorted(dev_ws.iterdir()):
                if not entry.is_dir() or entry.is_symlink() or not PROJECT_RE.fullmatch(entry.name):
                    continue
                if not (entry / "Cargo.toml").is_file():
                    continue
                seed = None
                if ws_manager is not None:
                    try:
                        seed = latest_review_seed(checkpoints, ws_manager, entry.name)
                    except Exception:
                        seed = None
                has_git = (self.manager.versions_dir / f"{entry.name}.git").is_dir()
                projects.append({
                    "name": entry.name,
                    "latest_review_seed": seed,
                    "has_git_history": has_git,
                })
        self._send_json({"projects": projects})

    def _handle_project_history(self, project: str) -> None:
        if not PROJECT_RE.fullmatch(project):
            raise ValueError("Invalid project name.")
        sandboxes = self.manager.load_config("sandboxes")["sandboxes"]
        git = GitManager(
            sandboxes["rust"]["workspace"],
            self.manager.versions_dir,
            testing_workspace=sandboxes["rust_testing"]["workspace"],
        )
        entries = git.history_entries(project, limit=50)
        self._send_json({"project": project, "commits": entries})

    def _handle_project_diff(self, project: str, before: str, after: str) -> None:
        if not PROJECT_RE.fullmatch(project):
            raise ValueError("Invalid project name.")
        sandboxes = self.manager.load_config("sandboxes")["sandboxes"]
        git = GitManager(
            sandboxes["rust"]["workspace"],
            self.manager.versions_dir,
            testing_workspace=sandboxes["rust_testing"]["workspace"],
        )
        stat_diff = git.diff(project, before, after)
        unified = git.unified_diff(project, before, after)
        self._send_json({
            "project": project,
            "before": before,
            "after": after,
            "stat": stat_diff,
            "diff": unified,
        })

    def _handle_snapshots(self) -> None:
        sandboxes = self.manager.load_config("sandboxes")["sandboxes"]
        test_ws = Path(sandboxes["rust_testing"]["workspace"])
        dev_ws = Path(sandboxes["rust"]["workspace"])
        referenced_seeds = set()
        for run in self.manager.list_runs():
            run_data = self.manager.get_run(run["run_id"])
            if run_data and run_data.get("checkpoint"):
                seed = run_data["checkpoint"].get("review_seed")
                if seed:
                    referenced_seeds.add(seed)

        snapshots = []
        if test_ws.is_dir():
            for entry in sorted(test_ws.iterdir()):
                if entry.is_dir() and not entry.is_symlink() and not entry.name.startswith("."):
                    snapshots.append({
                        "name": entry.name,
                        "referenced": entry.name in referenced_seeds,
                        "size_bytes": _dir_size(entry),
                    })

        backups = []
        if dev_ws.is_dir():
            for entry in sorted(dev_ws.iterdir()):
                if entry.is_dir() and not entry.is_symlink() and entry.name.startswith(".rollback-"):
                    backups.append({
                        "name": entry.name,
                        "size_bytes": _dir_size(entry),
                    })
        self._send_json({"snapshots": snapshots, "rollback_backups": backups})

    def _handle_stream(self, run_id: str) -> None:
        if not RUN_ID_RE.fullmatch(run_id):
            raise ValueError("Invalid run ID.")
        active = self.manager.get_active_run(run_id)
        if active is None:
            run_data = self.manager.get_run(run_id)
            if run_data is None:
                self._send_json({"error": "Run not found."}, HTTPStatus.NOT_FOUND)
                return
            self.close_connection = True
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "close")
            self.end_headers()
            payload = json.dumps({"type": "snapshot", "data": {"events": run_data["events"]}})
            self.wfile.write(f"event: snapshot\ndata: {payload}\n\n".encode("utf-8"))
            self.wfile.write(b"event: done\ndata: {}\n\n")
            self.wfile.flush()
            return

        history, sub_queue, closed = active.sink.subscribe()
        self.close_connection = True
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.end_headers()
        try:
            for item in history:
                chunk = f"event: {item['type']}\ndata: {json.dumps(item, ensure_ascii=False)}\n\n"
                self.wfile.write(chunk.encode("utf-8"))
            self.wfile.flush()
            if closed:
                self.wfile.write(b"event: done\ndata: {}\n\n")
                self.wfile.flush()
                return
            while True:
                try:
                    item = sub_queue.get(timeout=10.0)
                except queue.Empty:
                    self.wfile.write(b": keepalive\n\n")
                    self.wfile.flush()
                    continue
                if item is None:
                    self.wfile.write(b"event: done\ndata: {}\n\n")
                    self.wfile.flush()
                    break
                chunk = f"event: {item['type']}\ndata: {json.dumps(item, ensure_ascii=False)}\n\n"
                self.wfile.write(chunk.encode("utf-8"))
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            active.sink.unsubscribe(sub_queue)


def create_server(
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
    run_manager: RunManager | None = None,
    frontend_dir: Path | None = None,
    api_token: str | None = None,
) -> AgentHTTPServer:
    if host != "127.0.0.1":
        raise ValueError("Server must bind strictly to 127.0.0.1.")
    manager = run_manager if run_manager is not None else RunManager()
    ui_dir = frontend_dir if frontend_dir is not None else (PROJECT_ROOT / "frontend")
    return AgentHTTPServer((host, port), manager, ui_dir, api_token=api_token)
