"""Python execution tool for the existing isolated Python sandbox."""
from sandboxes.python_sandbox import PythonSandbox
from .tool import Tool


def create_python_tool(sandbox: PythonSandbox) -> Tool:
    return Tool(
        name="run_python",
        description="Execute Python code in the isolated workspace sandbox.",
        parameters={
            "type": "object",
            "properties": {"code": {"type": "string", "maxLength": 32000}},
            "required": ["code"],
            "additionalProperties": False,
        },
        handler=sandbox.run_code,
    )
