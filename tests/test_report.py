"""Unit and integration tests for structured test reports.

Run from the agent-framework root:
    python -m pytest -v tests/test_report.py

No llama.cpp server or Podman container is required.
"""

import json
from dataclasses import FrozenInstanceError

import pytest
from jsonschema import ValidationError

from agents.testing_agent import TestingAgent as QAAgent
from backends.abstract_backend import ModelResponse
from reports.test_report import CargoTestRun, Finding, TestReport as Report
from sandboxes.abstract_sandbox import ExecutionResult
from tools.tool import Tool
from tools.tool_registry import ToolRegistry


def cargo_output(passed, failed=0, ignored=0):
    status = "FAILED" if failed else "ok"
    return (
        f"test result: {status}. {passed} passed; {failed} failed; "
        f"{ignored} ignored; 0 measured; 0 filtered out; finished in 0.00s\n"
    )


def make_result(stdout="", stderr="", returncode=0, **flags):
    return {
        "stdout": stdout,
        "stderr": stderr,
        "returncode": returncode,
        "timed_out": False,
        "output_limit_exceeded": False,
        **flags,
    }


def finding_data(**changes):
    return {
        "title": "Iterator allocation",
        "severity": "medium",
        "category": "implementation_defect",
        "description": "The iterator collects into a Vec.",
        "evidence": "rev().collect::<Vec<_>>()",
        "recommendation": "Review the reversed iterator type.",
        "verified": True,
        **changes,
    }


# 1. Cargo output parsing


def test_successful_run():
    run = CargoTestRun.from_result(make_result(cargo_output(20)))
    assert run.status == "passed"
    assert (run.passed, run.failed, run.ignored) == (20, 0, 0)
    assert run.returncode == 0
    assert run.error_output == ""


def test_failed_run():
    run = CargoTestRun.from_result(
        make_result(cargo_output(19, 1), "error: test failed", 101)
    )
    assert run.status == "failed"
    assert (run.passed, run.failed) == (19, 1)
    assert run.returncode == 101
    assert "error: test failed" in run.error_output


def test_multiple_test_suites():
    output = cargo_output(20) + cargo_output(12, 2, 1)
    run = CargoTestRun.from_result(make_result(output, returncode=101))
    assert (run.passed, run.failed, run.ignored) == (32, 2, 1)
    assert run.status == "failed"


def test_unit_integration_and_doc_tests():
    output = cargo_output(20) + cargo_output(14) + cargo_output(0)
    run = CargoTestRun.from_result(make_result(output))
    assert run.passed == 34
    assert run.failed == 0
    assert run.status == "passed"


def test_compiler_error():
    run = CargoTestRun.from_result(
        make_result(stderr="error[E0308]: mismatched types", returncode=101)
    )
    assert run.status == "failed"
    assert run.passed is None
    assert run.failed is None
    assert "E0308" in run.error_output


def test_timeout():
    run = CargoTestRun.from_result(make_result(returncode=124, timed_out=True))
    assert run.status == "inconclusive"
    assert run.timed_out is True


def test_output_limit_exceeded():
    run = CargoTestRun.from_result(
        make_result(cargo_output(20), returncode=125, output_limit_exceeded=True)
    )
    assert run.status == "inconclusive"
    assert run.output_limit_exceeded is True


def test_missing_returncode():
    run = CargoTestRun.from_result({"stdout": cargo_output(20)})
    assert run.status == "inconclusive"
    assert run.returncode is None


@pytest.mark.parametrize("output", [cargo_output(0), cargo_output(0, ignored=5), ""])
def test_no_executed_tests(output):
    run = CargoTestRun.from_result(make_result(output))
    assert run.status == "inconclusive"


def test_inconsistent_exit_code_is_not_passed():
    run = CargoTestRun.from_result(make_result(cargo_output(19, 1)))
    assert run.status != "passed"


def test_error_output_is_bounded():
    run = CargoTestRun.from_result(
        make_result(stderr="x" * 10000 + "FINAL ERROR", returncode=101)
    )
    assert len(run.error_output) <= 4000
    assert run.error_output.endswith("FINAL ERROR")


