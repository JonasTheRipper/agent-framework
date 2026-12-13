import yaml

from sandboxes.python_sandbox import PythonSandbox
from sandboxes.rust_sandbox import RustSandbox


def main():

    with open("config/sandboxes.yaml") as file:
        config = yaml.safe_load(file)

    python_sandbox = PythonSandbox(
        config["sandboxes"]["python"]
    )

    rust_sandbox = RustSandbox(
        config["sandboxes"]["rust"]
    )

    print("Python:", python_sandbox.validate())
    print("Rust:", rust_sandbox.validate())

    result = python_sandbox.run_code(
        "print(sum(range(100)))"
    )

    print(result.stdout)

    result = rust_sandbox.execute([
        "rustc",
        "--version"
    ])

    print(result.stdout)


if __name__ == "__main__":
    main()
