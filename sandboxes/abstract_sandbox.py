
from abc import ABC, abstractmethod
from dataclasses import dataclass

@dataclass(frozen=True)
class ExecutionResult:

    stdout: str
    stderr: str
    returncode: int
    timed_out: bool = False
    output_limit_exceeded: bool = False

    @property
    def success(self) -> bool:
        return (
            self.returncode == 0
            and not self.timed_out
            and not self.output_limit_exceeded
        )

class AbstractSandbox(ABC):

    @abstractmethod
    def execute(
        self,
        command: list[str],
    ) -> ExecutionResult:
        pass

    @abstractmethod
    def validate(self) -> bool:
        pass