# 2. Finding and TestReport dataclasses


def test_finding_is_immutable():
    finding = Finding(**finding_data())
    with pytest.raises(FrozenInstanceError):
        finding.severity = "high"


def test_report_without_runs():
    report = Report(project="generic_stack", summary="No tests", test_runs=(), findings=())
    assert report.status == "inconclusive"
    assert report.latest_run is None
    assert report.verified_findings == ()


def test_report_uses_latest_run():
    first = CargoTestRun.from_result(make_result(cargo_output(20)))
    last = CargoTestRun.from_result(make_result(cargo_output(32, 2), returncode=101))
    report = Report(project="generic_stack", summary="Failure", test_runs=(first, last), findings=())
    assert report.status == "failed"
    assert report.latest_run == last
    assert report.test_runs == (first, last)


def test_report_recovery_after_failure():
    first = CargoTestRun.from_result(make_result(returncode=101))
    last = CargoTestRun.from_result(make_result(cargo_output(34)))
    report = Report(project="generic_stack", summary="Recovered", test_runs=(first, last), findings=())
    assert report.status == "passed"
    assert report.latest_run.passed == 34
    assert report.test_runs[0].status == "failed"


def test_verified_findings_filter():
    verified = Finding(**finding_data())
    unverified = Finding(**finding_data(title="Possible issue", verified=False))
    report = Report(project="generic_stack", summary="Review", test_runs=(), findings=(verified, unverified))
    assert report.verified_findings == (verified,)
    assert len(report.findings) == 2


def test_passing_report_can_contain_findings():
    run = CargoTestRun.from_result(make_result(cargo_output(34)))
    report = Report(project="generic_stack", summary="Review", test_runs=(run,), findings=(Finding(**finding_data()),))
    assert report.status == "passed"
    assert len(report.verified_findings) == 1


def test_report_json_serialization():
    run = CargoTestRun.from_result(make_result(cargo_output(34)))
    report = Report(project="generic_stack", summary="Überprüfung", test_runs=(run,), findings=(Finding(**finding_data()),))
    data = json.loads(json.dumps(report.to_dict(), ensure_ascii=False))
    assert data["project"] == "generic_stack"
    assert data["summary"] == "Überprüfung"
    assert data["status"] == "passed"
    assert data["test_runs"][0]["passed"] == 34
    assert data["findings"][0]["severity"] == "medium"
    assert data["findings"][0]["category"] == "implementation_defect"
    assert data["findings"][0]["verified"] is True


# 3. TestingAgent with a deterministic fake model and fake Cargo tool


class FakeBackend:
    def __init__(self, responses):
        self.responses = iter(responses)

    def generate(self, messages, tools=None):
        return next(self.responses)


def model_response(*calls, content=""):
    message = {"role": "assistant", "content": content}
    if calls:
        message["tool_calls"] = list(calls)
    return ModelResponse(
        message=message,
        finish_reason="tool_calls" if calls else "stop",
        usage={"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
        timings={},
    )


def tool_call(call_id, name, arguments):
    return {
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(arguments)},
    }


def cargo_call(call_id, project="generic_stack"):
    return tool_call(call_id, "cargo_test", {"project": project})


def submission(call_id="report", **changes):
    arguments = {"project": "generic_stack", "summary": "Independent review", "findings": [finding_data()], **changes}
    return tool_call(call_id, "submit_test_report", arguments)


def make_agent(responses=(), cargo_results=()):
    results = iter(cargo_results)
    registry = ToolRegistry()

    def fake_cargo_test(project):
        return ExecutionResult(**next(results))

    registry.register(Tool(
        name="cargo_test",
        description="Simulated Cargo test execution",
        parameters={"type": "object", "properties": {"project": {"type": "string"}}, "required": ["project"], "additionalProperties": False},
        handler=fake_cargo_test,
    ))
    agent = QAAgent(
        backend=FakeBackend(responses),
        tool_registry=registry,
        config={"system_prompt": "Test software.", "max_iterations": 20, "max_tool_calls": 40, "max_total_tokens": 10000, "max_completion_tokens": 10000, "require_approval": False},
    )
    return agent, registry


