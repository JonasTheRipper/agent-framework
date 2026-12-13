"""Deterministic tests; no model, containers or real workspace required."""
from types import SimpleNamespace

from orchestration.supervisor import Supervisor


class FakeManager:
    def __init__(self):
        self.calls = []

    def create_snapshot(self, project, previous_review=None):
        self.calls.append((project, previous_review))
        return SimpleNamespace(project=f"{project}_review_{len(self.calls)}")


class FakeDeveloper:
    def __init__(self):
        self.tasks = []

    def run(self, task):
        self.tasks.append(task)
        return "Repair attempted"


class FakeTester:
    def __init__(self, reports):
        self.reports = iter(reports)
        self.tasks = []

    def run_report(self, task):
        self.tasks.append(task)
        return next(self.reports)


def report(number, status="passed", passed=34, ignored=0, findings=None,
           project=None):
    if findings is None:
        findings = [SimpleNamespace(verified=True, severity="medium", category="implementation_defect")] if status == "failed" else []
    return SimpleNamespace(
        project=project or f"generic_stack_review_{number}",
        status=status,
        latest_run=SimpleNamespace(passed=passed, failed=int(status == "failed"),
                                   ignored=ignored, returncode=101 if status == "failed" else 0),
        findings=findings,
        to_dict=lambda: {"status": status, "summary": "Iterator allocation"},
    )


def execute(reports, max_repairs=2):
    dev, tester, manager = FakeDeveloper(), FakeTester(reports), FakeManager()
    supervisor = Supervisor(dev, tester, manager, max_repairs=max_repairs, min_tests=34)
    result = supervisor.run("generic_stack", "original_review", "Fix allocation")
    return result, dev, tester, manager


def test_first_review_passes():
    result, dev, _, manager = execute([report(1)])
    assert result.status == "passed"
    assert result.repairs == 0 and not dev.tasks
    assert len(manager.calls) == 1


def test_repair_then_pass():
    result, dev, tester, manager = execute([report(1, "failed", 33), report(2)])
    assert result.status == "passed"
    assert result.repairs == 1 and len(result.rounds) == 2
    assert "Iterator allocation" in dev.tasks[0]
    assert "generic_stack_review_2" in tester.tasks[1]
    assert manager.calls == [("generic_stack", "original_review")] * 2


def test_repair_limit():
    result, dev, _, _ = execute([report(1, "failed"), report(2, "failed")], max_repairs=1)
    assert result.status == "repair_limit" and len(dev.tasks) == 1


def test_inconclusive_stops():
    result, dev, _, _ = execute([report(1, "inconclusive")])
    assert result.status == "inconclusive" and not dev.tasks


def test_wrong_project_stops():
    result, dev, _, _ = execute([report(1, project="other")])
    assert result.status == "inconclusive" and not dev.tasks


def test_too_few_tests_stops():
    result, dev, _, _ = execute([report(1, passed=20)])
    assert result.status == "inconclusive" and not dev.tasks


def test_ignored_tests_stop():
    result, _, _, _ = execute([report(1, ignored=1)])
    assert result.status == "inconclusive"


def test_severe_finding_stops():
    result, dev, _, _ = execute([report(1, findings=[SimpleNamespace(verified=True, severity="high")])])
    assert result.status == "needs_review" and not dev.tasks


def test_unverified_failure_stops():
    result, dev, _, _ = execute([report(1, "failed", findings=[])])
    assert result.status == "needs_review" and not dev.tasks



def test_unknown_category_does_not_dispatch():
    finding = SimpleNamespace(verified=True, severity="medium", category="unknown")
    result, dev, _, _ = execute([report(1, "failed", findings=[finding])])
    assert result.status == "needs_review" and not dev.tasks


def test_mixed_categories_do_not_dispatch():
    findings = [SimpleNamespace(verified=True, severity="medium", category=category)
                for category in ("implementation_defect", "test_defect")]
    result, dev, _, _ = execute([report(1, "failed", findings=findings)])
    assert result.status == "needs_review" and not dev.tasks


def test_repair_agent_unavailable():
    finding = SimpleNamespace(verified=True, severity="medium", category="test_defect")
    result, dev, _, _ = execute([report(1, "failed", findings=[finding])])
    assert result.status == "needs_review" and not dev.tasks


import pytest
from pathlib import Path
from orchestration.workspace_manager import WorkspaceManager


@pytest.fixture
def real_manager(tmp_path, monkeypatch):
    dev = tmp_path / "dev"
    test = tmp_path / "test"
    dev.mkdir()
    test.mkdir()
    monkeypatch.setattr(Path, "is_mount", lambda self: self in (dev, test))
    source = dev / "generic_stack"
    (source / "src").mkdir(parents=True)
    (source / "Cargo.toml").write_text('[package]\nname="generic_stack"\nversion="0.1.0"')
    (source / "src/lib.rs").write_text("original source")
    (test / "original_review/tests").mkdir(parents=True)
    (test / "original_review/tests/independent_tests.rs").write_text("old test")
    return WorkspaceManager(dev, test)


