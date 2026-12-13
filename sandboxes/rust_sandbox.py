from .podman_sandbox import PodmanSandbox
from .abstract_sandbox import ExecutionResult


class RustSandbox(PodmanSandbox):

    def _extra_options(self) -> list[str]:

        return [
            "-e",
            "CARGO_HOME=/workspace/.cargo"
        ]

    def run_cargo(
        self,
        arguments: list[str]
    ) -> ExecutionResult:

        return self.execute([
            "cargo",
            "--offline",
            *arguments
        ])

    def build(self) -> ExecutionResult:

        return self.run_cargo(["build"])

    def test(self) -> ExecutionResult:

        return self.run_cargo(["test"])

    def run(self) -> ExecutionResult:

        return self.run_cargo(["run"])

    def check(self) -> ExecutionResult:

        return self.run_cargo(["check"])

    def validate(self) -> bool:

        result = self.execute([
            "rustc",
            "--version"
        ])

        return result.success
