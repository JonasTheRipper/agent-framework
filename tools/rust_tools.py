"""Restricted offline Cargo tools using the existing Rust sandbox."""
import re

from sandboxes.abstract_sandbox import ExecutionResult
from sandboxes.rust_sandbox import RustSandbox
from .tool import Tool


class RustTools:
    PROJECT_PATTERN = r"[a-zA-Z][a-zA-Z0-9_-]{0,63}"

    def __init__(self, sandbox: RustSandbox):
        self.sandbox = sandbox

    def _validate_project(self, project: str) -> None:
        if not isinstance(project, str) or not re.fullmatch(self.PROJECT_PATTERN, project):
            raise ValueError("Invalid project name.")

    def _cargo(self, command: str, project: str) -> ExecutionResult:
        self._validate_project(project)
        arguments = ["cargo", command, "--offline"]
        if command == "test":
            arguments.append("--no-fail-fast")
        arguments.extend(["--manifest-path", f"/workspace/{project}/Cargo.toml"])
        return self.sandbox.execute(arguments)

    def cargo_new(self, project: str, library: bool = False) -> ExecutionResult:
        self._validate_project(project)
        if not isinstance(library, bool):
            raise ValueError("library must be a boolean.")
        return self.sandbox.execute([
            "cargo", "new", "--offline", "--vcs", "none",
            "--lib" if library else "--bin", project,
        ])

    def cargo_build(self, project: str) -> ExecutionResult:
        return self._cargo("build", project)

    def cargo_test(self, project: str) -> ExecutionResult:
        return self._cargo("test", project)

    def cargo_check(self, project: str) -> ExecutionResult:
        return self._cargo("check", project)

    def cargo_run(self, project: str) -> ExecutionResult:
        return self._cargo("run", project)


def create_rust_tools(sandbox: RustSandbox) -> list[Tool]:
    rust = RustTools(sandbox)

    def schema(library: bool = False) -> dict:
        properties = {
            "project": {
                "type": "string",
                "pattern": "^" + RustTools.PROJECT_PATTERN + "$",
                "maxLength": 64,
            }
        }
        if library:
            properties["library"] = {"type": "boolean", "default": False}
        return {
            "type": "object",
            "properties": properties,
            "required": ["project"],
            "additionalProperties": False,
        }

    return [
        Tool("cargo_new", "Create a new offline Rust binary or library project.",
             schema(library=True), rust.cargo_new),
        Tool("cargo_build", "Build the Rust project offline.", schema(), rust.cargo_build),
        Tool("cargo_test", "Run all Rust test targets offline, continuing after test failures.",
             schema(), rust.cargo_test),
        Tool("cargo_check", "Check the Rust project for compiler errors offline.",
             schema(), rust.cargo_check),
        Tool("cargo_run", "Build and run the Rust binary offline in the sandbox.",
             schema(), rust.cargo_run),
    ]
