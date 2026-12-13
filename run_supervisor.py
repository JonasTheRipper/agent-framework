import argparse
import json

import yaml

from agents.developer_agent import DeveloperAgent
from agents.testing_agent import TestingAgent
from agents.tool_agent import ToolAgent
from backends.qwen_backend import QwenBackend
from orchestration.supervisor import Supervisor
from orchestration.checkpoint_manager import CheckpointManager
from orchestration.test_repair import register_repair_tools
from orchestration.workspace_manager import WorkspaceManager
from sandboxes.python_sandbox import PythonSandbox
from sandboxes.rust_sandbox import RustSandbox
from tools.filesystem_tools import create_filesystem_tools
from tools.rust_tools import create_rust_tools
from tools.tool_registry import ToolRegistry


def load_config(name):
    with open(f"config/{name}.yaml", encoding="utf-8") as file:
        return yaml.safe_load(file)


def make_registry(sandboxes, workspace, review=False):
    rust = RustSandbox({**sandboxes["rust"], "workspace": workspace})
    filesystem = PythonSandbox({**sandboxes["python"], "workspace": workspace})
    registry = ToolRegistry()
    for tool in create_rust_tools(rust):
        if not review or tool.name in {"cargo_test", "cargo_check"}:
            registry.register(tool)
    for tool in create_filesystem_tools(filesystem):
        if not review or tool.name in {"list_files", "read_file"}:
            registry.register(tool)
    return registry


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--project")
    parser.add_argument("--previous-review")
    parser.add_argument("--max-repairs", type=int)
    parser.add_argument("--min-tests", type=int)
    parser.add_argument("--resume", metavar="RUN_ID")
    parser.add_argument("--runs-dir", default="runs")
    args = parser.parse_args()
    checkpoints = CheckpointManager(args.runs_dir)
    with checkpoints.exclusive():
        if args.resume:
            if any(value is not None for value in (
                args.project, args.previous_review, args.max_repairs, args.min_tests
            )):
                parser.error("--resume uses the original project and limits; do not override them.")
            state = checkpoints.load(args.resume)
            for key in ("project", "previous_review", "max_repairs", "min_tests"):
                setattr(args, key, state["settings"][key])
            task = state["task"]
        else:
            if args.project is None or args.previous_review is None:
                parser.error("--project and --previous-review are required for new runs.")
            args.max_repairs = 2 if args.max_repairs is None else args.max_repairs
            args.min_tests = 1 if args.min_tests is None else args.min_tests
            task = input("Maintenance goal: ")
        try:
            return run(args, checkpoints, task)
        except KeyboardInterrupt:
            print("\nInterrupted. Resume using the printed Run ID.")
            return 130


def run(args, checkpoints, task):

    sandboxes = load_config("sandboxes")["sandboxes"]
    agents = load_config("agents")["agents"]
    backend = QwenBackend(load_config("backends")["backends"]["qwen"])
    dev_workspace = sandboxes["rust"]["workspace"]
    test_workspace = sandboxes["rust_testing"]["workspace"]
    manager = WorkspaceManager(dev_workspace, test_workspace)
    for workspace in (manager.developer_workspace, manager.testing_workspace):
        if checkpoints.root.is_relative_to(workspace) or workspace.is_relative_to(checkpoints.root):
            raise ValueError("Run storage must be separate from agent workspaces.")

    developer = DeveloperAgent(
        backend=backend,
        tool_registry=make_registry(sandboxes, dev_workspace),
        config=agents["rust_developer"],
    )
    review_config = dict(agents["rust_testing"])
    review_config["system_prompt"] += (
        "\nFor this supervised regression review, do not create or modify any tests "
        "or source files. Only inspect the supplied snapshot, run its existing "
        "tests and submit the structured report. This overrides earlier instructions "
        "to create additional tests. Report any test defect without editing it."
    )
    tester = TestingAgent(
        backend=backend,
        tool_registry=make_registry(sandboxes, test_workspace, review=True),
        config=review_config,
    )
    def repair_tests(snapshot, task):
        rust = RustSandbox({**sandboxes["rust"], "workspace": test_workspace})
        filesystem = PythonSandbox({**sandboxes["python"], "workspace": test_workspace})
        registry = ToolRegistry()
        register_repair_tools(registry, create_rust_tools(rust),
                              create_filesystem_tools(filesystem), snapshot.project)
        config = {
            **agents["rust_testing"],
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
        agent = ToolAgent(backend=backend, tool_registry=registry, config=config)
        return agent.run(task)

    supervisor = Supervisor(developer, tester, manager, args.max_repairs, args.min_tests,
                            test_repairer=repair_tests, checkpoint_manager=checkpoints)
    result = supervisor.run(args.project, args.previous_review, task, resume_id=args.resume)
    print("\n=== Supervisor Result ===")
    print(json.dumps({
        "project": result.project,
        "status": result.status,
        "reason": result.reason,
        "repairs": result.repairs,
        "test_repairs": result.test_repairs,
        "test_candidate": result.test_candidate,
        "rounds": [
            {"number": r.number, "snapshot": r.snapshot.project,
             "report": r.report.to_dict()} for r in result.rounds
        ],
    }, indent=2, ensure_ascii=False))
    return 0 if result.status == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
