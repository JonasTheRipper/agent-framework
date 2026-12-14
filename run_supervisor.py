import argparse
import json
from pathlib import Path

import yaml

from agents.developer_agent import DeveloperAgent
from agents.testing_agent import TestingAgent
from agents.tool_agent import ToolAgent
from backends.qwen_backend import QwenBackend
from orchestration.supervisor import Supervisor
from orchestration.supervisor_budget import (
    FIELDS, BudgetContext, add_arguments, configure_new, restore_arguments,
)
# supervisor-budgets:v1
from observability.checkpoints import ObservedCheckpointManager
from observability.instrumentation import ObservedBackend, ObservedToolRegistry
from orchestration.git_manager import GitManager
from orchestration.test_repair import register_repair_tools
from orchestration.test_generation import register_generation_tools
from orchestration.review_seed import latest_review_seed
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


# research-integration:v1
from orchestration.research_coordinator import with_research_tool, research_developer_config

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--project")
    parser.add_argument("--mode", choices=("maintenance", "development"))
    parser.add_argument("--task-file", type=Path, help="Read a multiline task from a UTF-8 file")
    parser.add_argument("--previous-review")
    parser.add_argument("--max-repairs", type=int)
    parser.add_argument("--min-tests", type=int)
    parser.add_argument("--resume", metavar="RUN_ID")
    parser.add_argument("--runs-dir", default="runs")
    parser.add_argument("--versions-dir", help="Local Git history directory (default: versions)")
    parser.add_argument("--auto-rollback", action="store_true", default=None,
                        help="Restore previous version when comparable test counts worsen")
    parser.add_argument("--enable-research", action="store_true", help="Allow the developer to delegate public Internet research")
    parser.add_argument("--research-max-requests", type=int, choices=range(1, 6), help="Research requests per run (default 2)")
    add_arguments(parser)
    args = parser.parse_args()
    checkpoints = ObservedCheckpointManager(args.runs_dir)
    with checkpoints.exclusive():
        if args.resume:
            if any(value is not None for value in (
                args.project, args.previous_review, args.max_repairs, args.min_tests,
                args.versions_dir, args.auto_rollback, args.mode, args.task_file,
                *(getattr(args, key) for key in FIELDS)
            )):
                parser.error("--resume uses the original project and limits; do not override them.")
            state = checkpoints.load(args.resume)
            checkpoints.observe_resume(state)
            for key in ("project", "previous_review", "max_repairs", "min_tests"):
                setattr(args, key, state["settings"][key])
            restore_arguments(args, state["settings"])
            task = state["task"]
            args.mode = state["settings"].get("mode", "maintenance")
            # Older checkpoints predate Git integration and resume unchanged.
            args.versions_dir = state["settings"].get("versions_root")
            args.auto_rollback = state["settings"].get("auto_rollback", False)
        else:
            if args.project is None:
                parser.error("--project is required for new runs.")
            args.mode = args.mode or "maintenance"
            try:
                configure_new(args)
            except (OSError, ValueError, yaml.YAMLError) as error:
                parser.error(str(error))
            args.min_tests = 1 if args.min_tests is None else args.min_tests
            args.versions_dir = args.versions_dir or "versions"
            args.auto_rollback = bool(args.auto_rollback)
            if args.task_file is not None:
                try:
                    task = args.task_file.read_text(encoding="utf-8").strip()
                except (OSError, UnicodeError) as error:
                    parser.error(f"Cannot read task file: {error}")
            else:
                task = input(f"{args.mode.capitalize()} goal: ").strip()
            if not task:
                parser.error("Task must not be empty.")
        try:
            return run(args, checkpoints, task)
        except KeyboardInterrupt:
            print("\nInterrupted. Resume using the printed Run ID.")
            return 130


