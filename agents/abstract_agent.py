
from abc import ABC, abstractmethod

from backends.abstract_backend import AbstractBackend
from tools.tool_registry import ToolRegistry


class AbstractAgent(ABC):

    def __init__(
        self,
        backend: AbstractBackend,
        tool_registry: ToolRegistry,
        config: dict
    ):

        self.backend = backend
        self.tool_registry = tool_registry

        self.system_prompt = config["system_prompt"]
        self.max_iterations = config["max_iterations"]
        self.max_tool_calls = config["max_tool_calls"]
        self.max_total_tokens = config["max_total_tokens"]
        self.require_approval = config.get(
            "require_approval", True
        )
        self.max_completion_tokens = config.get(
            "max_completion_tokens", 20000
        )

        self.messages: list[dict] = []

    @abstractmethod
    def run(self, task: str) -> str:
        pass
