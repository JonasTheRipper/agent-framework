
import yaml

from agents.testing_agent import TestingAgent
from backends.qwen_backend import QwenBackend

from sandboxes.python_sandbox import PythonSandbox
from sandboxes.rust_sandbox import RustSandbox

from tools.tool_registry import ToolRegistry
from tools.filesystem_tools import create_filesystem_tools
from tools.rust_tools import create_rust_tools


def main():

    with open("config/backends.yaml") as file:
        backend_config = yaml.safe_load(file)

    with open("config/sandboxes.yaml") as file:
        sandbox_config = yaml.safe_load(file)

    with open("config/agents.yaml") as file:
        agent_config = yaml.safe_load(file)

    backend = QwenBackend(
        backend_config["backends"]["qwen"]
    )

    sandboxes = sandbox_config["sandboxes"]

    workspace = sandboxes["rust_testing"]["workspace"]

    rust_config = {
        **sandboxes["rust"],
        "workspace": workspace
    }

    filesystem_config = {
        **sandboxes["python"],
        "workspace": workspace
    }

    rust_sandbox = RustSandbox(rust_config)

    filesystem_sandbox = PythonSandbox(
        filesystem_config
    )

    registry = ToolRegistry()

    allowed_rust_tools = {
        "cargo_check",
        "cargo_test"
    }

    for tool in create_rust_tools(rust_sandbox):

        if tool.name in allowed_rust_tools:
            registry.register(tool)

    for tool in create_filesystem_tools(
        filesystem_sandbox
    ):
        registry.register(tool)

    agent = TestingAgent(
        backend=backend,
        tool_registry=registry,
        config=agent_config["agents"]["rust_testing"]
    )

    print("Agent: TestingAgent")
    print(f"Workspace: {workspace}")

    print("\nAvailable tools:")

    for schema in registry.get_schemas():

        print(f" - {schema['function']['name']}")

    task = input("\nTesting task: ")

    result = agent.run(task)

    if not backend.stream:

        print("\n--- Test Report ---")
        print(result)


if __name__ == "__main__":
    main()