def run(args, checkpoints, task):

    sandboxes = load_config("sandboxes")["sandboxes"]
    agents = load_config("agents")["agents"]
    backend = ObservedBackend(QwenBackend(load_config("backends")["backends"]["qwen"]), checkpoints.logger)
    dev_workspace = sandboxes["rust"]["workspace"]
    test_workspace = sandboxes["rust_testing"]["workspace"]
    manager = WorkspaceManager(dev_workspace, test_workspace)
    for workspace in (manager.developer_workspace, manager.testing_workspace):
        if checkpoints.root.is_relative_to(workspace) or workspace.is_relative_to(checkpoints.root):
            raise ValueError("Run storage must be separate from agent workspaces.")

    git = None
    if args.versions_dir is not None:
        git = GitManager(dev_workspace, args.versions_dir, testing_workspace=test_workspace)
        if git.root.is_relative_to(checkpoints.root) or checkpoints.root.is_relative_to(git.root):
            raise ValueError("Git and run storage must be separate.")

    if not args.resume and args.previous_review is None:
        args.previous_review = latest_review_seed(checkpoints, manager, args.project)
        if args.previous_review is None and args.mode == "maintenance":
            raise ValueError("No successful review seed found. Specify --previous-review explicitly.")
        print(f"Review seed: {args.previous_review or 'none (new independent tests)'}", flush=True)

    budget_context = BudgetContext(checkpoints.logger)
    developer = budget_context.agent(DeveloperAgent,
        backend=backend,
        tool_registry=with_research_tool(ObservedToolRegistry(make_registry(sandboxes, dev_workspace), checkpoints.logger), checkpoints, Path(__file__).resolve().parent, args.enable_research, args.research_max_requests),
        config=research_developer_config(agents["rust_developer"], args.enable_research),
    )
    review_config = dict(agents["rust_testing"])
    review_config["system_prompt"] += (
        "\nFor this supervised regression review, do not create or modify any tests "
        "or source files. Only inspect the supplied snapshot, run its existing "
        "tests and submit the structured report. This overrides earlier instructions "
        "to create additional tests. Report any test defect without editing it."
    )
    tester = budget_context.agent(TestingAgent,
        backend=backend,
        tool_registry=ObservedToolRegistry(make_registry(sandboxes, test_workspace, review=True), checkpoints.logger),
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
        agent = budget_context.agent(ToolAgent, backend=backend, tool_registry=ObservedToolRegistry(registry, checkpoints.logger), config=config)
        return agent.run(task)

    def generate_tests(snapshot, task):
        filesystem = PythonSandbox({**sandboxes["python"], "workspace": test_workspace})
        registry = ToolRegistry()
        register_generation_tools(registry, create_filesystem_tools(filesystem),
                                  filesystem, snapshot.project)
        config = {
            **agents["rust_testing"],
            "system_prompt": (
                "You are an independent Rust test author. "
                "Inspect the requested task, implementation "
                "and existing tests. "
                "Create a small set of focused integration tests. "
                "Prefer simple deterministic tests over complex tests. "
                "Cover the required behavior with at most six new tests. "
                "Use a uniquely named module with its own imports. "
                "Preserve all existing tests. "
                "Do not duplicate existing test cases. "
                "Do not introduce Clone or Copy requirements "
                "unless explicitly required by the task. "
                "Use append_independent_tests once to append the module. "
                "After a successful append, finish immediately "
                "with a short summary. "
                "Do not append corrected copies of existing tests. "
                "The next agent will compile, execute and review the tests. "
                "Do not speculate about test results."
            ),
        }
        return budget_context.agent(ToolAgent, backend=backend, tool_registry=ObservedToolRegistry(registry, checkpoints.logger), config=config).run(
            f"Create independent tests for the crate in directory {snapshot.project}.\n"
            f"Read its Cargo.toml, source and existing tests first.\nOriginal task:\n{task}"
        )

    supervisor = Supervisor(developer, tester, manager, args.max_repairs, args.min_tests,
                            test_repairer=repair_tests, checkpoint_manager=checkpoints,
                            git_manager=git, auto_rollback=args.auto_rollback,
                            mode=args.mode, test_generator=generate_tests,
                            max_implementation_repairs=args.max_implementation_repairs,
                            max_test_repairs=args.max_test_repairs,
                            max_review_rounds=args.max_review_rounds,
                            budget_context=budget_context)
    result = supervisor.run(args.project, args.previous_review, task, resume_id=args.resume)
    print("\n=== Supervisor Result ===")
    print(json.dumps({
        "project": result.project,
        "status": result.status,
        "reason": result.reason,
        "repairs": result.repairs,
        "test_repairs": result.test_repairs,
        "implementation_repairs": result.repairs - result.test_repairs,
        "review_attempts": result.review_attempts,
        "budget_status": result.budget_status,
        "test_candidate": result.test_candidate,
        "git_events": result.git_events,
        "rounds": [
            {"number": r.number, "snapshot": r.snapshot.project,
             "report": r.report.to_dict()} for r in result.rounds
        ],
    }, indent=2, ensure_ascii=False))
    return 0 if result.status == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
