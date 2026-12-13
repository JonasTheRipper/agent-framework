"""Atomic, local checkpoints. Only the trusted host orchestration writes these."""
import fcntl
import json
import os
import re
import tempfile
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4


class CheckpointManager:
    VERSION = 1
    RUN_ID = r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,95}"

    def __init__(self, root="runs"):
        self.root = Path(root).resolve()
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)

    @contextmanager
    def exclusive(self):
        """Prevent two supervised runs using this same run root concurrently."""
        with (self.root / ".lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise RuntimeError("Another supervisor is running.") from error
            try:
                yield
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)

    def _directory(self, run_id):
        if not isinstance(run_id, str) or not re.fullmatch(self.RUN_ID, run_id):
            raise ValueError("Invalid run ID.")
        path = self.root / run_id
        if path.is_symlink() or not path.is_dir():
            raise ValueError(f"Unknown run: {run_id}")
        return path

    def create(self, settings, task):
        now = datetime.now(timezone.utc)
        run_id = f"{now:%Y%m%dT%H%M%S}_{uuid4().hex[:12]}"
        (self.root / run_id).mkdir(mode=0o700)
        state = {
            "version": self.VERSION, "run_id": run_id,
            "created_at": now.isoformat(), "settings": settings,
            "task": task, "phase": "review_pending", "rounds": [],
            "repairs": 0, "test_repairs": 0,
            "review_seed": settings["previous_review"],
            "test_candidate": None, "active_snapshot": None,
            "status": None, "reason": None,
        }
        self.save(state)
        return state

    def save(self, state):
        directory = self._directory(state["run_id"])
        state["updated_at"] = datetime.now(timezone.utc).isoformat()
        fd, tmp = tempfile.mkstemp(prefix=".checkpoint-", dir=directory)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as file:
                json.dump(state, file, indent=2, ensure_ascii=False, allow_nan=False)
                file.write("\n")
                file.flush()
                os.fsync(file.fileno())
            os.replace(tmp, directory / "checkpoint.json")
            dir_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)

    def load(self, run_id):
        with (self._directory(run_id) / "checkpoint.json").open(encoding="utf-8") as file:
            state = json.load(file)
        if state.get("version") != self.VERSION or state.get("run_id") != run_id:
            raise ValueError("Incompatible checkpoint version or run ID.")
        if state.get("phase") not in {
            "review_pending", "review_running", "review_complete",
            "implementation_repair_running", "test_repair_running", "paused", "finished",
            "development_running", "test_generation_pending", "test_generation_running"
        }:
            raise ValueError("Invalid checkpoint phase.")
        return state