def test_report_tool_is_registered():
    _, registry = make_agent()
    names = {schema["function"]["name"] for schema in registry.get_schemas()}
    assert "submit_test_report" in names


@pytest.mark.parametrize("changes", [
    {"severity": "invalid"},
    {"category": "invalid"},
    {"verified": "true"},
])
def test_report_tool_rejects_invalid_finding(changes):
    _, registry = make_agent()
    with pytest.raises(ValidationError):
        registry.execute("submit_test_report", {"project": "generic_stack", "summary": "Review", "findings": [finding_data(**changes)]})


def test_report_tool_rejects_model_supplied_test_counts():
    _, registry = make_agent()
    with pytest.raises(ValidationError):
        registry.execute("submit_test_report", {"project": "generic_stack", "summary": "Review", "findings": [], "passed": 999})


def test_agent_returns_real_test_report():
    agent, _ = make_agent(
        responses=[model_response(cargo_call("test1")), model_response(submission()), model_response(content="Report submitted.")],
        cargo_results=[make_result(cargo_output(20) + cargo_output(12, 2), returncode=101)],
    )
    report = agent.run_report("Review generic_stack")
    assert isinstance(report, Report)
    assert report.project == "generic_stack"
    assert report.status == "failed"
    assert report.latest_run.passed == 32
    assert report.latest_run.failed == 2
    assert len(report.verified_findings) == 1


def test_agent_collects_runs_for_requested_report_project_only():
    agent, _ = make_agent(
        responses=[model_response(cargo_call("other", "other_project"), cargo_call("baseline")), model_response(cargo_call("final")), model_response(submission()), model_response(content="Done")],
        cargo_results=[make_result(cargo_output(99)), make_result(cargo_output(20)), make_result(cargo_output(34))],
    )
    report = agent.run_report("Review generic_stack")
    assert [run.passed for run in report.test_runs] == [20, 34]
    assert report.status == "passed"


def test_agent_submission_without_cargo_tests_is_inconclusive():
    agent, _ = make_agent(responses=[model_response(submission(findings=[])), model_response(content="Done")])
    report = agent.run_report("Review generic_stack")
    assert report.status == "inconclusive"
    assert report.test_runs == ()
    assert report.findings == ()


def test_agent_rejects_missing_submission():
    agent, _ = make_agent(responses=[model_response(content="All tests passed, trust me.")])
    with pytest.raises(RuntimeError, match="did not submit a report"):
        agent.run_report("Review generic_stack")


def test_agent_rejects_tools_after_submission():
    agent, _ = make_agent(
        responses=[model_response(submission()), model_response(cargo_call("late")), model_response(content="Done")],
        cargo_results=[make_result(cargo_output(20))],
    )
    with pytest.raises(RuntimeError, match="final, separate tool call"):
        agent.run_report("Review generic_stack")


def test_agent_rejects_submission_in_same_batch_as_cargo():
    agent, _ = make_agent(
        responses=[model_response(cargo_call("test"), submission()), model_response(content="Done")],
        cargo_results=[make_result(cargo_output(20))],
    )
    with pytest.raises(RuntimeError, match="final, separate tool call"):
        agent.run_report("Review generic_stack")


def test_agent_does_not_reuse_previous_submission():
    agent, _ = make_agent(responses=[model_response(submission()), model_response(content="Done"), model_response(content="No new report")])
    assert isinstance(agent.run_report("First task"), Report)
    with pytest.raises(RuntimeError, match="did not submit a report"):
        agent.run_report("Second task")


def test_report_tool_requires_category():
    _, registry = make_agent()
    finding = finding_data()
    del finding["category"]
    with pytest.raises(ValidationError):
        registry.execute("submit_test_report", {"project": "generic_stack", "summary": "Review", "findings": [finding]})
