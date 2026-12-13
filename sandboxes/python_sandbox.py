from .podman_sandbox import PodmanSandbox
from .abstract_sandbox import ExecutionResult


class PythonSandbox(PodmanSandbox):

    def run_code(self, code: str) -> ExecutionResult:

        return self.execute([
            "python",
            "-c",
            code
        ])

    def run_file(self, filename: str) -> ExecutionResult:

        return self.execute([
            "python",
            "--",
            filename
        ])

    def validate(self) -> bool:

        result = self.run_code("print('OK')")

        return result.success
