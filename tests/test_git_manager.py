import os
from pathlib import Path
import shutil
import subprocess

import pytest
from orchestration.git_manager import GitManager

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="Git is required")


@pytest.fixture
def project(tmp_path, monkeypatch):
    dev, testing = tmp_path / "dev", tmp_path / "testing"
    dev.mkdir()
    testing.mkdir()
    original = Path.is_mount
    monkeypatch.setattr(Path, "is_mount", lambda p: p in (dev, testing) or original(p))
    crate = dev / "example"
    (crate / "src").mkdir(parents=True)
    (crate / "Cargo.toml").write_text('[package]\nname="example"\nversion="0.1.0"\n')
    (crate / "src/lib.rs").write_text('pub fn number() -> u32 { 1 }\n')
    manager = GitManager(dev, tmp_path / "versions", testing_workspace=testing)
    return manager, crate


def test_first_checkpoint(project):
    manager, crate = project
    result = manager.checkpoint("example", "initial")
    assert result.changed and len(result.commit) == 40
    assert "initial" in manager.history("example")
    assert not (crate / ".git").exists()


def test_unchanged_checkpoint(project):
    manager, _ = project
    first = manager.checkpoint("example", "initial")
    second = manager.checkpoint("example", "unchanged")
    assert not second.changed and first.commit == second.commit
    assert len(manager.history("example").splitlines()) == 1


def test_modified_source_diff(project):
    manager, crate = project
    first = manager.checkpoint("example", "initial")
    (crate / "src/lib.rs").write_text('pub fn number() -> u32 { 2 }\n')
    second = manager.checkpoint("example", "changed")
    assert second.changed and second.commit != first.commit
    assert "src/lib.rs" in manager.diff("example", first.commit, second.commit)
    assert len(manager.history("example").splitlines()) == 2


def test_excluded_entries(project):
    manager, crate = project
    first = manager.checkpoint("example", "initial")
    for name in ("target", ".git", ".cargo"):
        (crate / name).mkdir()
        (crate / name / "ignored").write_text("ignored")
    assert not manager.checkpoint("example", "ignored").changed
    assert manager.checkpoint("example", "same").commit == first.commit


def test_git_attributes_do_not_modify_bytes(project):
    manager, crate = project
    (crate / "src/.gitattributes").write_text("*.rs text eol=lf\n")
    data = b"line one\r\nline two\r\n"
    (crate / "src/lib.rs").write_bytes(data)
    result = manager.checkpoint("example", "raw bytes")
    repo = manager.root / "example.git"
    stored = subprocess.check_output(["git", "--git-dir", str(repo), "show", result.commit + ":src/lib.rs"])
    assert stored == data


def test_symlink_rejected(project):
    manager, crate = project
    initial = manager.checkpoint("example", "initial")
    (crate / "src/link").symlink_to(crate / "Cargo.toml")
    with pytest.raises(ValueError):
        manager.checkpoint("example", "bad")
    assert initial.commit.startswith(manager.history("example").split()[0])


def test_hardlink_rejected(project):
    manager, crate = project
    os.link(crate / "Cargo.toml", crate / "src/link")
    with pytest.raises(ValueError):
        manager.checkpoint("example", "bad")


def test_special_file_rejected(project):
    manager, crate = project
    os.mkfifo(crate / "src/pipe")
    with pytest.raises(ValueError):
        manager.checkpoint("example", "bad")


def test_invalid_names(project):
    manager, _ = project
    with pytest.raises(ValueError):
        manager.checkpoint("../example", "bad")
    with pytest.raises(ValueError):
        manager.diff("example", "--help", "a" * 40)


def test_storage_inside_workspace_rejected(project):
    manager, _ = project
    with pytest.raises(ValueError):
        GitManager(manager.workspace, manager.workspace / "versions",
                   testing_workspace=manager.testing_workspace)
    with pytest.raises(ValueError):
        GitManager(manager.workspace, manager.testing_workspace / "versions",
                   testing_workspace=manager.testing_workspace)


def test_oversized_file_rejected(project, monkeypatch):
    manager, crate = project
    monkeypatch.setattr(manager, "MAX_FILE_BYTES", 100)
    (crate / "src/lib.rs").write_bytes(b"x" * 101)
    with pytest.raises(ValueError):
        manager.checkpoint("example", "too large")


