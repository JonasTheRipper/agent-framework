"""Local, host-controlled Git snapshots of standalone Rust crates.

Call only when agents/containers are stopped. No Git commands are run in a
project directory; the agent never receives access to the bare repository.
"""
from dataclasses import dataclass
import os
import ctypes
import shutil
from pathlib import Path
import re
import stat
import subprocess
import tempfile


@dataclass(frozen=True)
class GitCheckpoint:
    project: str
    commit: str
    changed: bool


@dataclass(frozen=True)
class GitRestoreResult:
    project: str
    restored_commit: str
    previous_commit: str
    backup_path: Path


class GitManager:
    PROJECT_PATTERN = r"[a-zA-Z][a-zA-Z0-9_-]{0,63}"
    PROJECT_ENTRIES = ("Cargo.toml", "Cargo.lock", "src", "tests", "examples", "benches", "build.rs")
    MAX_FILE_BYTES = 32 * 1024 * 1024
    MAX_TOTAL_BYTES = 256 * 1024 * 1024
    MAX_ENTRIES = 4096
    MAX_DEPTH = 32
    REF = "refs/heads/main"

    def __init__(self, developer_workspace, versions_root="versions", *, testing_workspace):
        self.workspace = Path(developer_workspace).resolve(strict=True)
        self.testing_workspace = Path(testing_workspace).resolve(strict=True)
        self.root = Path(versions_root).resolve()
        for workspace in (self.workspace, self.testing_workspace):
            if not workspace.is_dir() or not workspace.is_mount():
                raise ValueError(f"Workspace not mounted: {workspace}")
            if self.root.is_relative_to(workspace) or workspace.is_relative_to(self.root):
                raise ValueError("Version storage must be outside all agent workspaces.")
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        # Do not inherit Git configuration, alternate objects, trace settings, etc.
        self.env = {
            key: value for key, value in os.environ.items()
            if not key.startswith("GIT_")
        }
        self.env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_SYSTEM=os.devnull,
                        GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT="0",
                        GIT_AUTHOR_NAME="Agent Framework", GIT_AUTHOR_EMAIL="framework@localhost",
                        GIT_COMMITTER_NAME="Agent Framework", GIT_COMMITTER_EMAIL="framework@localhost",
                        LC_ALL="C")

    def _git(self, repo, *args, data=None, allowed=(0,)):
        result = subprocess.run(
            ["git", "-c", "core.hooksPath=/dev/null", "-c", "gc.auto=0",
             "--git-dir", str(repo), *args],
            input=data if data is not None else b"", stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, cwd=self.root, env=self.env, timeout=60,
        )
        if result.returncode not in allowed:
            raise RuntimeError(f"Git {args[0]} failed: {result.stderr.decode(errors='replace')[-2000:]}")
        return result

    def _project(self, project):
        if not isinstance(project, str) or not re.fullmatch(self.PROJECT_PATTERN, project):
            raise ValueError("Invalid project name.")
        if not self.workspace.is_mount() or not self.testing_workspace.is_mount():
            raise ValueError("Workspace not mounted.")
        source = self.workspace / project
        if not stat.S_ISDIR(source.lstat().st_mode):
            raise ValueError("Expected a real project directory.")
        return source

    def _repo(self, project, *, create=False):
        self._project(project)
        repo = self.root / (project + ".git")
        if not repo.exists() and not repo.is_symlink() and create:
            # Empty template prevents user/system templates from installing hooks.
            with tempfile.TemporaryDirectory(dir=self.root) as template:
                self._git(repo, "init", "--bare", "--object-format=sha1",
                          "--initial-branch=main", f"--template={template}")
        if not repo.is_dir() or repo.is_symlink():
            raise ValueError("No valid local Git repository.")
        return repo

    @staticmethod
    def _oid(output):
        value = output.decode("ascii").strip()
        if not re.fullmatch(r"[0-9a-f]{40}", value):
            raise RuntimeError("Invalid Git object ID.")
        return value

    def _head(self, repo):
        result = self._git(repo, "rev-parse", "--verify", "--quiet", self.REF,
                           allowed=(0, 1))
        return self._oid(result.stdout) if result.returncode == 0 else None

    def _tree(self, repo, paths, budget, depth=0):
        if depth > self.MAX_DEPTH:
            raise ValueError("Project nesting limit exceeded.")
        records = []
        for path in paths:
            budget[0] += 1
            if budget[0] > self.MAX_ENTRIES:
                raise ValueError("Project entry limit exceeded.")
            if path.name.casefold() == ".git" or any(ord(c) < 32 or ord(c) == 127 for c in path.name):
                raise ValueError(f"Unsupported project entry: {path.name!r}")
            meta = path.lstat()
            if stat.S_ISDIR(meta.st_mode):
                oid = self._tree(repo, path.iterdir(), budget, depth + 1)
                mode, kind = "040000", "tree"
            elif stat.S_ISREG(meta.st_mode) and meta.st_nlink == 1:
                if meta.st_size > self.MAX_FILE_BYTES:
                    raise ValueError(f"File too large: {path.name}")
                # O_NOFOLLOW + fstat protect against symlinks/special files at open.
                fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                with os.fdopen(fd, "rb") as file:
                    current = os.fstat(file.fileno())
                    if (not stat.S_ISREG(current.st_mode) or current.st_nlink != 1
                            or (current.st_dev, current.st_ino) != (meta.st_dev, meta.st_ino)):
                        raise ValueError("Project changed while being captured.")
                    limit = min(self.MAX_FILE_BYTES, self.MAX_TOTAL_BYTES - budget[1])
                    content = file.read(limit + 1)
                if len(content) > limit:
                    raise ValueError("Project byte limit exceeded.")
                budget[1] += len(content)
                oid = self._oid(self._git(repo, "hash-object", "-w", "--stdin", data=content).stdout)
                mode, kind = ("100755" if meta.st_mode & stat.S_IXUSR else "100644"), "blob"
            else:
                raise ValueError(f"Unsupported file type or hard link: {path}")
            records.append(f"{mode} {kind} {oid}\t".encode("ascii") + os.fsencode(path.name) + b"\0")
        return self._oid(self._git(repo, "mktree", "-z", data=b"".join(records)).stdout)

    def checkpoint(self, project: str, message: str) -> GitCheckpoint:
        if not isinstance(message, str) or not message.strip() or len(message) > 2000:
            raise ValueError("Invalid checkpoint message.")
        source = self._project(project)
        if not stat.S_ISREG((source / "Cargo.toml").lstat().st_mode):
            raise ValueError("Cargo.toml must be a regular file.")
        repo = self._repo(project, create=True)
        parent = self._head(repo)
        paths = (source / name for name in self.PROJECT_ENTRIES
                 if (source / name).exists() or (source / name).is_symlink())
        tree = self._tree(repo, paths, [0, 0])
        if parent:
            old_tree = self._oid(self._git(repo, "rev-parse", parent + "^{tree}").stdout)
            if tree == old_tree:
                return GitCheckpoint(project, parent, False)
        args = ["commit-tree", tree]
        if parent:
            args += ["-p", parent]
        commit = self._oid(self._git(repo, *args, data=(message + "\n").encode()).stdout)
        # Compare-and-swap: concurrent checkpoints cannot silently overwrite a ref.
        self._git(repo, "update-ref", self.REF, commit, parent or "0" * 40)
        return GitCheckpoint(project, commit, True)

    def history(self, project: str) -> str:
        repo = self._repo(project)
        if self._head(repo) is None:
            return ""
        return self._git(repo, "log", "-n", "30", "--oneline", self.REF).stdout.decode(errors="replace")

    def history_entries(self, project: str, limit: int = 30) -> list[dict]:
        """Return structured commit history for API/UI consumers."""
        if type(limit) is not int or not 1 <= limit <= 200:
            raise ValueError("Invalid history limit.")
        repo = self._repo(project)
        if self._head(repo) is None:
            return []
        raw = self._git(
            repo, "log", "-n", str(limit),
            "--format=%H%x1f%aI%x1f%s%x1e", self.REF
        ).stdout.decode(errors="replace")
        entries = []
        for record in raw.split("\x1e"):
            record = record.strip()
            if not record:
                continue
            parts = record.split("\x1f", 2)
            if len(parts) == 3:
                entries.append({
                    "commit": parts[0],
                    "timestamp": parts[1],
                    "message": parts[2],
                })
        return entries

    def diff(self, project: str, before: str, after: str) -> str:
        for revision in (before, after):
            if not isinstance(revision, str) or not re.fullmatch(r"[0-9a-f]{40}", revision):
                raise ValueError("Use full Git commit IDs.")
        repo = self._repo(project)
        for revision in (before, after):
            self._git(repo, "cat-file", "-e", revision + "^{commit}")
        return self._git(repo, "diff", "--no-ext-diff", "--no-textconv", "--stat",
                         before, after, "--").stdout.decode(errors="replace")

    def unified_diff(self, project: str, before: str, after: str, *, max_bytes: int = 256 * 1024) -> str:
        """Return bounded unified diff text for UI inspection."""
        for revision in (before, after):
            if not isinstance(revision, str) or not re.fullmatch(r"[0-9a-f]{40}", revision):
                raise ValueError("Use full Git commit IDs.")
        repo = self._repo(project)
        for revision in (before, after):
            self._git(repo, "cat-file", "-e", revision + "^{commit}")
        raw = self._git(repo, "diff", "--no-ext-diff", "--no-textconv",
                        before, after, "--").stdout
        if len(raw) > max_bytes:
            return raw[:max_bytes].decode(errors="replace") + "\n... [diff truncated]\n"
        return raw.decode(errors="replace")


    def test_inputs_unchanged(self, project: str, before: str, after: str) -> bool:
        """Compare external tests and build inputs (not inline unit tests)."""
        for revision in (before, after):
            if not isinstance(revision, str) or not re.fullmatch(r"[0-9a-f]{40}", revision):
                raise ValueError("Use full Git commit IDs.")
        repo = self._repo(project)
        for revision in (before, after):
            self._git(repo, "cat-file", "-e", revision + "^{commit}")
        result = self._git(repo, "diff", "--quiet", "--no-ext-diff", "--no-textconv",
                           before, after, "--", "tests", "Cargo.toml", "Cargo.lock",
                           "build.rs", "examples", "benches", allowed=(0, 1))
        return result.returncode == 0

    @staticmethod
    def _exchange_directories(first: Path, second: Path) -> None:
        """Linux atomic directory swap. Fail closed if unavailable."""
        libc = ctypes.CDLL(None, use_errno=True)
        renameat2 = getattr(libc, "renameat2", None)
        if renameat2 is None:
            raise RuntimeError("Atomic restore requires Linux renameat2 support.")
        renameat2.argtypes = [ctypes.c_int, ctypes.c_char_p,
                              ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
        renameat2.restype = ctypes.c_int
        # AT_FDCWD=-100, RENAME_EXCHANGE=2 (Linux).
        if renameat2(-100, os.fsencode(first), -100, os.fsencode(second), 2) != 0:
            code = ctypes.get_errno()
            raise OSError(code, os.strerror(code))

    def _extract_tree(self, repo: Path, commit: str, stage: Path) -> None:
        """Extract raw Git objects without checkout filters or archive hooks."""
        listing = self._git(repo, "ls-tree", "-r", "-t", "-z", commit).stdout
        entries = listing.split(b"\0")[:-1]
        if len(entries) > self.MAX_ENTRIES:
            raise ValueError("Project entry limit exceeded.")
        seen = set()
        total = 0
        for entry in entries:
            header, raw_path = entry.split(b"\t", 1)
            mode, kind, oid = header.decode("ascii").split()
            oid = self._oid(oid.encode("ascii"))
            parts = os.fsdecode(raw_path).split("/")
            if (len(parts) > self.MAX_DEPTH + 1 or
                    parts[0] not in self.PROJECT_ENTRIES or
                    any(p in {"", ".", ".."} or p.casefold() == ".git" or
                        any(ord(c) < 32 or ord(c) == 127 for c in p) for p in parts)):
                raise ValueError("Unsafe or unsupported Git tree path.")
            path = stage.joinpath(*parts)
            if path in seen:
                raise ValueError("Duplicate Git tree path.")
            seen.add(path)
            if (mode, kind) == ("040000", "tree"):
                path.mkdir(mode=0o700)
                continue
            if kind != "blob" or mode not in {"100644", "100755"}:
                raise ValueError("Unsupported Git object type or mode.")
            size = int(self._git(repo, "cat-file", "-s", oid).stdout)
            if size < 0 or size > self.MAX_FILE_BYTES or total + size > self.MAX_TOTAL_BYTES:
                raise ValueError("Restored project exceeds byte limits.")
            data = self._git(repo, "cat-file", "blob", oid).stdout
            if len(data) != size:
                raise RuntimeError("Git blob size mismatch.")
            with path.open("xb") as file:
                file.write(data)
                file.flush()
                os.fsync(file.fileno())
            path.chmod(0o700 if mode == "100755" else 0o600)
            total += size
        if not (stage / "Cargo.toml").is_file():
            raise ValueError("Restored project has no Cargo.toml.")

    def restore(self, project: str, commit: str) -> GitRestoreResult:
        """Restore a recorded crate; caller must stop all agents/containers.

        Only checkpointed entries are restored. The entire previous directory
        is retained at backup_path (including untracked files). Git HEAD is
        not rewound: save a new checkpoint to record the restored tree.
        """
        if not isinstance(commit, str) or not re.fullmatch(r"[0-9a-f]{40}", commit):
            raise ValueError("Use a full Git commit ID.")
        source = self._project(project)
        repo = self._repo(project)
        if self._git(repo, "cat-file", "-t", commit).stdout.strip() != b"commit":
            raise ValueError("Expected a Git commit.")
        # Only accept a recorded version in this project's main history.
        if self._head(repo) is None or self._git(
                repo, "merge-base", "--is-ancestor", commit, self.REF,
                allowed=(0, 1)).returncode != 0:
            raise ValueError("Commit is not in this project's recorded history.")
        if source.is_mount():
            raise ValueError("Cannot exchange a project mountpoint.")
        # Stage on the same filesystem as the project. Its name becomes the
        # backup path after the atomic exchange; it is never auto-deleted.
        stage = Path(tempfile.mkdtemp(prefix=f".rollback-{project}-", dir=self.workspace))
        exchanged = False
        try:
            self._extract_tree(repo, commit, stage)
            previous = self.checkpoint(project, f"Before restore of {commit}")
            # Recheck mount and source before the swap; no concurrent writers allowed.
            self._project(project)
            if source.is_mount():
                raise ValueError("Cannot exchange a project mountpoint.")
            # Do not delete the staging directory after an attempted exchange
            # if interrupted: it could already hold the original project.
            exchanged = True
            self._exchange_directories(source, stage)
        finally:
            if not exchanged:
                shutil.rmtree(stage)
        return GitRestoreResult(project, commit, previous.commit, stage)
