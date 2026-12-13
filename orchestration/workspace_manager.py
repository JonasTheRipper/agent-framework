import re
import shutil
import stat
import tempfile

from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4


@dataclass(frozen=True)
class WorkspaceSnapshot:
    source_project: str
    project: str
    path: Path


class WorkspaceManager:

    PROJECT_PATTERN = r"[a-zA-Z][a-zA-Z0-9_-]{0,63}"
    PROJECT_ENTRIES = (
        "Cargo.toml", "Cargo.lock", "src", "tests",
        "examples", "benches", "build.rs",
    )

    def __init__(self, developer_workspace, testing_workspace):
        self.developer_workspace = Path(developer_workspace).resolve(strict=True)
        self.testing_workspace = Path(testing_workspace).resolve(strict=True)
        self._validate_workspaces()

    def _validate_workspaces(self):
        source = self.developer_workspace
        target = self.testing_workspace

        for root in (source, target):
            if not root.is_dir() or not root.is_mount():
                raise ValueError(f"Workspace is not mounted: {root}")

        if source.is_relative_to(target) or target.is_relative_to(source):
            raise ValueError("Workspaces must be separate.")

    def _project_directory(self, root, project):
        if not re.fullmatch(self.PROJECT_PATTERN, project):
            raise ValueError("Invalid project name.")

        path = root / project
        if not stat.S_ISDIR(path.lstat().st_mode):
            raise ValueError(f"Not a regular project directory: {path}")
        return path

    def _copy_entry(self, source, target):
        mode = source.lstat().st_mode

        if stat.S_ISDIR(mode):
            target.mkdir()
            for entry in source.iterdir():
                self._copy_entry(entry, target / entry.name)
        elif stat.S_ISREG(mode):
            shutil.copyfile(source, target)
        else:
            raise ValueError(f"Unsupported file type: {source}")

    def create_snapshot(self, project: str, previous_review: str | None = None) -> WorkspaceSnapshot:
        self._validate_workspaces()
        source = self._project_directory(self.developer_workspace, project)

        if not stat.S_ISREG((source / "Cargo.toml").lstat().st_mode):
            raise ValueError("Cargo.toml must be a regular file.")

        name = f"{project[:40]}_review_{uuid4().hex[:12]}"
        destination = self.testing_workspace / name
        staging = Path(tempfile.mkdtemp(prefix=".snapshot-", dir=self.testing_workspace))

        try:
            for entry in self.PROJECT_ENTRIES:
                item = source / entry
                if item.exists() or item.is_symlink():
                    self._copy_entry(item, staging / entry)

            if previous_review is not None:
                review = self._project_directory(self.testing_workspace, previous_review)
                review_tests = review / "tests"
                if not stat.S_ISDIR(review_tests.lstat().st_mode):
                    raise ValueError("Invalid review tests directory.")

                independent = review_tests / "independent_tests.rs"
                if not stat.S_ISREG(independent.lstat().st_mode):
                    raise ValueError("Independent tests must be a regular file.")

                tests = staging / "tests"
                tests.mkdir(exist_ok=True)
                target = tests / independent.name
                if target.exists() or target.is_symlink():
                    raise FileExistsError(f"Test conflict: {target.name}")
                self._copy_entry(independent, target)

            if destination.exists() or destination.is_symlink():
                raise FileExistsError(destination)
            staging.rename(destination)

        finally:
            if staging.exists():
                shutil.rmtree(staging)

        return WorkspaceSnapshot(project, name, destination)
