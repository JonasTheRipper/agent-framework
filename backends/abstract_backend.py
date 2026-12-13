
from abc import ABC, abstractmethod
from dataclasses import dataclass, field


@dataclass(frozen=True)
class ModelResponse:

    message: dict
    finish_reason: str

    usage: dict = field(default_factory=dict)
    timings: dict = field(default_factory=dict)

    @property
    def content(self) -> str:
        return self.message.get("content") or ""

    @property
    def reasoning(self) -> str:
        return self.message.get("reasoning_content") or ""

    @property
    def tool_calls(self) -> list[dict]:
        return self.message.get("tool_calls") or []

    @property
    def has_tool_calls(self) -> bool:
        return bool(self.tool_calls)


class AbstractBackend(ABC):

    @abstractmethod
    def generate(
        self,
        messages: list[dict],
        tools: list[dict] | None = None
    ) -> ModelResponse:
        pass