def test_nested_git_rejected(project):
    manager, crate = project
    (crate / "src/.git").mkdir()
    with pytest.raises(ValueError):
        manager.checkpoint("example", "nested git")


def test_restore_previous_version_and_backup(project):
    manager, crate = project
    first = manager.checkpoint("example", "initial")
    old = (crate / "src/lib.rs").read_bytes()
    (crate / "src/lib.rs").write_bytes(b"new\n")
    (crate / "tests").mkdir()
    (crate / "tests/new.rs").write_bytes(b"new test\n")
    (crate / "target").mkdir()
    (crate / "target/cache").write_bytes(b"cache")
    result = manager.restore("example", first.commit)
    assert result.restored_commit == first.commit
    assert result.previous_commit != first.commit
    assert (crate / "src/lib.rs").read_bytes() == old
    assert not (crate / "tests").exists()
    assert not (crate / "target").exists()
    assert (result.backup_path / "src/lib.rs").read_bytes() == b"new\n"
    assert (result.backup_path / "target/cache").read_bytes() == b"cache"
    assert (result.backup_path / "tests/new.rs").is_file()
    assert len(manager.history("example").splitlines()) == 2
    new = manager.checkpoint("example", "record restored state")
    assert new.changed and new.commit != first.commit
    assert manager.diff("example", first.commit, new.commit) == ""


def test_restore_preserves_raw_bytes_and_executable_bit(project):
    manager, crate = project
    path = crate / "src/lib.rs"
    path.write_bytes(b"abc\r\n")
    path.chmod(0o755)
    initial = manager.checkpoint("example", "initial")
    path.write_bytes(b"changed")
    path.chmod(0o644)
    manager.restore("example", initial.commit)
    assert path.read_bytes() == b"abc\r\n"
    assert path.stat().st_mode & 0o100


def test_restore_rejects_invalid_revision(project):
    manager, crate = project
    manager.checkpoint("example", "initial")
    for invalid in ("HEAD", "../example", "--help", "a" * 40):
        with pytest.raises((ValueError, RuntimeError)):
            manager.restore("example", invalid)
    assert (crate / "src/lib.rs").is_file()
    assert not list(crate.parent.glob(".rollback-*"))


def test_restore_rejects_unrecorded_commit(project):
    manager, crate = project
    first = manager.checkpoint("example", "initial")
    repo = manager.root / "example.git"
    tree = manager._git(repo, "rev-parse", first.commit + "^{tree}").stdout.decode().strip()
    unrelated = manager._git(repo, "commit-tree", tree, data=b"unrecorded\n").stdout.decode().strip()
    with pytest.raises(ValueError, match="recorded history"):
        manager.restore("example", unrelated)
    assert (crate / "src/lib.rs").is_file()


def test_restore_failure_before_exchange_leaves_original(project, monkeypatch):
    manager, crate = project
    first = manager.checkpoint("example", "initial")
    (crate / "src/lib.rs").write_bytes(b"current")
    def fail(*args):
        raise OSError("simulated extraction failure")
    monkeypatch.setattr(manager, "_extract_tree", fail)
    with pytest.raises(OSError):
        manager.restore("example", first.commit)
    assert (crate / "src/lib.rs").read_bytes() == b"current"
    assert not list(crate.parent.glob(".rollback-*"))


def test_restore_exchange_failure_does_not_remove_current(project, monkeypatch):
    manager, crate = project
    first = manager.checkpoint("example", "initial")
    (crate / "src/lib.rs").write_bytes(b"current")
    def fail(*args):
        raise OSError("simulated exchange failure")
    monkeypatch.setattr(manager, "_exchange_directories", fail)
    with pytest.raises(OSError):
        manager.restore("example", first.commit)
    assert (crate / "src/lib.rs").read_bytes() == b"current"
    assert len(list(crate.parent.glob(".rollback-*"))) == 1
    assert len(manager.history("example").splitlines()) == 2


def test_restore_rejects_current_symlink_before_swap(project):
    manager, crate = project
    first = manager.checkpoint("example", "initial")
    (crate / "src/link").symlink_to(crate / "Cargo.toml")
    with pytest.raises(ValueError):
        manager.restore("example", first.commit)
    assert (crate / "src/link").is_symlink()
    assert not list(crate.parent.glob(".rollback-*"))
