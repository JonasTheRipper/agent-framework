
import argparse
import yaml

from agents.developer_agent import DeveloperAgent
from backends.qwen_backend import QwenBackend

from sandboxes.python_sandbox import PythonSandbox
from sandboxes.rust_sandbox import RustSandbox

from tools.tool_registry import ToolRegistry
from tools.python_tools import create_python_tool
from tools.filesystem_tools import create_filesystem_tools
from tools.rust_tools import create_rust_tools


def main():

    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--language",
        choices=["python", "rust"],
        default="python"
    )

    args = parser.parse_args()

    with open("config/backends.yaml") as file:
        backend_config = yaml.safe_load(file)

    with open("config/sandboxes.yaml") as file:
        sandbox_config = yaml.safe_load(file)

    with open("config/agents.yaml") as file:
        agent_config = yaml.safe_load(file)

    backend = QwenBackend(
        backend_config["backends"]["qwen"]
    )

    registry = ToolRegistry()

    if args.language == "python":

        sandbox = PythonSandbox(
            sandbox_config["sandboxes"]["python"]
        )

        registry.register(
            create_python_tool(sandbox)
        )

        filesystem_sandbox = sandbox

        config = agent_config["agents"]["developer"]

    else:

        sandbox = RustSandbox(
            sandbox_config["sandboxes"]["rust"]
        )

        for tool in create_rust_tools(sandbox):
            registry.register(tool)

        filesystem_config = {
            **sandbox_config["sandboxes"]["python"],
            "workspace": sandbox_config["sandboxes"]["rust"]["workspace"]
        }

        filesystem_sandbox = PythonSandbox(
            filesystem_config
        )

        config = agent_config["agents"]["rust_developer"]

    for tool in create_filesystem_tools(filesystem_sandbox):
        registry.register(tool)

    agent = DeveloperAgent(
        backend=backend,
        tool_registry=registry,
        config=config
    )

    print(f"Language: {args.language}")

    print("\nAvailable tools:")

    for schema in registry.get_schemas():
        print(f" - {schema['function']['name']}")

    task = input("\nTask: ")

    result = agent.run(task)

    if not backend.stream:
        print("\n--- Final Answer ---")
        print(result)


if __name__ == "__main__":
    main()