class RealSnapshotTester:
    def __init__(self, manager):
        self.manager = manager
        self.tasks = []

    def run_report(self, task):
        self.tasks.append(task)
        project = task.split("directory ", 1)[1].split(". ", 1)[0]
        folder = self.manager.testing_workspace / project
        assert (folder / "src/lib.rs").read_text() == "original source"
        text = (folder / "tests/independent_tests.rs").read_text()
        failed = text != "corrected test"
        finding = SimpleNamespace(verified=True, severity="medium", category="test_defect")
        optional = SimpleNamespace(verified=True, severity="low", category="documentation_defect")
        return report(0, "failed" if failed else "passed", 33 if failed else 34,
                      findings=[finding, optional] if failed else [], project=project)


def test_automatic_test_repair_and_fresh_review(real_manager):
    dev = FakeDeveloper()
    tester = RealSnapshotTester(real_manager)
    def repair(snapshot, task):
        assert snapshot.project in task
        (snapshot.path / "tests/independent_tests.rs").write_text("corrected test")
        # Even if code changes inside the candidate, it is not carried forward.
        (snapshot.path / "src/lib.rs").write_text("candidate-only change")
    result = Supervisor(dev, tester, real_manager, min_tests=34, test_repairer=repair).run(
        "generic_stack", "original_review", "Verify")
    assert result.status == "passed"
    assert result.test_repairs == result.repairs == 1
    assert len(result.rounds) == 2 and not dev.tasks
    assert result.test_candidate != result.rounds[-1].snapshot.project
    assert (real_manager.testing_workspace / "original_review/tests/independent_tests.rs").read_text() == "old test"
    assert (result.rounds[-1].snapshot.path / "tests/independent_tests.rs").read_text() == "corrected test"


def test_no_change_stops_test_repair(real_manager):
    dev = FakeDeveloper()
    tester = RealSnapshotTester(real_manager)
    result = Supervisor(dev, tester, real_manager, min_tests=34,
                        test_repairer=lambda snapshot, task: None).run(
        "generic_stack", "original_review", "Verify")
    assert result.status == "needs_review" and "no change" in result.reason
    assert result.repairs == 1 and len(tester.tasks) == 1 and not dev.tasks


def test_test_repair_budget_zero(real_manager):
    dev = FakeDeveloper()
    tester = RealSnapshotTester(real_manager)
    def repair(snapshot, task):
        pytest.fail("Repair should not run")
    result = Supervisor(dev, tester, real_manager, max_repairs=0,
                        test_repairer=repair).run("generic_stack", "original_review", "Verify")
    assert result.status == "repair_limit" and result.repairs == 0


def test_test_repair_error_stops(real_manager):
    def repair(snapshot, task):
        raise RuntimeError("Token budget reached.")
    result = Supervisor(FakeDeveloper(), RealSnapshotTester(real_manager), real_manager,
                        test_repairer=repair).run("generic_stack", "original_review", "Verify")
    assert result.status == "needs_review" and "Token budget" in result.reason


def test_repaired_test_must_still_pass(real_manager):
    def repair(snapshot, task):
        (snapshot.path / "tests/independent_tests.rs").write_text("still failing test")
    result = Supervisor(FakeDeveloper(), RealSnapshotTester(real_manager), real_manager,
                        max_repairs=1, test_repairer=repair).run("generic_stack", "original_review", "Verify")
    assert result.status == "repair_limit" and result.test_repairs == 1


def test_repair_tool_path_and_project_constraints():
    from dataclasses import dataclass
    from jsonschema import validate, ValidationError
    from orchestration.test_repair import register_repair_tools
    @dataclass(frozen=True)
    class MockTool:
        name: str
        parameters: dict
        handler: object
    class Registry:
        def __init__(self): self.tools = {}
        def register(self, tool): self.tools[tool.name] = tool
    def tool(name, argument):
        return MockTool(name, {"type": "object", "properties": {argument: {"type": "string"}}}, lambda **kw: kw)
    registry = Registry()
    register_repair_tools(registry, [tool("cargo_test", "project"), tool("cargo_run", "project")],
                          [tool("edit_file", "path"), tool("write_file", "path"), tool("read_file", "path")], "candidate")
    assert set(registry.tools) == {"cargo_test", "edit_file", "read_file"}
    edit = registry.tools["edit_file"]
    path = "candidate/tests/independent_tests.rs"
    validate({"path": path}, edit.parameters)
    assert edit.handler(path=path) == {"path": path}
    with pytest.raises(ValidationError):
        validate({"path": "candidate/src/lib.rs"}, edit.parameters)
    with pytest.raises(ValueError):
        edit.handler(path="candidate/src/lib.rs")
    with pytest.raises(ValidationError):
        validate({"project": "other"}, registry.tools["cargo_test"].parameters)
