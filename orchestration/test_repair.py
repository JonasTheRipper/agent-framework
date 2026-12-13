"""Narrow tool allowlist for a single independent test file."""
from copy import deepcopy
from dataclasses import replace


def restrict_tool(tool, *, argument, allowed):
    """Enforce an exact argument in the registry schema and handler."""
    schema = deepcopy(tool.parameters)
    schema["properties"][argument]["const"] = allowed
    if argument not in schema.setdefault("required", []):
        schema["required"].append(argument)

    def handler(**kwargs):
        if kwargs.get(argument) != allowed:
            raise ValueError(f"Only {argument}={allowed!r} is allowed.")
        return tool.handler(**kwargs)

    return replace(tool, parameters=schema, handler=handler)


def register_repair_tools(registry, rust_tools, filesystem_tools, project):
    """Only edit the existing independent test; no arbitrary writes or shell."""
    allowed_path = f"{project}/tests/independent_tests.rs"
    for tool in rust_tools:
        if tool.name in {"cargo_test", "cargo_check"}:
            registry.register(restrict_tool(tool, argument="project", allowed=project))
    for tool in filesystem_tools:
        if tool.name in {"list_files", "read_file"}:
            registry.register(tool)
        elif tool.name == "edit_file":
            registry.register(restrict_tool(tool, argument="path", allowed=allowed_path))
