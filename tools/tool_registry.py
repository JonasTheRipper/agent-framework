
import json
from dataclasses import asdict, is_dataclass

from jsonschema import validate, ValidationError

from .tool import Tool


class ToolRegistry:

    def __init__(self):
        self._tools: dict[str, Tool] = {}

    def register(self, tool: Tool) -> None:
        if tool.name in self._tools:
            raise ValueError(
                f"Tool already registered: {tool.name}"
            )

        self._tools[tool.name] = tool

    def get_schemas(self) -> list[dict]:
        return [
            tool.get_schema()
            for tool in self._tools.values()
        ]

    def execute(self, name: str, arguments: dict):
        if name not in self._tools:
            raise ValueError(f"Unknown tool: {name}")

        tool = self._tools[name]

        validate(
            instance=arguments,
            schema=tool.parameters
        )

        return tool.handler(**arguments)

    def execute_tool_call(self, tool_call: dict) -> dict:
        function = tool_call["function"]
        name = function["name"]

        try:
            arguments = json.loads(function["arguments"])

            result = self.execute(name, arguments)

            if is_dataclass(result):
                result = asdict(result)

        except (ValueError, ValidationError, TypeError) as error:
            result = {
                "error": str(error)
            }

        return {
            "role": "tool",
            "tool_call_id": tool_call["id"],
            "content": json.dumps(result, ensure_ascii=False)
        }
