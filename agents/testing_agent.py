
import json

from .tool_agent import ToolAgent

from reports.test_report import (
    Finding,
    CargoTestRun,
    TestReport
)

from tools.report_tools import create_report_tool


class TestingAgent(ToolAgent):

    def __init__(
        self,
        backend,
        tool_registry,
        config,
        **kwargs,
    ):

        super().__init__(
            backend=backend,
            tool_registry=tool_registry,
            config=config,
            **kwargs,
        )

        self._submission = None

        self.tool_registry.register(
            create_report_tool(self._submit_report)
        )

    def _submit_report(
        self,
        project: str,
        summary: str,
        findings: list[dict]
    ) -> dict:

        self._submission = {
            "project": project,
            "summary": summary,
            "findings": tuple(
                Finding(**finding)
                for finding in findings
            )
        }

        return {
            "accepted": True
        }

    def _collect_test_runs(
        self,
        project: str
    ) -> tuple[CargoTestRun, ...]:

        calls = {}
        runs = []

        for message in self.messages:

            if message["role"] == "assistant":

                for call in message.get("tool_calls") or []:

                    calls[call["id"]] = call["function"]

            elif message["role"] == "tool":

                call = calls.get(
                    message["tool_call_id"]
                )

                if not call:
                    continue

                if call["name"] != "cargo_test":
                    continue

                arguments = json.loads(
                    call["arguments"]
                )

                if arguments.get("project") != project:
                    continue

                result = json.loads(
                    message["content"]
                )

                runs.append(
                    CargoTestRun.from_result(result)
                )

        return tuple(runs)

    def run_report(self, task: str) -> TestReport:

        self._submission = None

        super().run(task)

        if self._submission is None:
            raise RuntimeError(
                "TestingAgent did not submit a report."
            )

        assistant_calls = [
            message["tool_calls"]
            for message in self.messages
            if (
                message["role"] == "assistant"
                and message.get("tool_calls")
            )
        ]

        if (
            not assistant_calls
            or len(assistant_calls[-1]) != 1
            or assistant_calls[-1][0]["function"]["name"]
            != "submit_test_report"
        ):
            raise RuntimeError(
                "The report must be submitted "
                "in the final, separate tool call."
            )

        project = self._submission["project"]

        test_runs = self._collect_test_runs(project)

        return TestReport(
            project=project,
            summary=self._submission["summary"],
            findings=self._submission["findings"],
            test_runs=test_runs
        )
