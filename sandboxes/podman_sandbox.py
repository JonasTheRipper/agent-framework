import os
import selectors
import subprocess
import threading
import time

from pathlib import Path
from uuid import uuid4

from runtime.events import RunCancelledError
from .abstract_sandbox import (
    AbstractSandbox,
    ExecutionResult,
)

class PodmanSandbox(AbstractSandbox):

    def __init__(self, config: dict, *, cancel_event: threading.Event | None = None):

        if os.geteuid() == 0:
            raise RuntimeError(
                "Sandbox must not run as root."
            )

        if config["network"] != "none":
            raise ValueError(
                "Only isolated networking is allowed."
            )

        self.image = config["image"]
        self.workspace = Path(config["workspace"])
        self.memory = config["memory"]
        self.cpus = config["cpus"]
        self.pids_limit = config["pids_limit"]
        self.timeout = config["timeout"]
        self.max_output_bytes = config.get(
            "max_output_bytes", 65536
        )
        self.cancel_event = cancel_event

        if self.max_output_bytes <= 0:
            raise ValueError(
                "Output limit must be positive."
            )

        self._validate_workspace()

    def _build_command(
        self,
        command: list[str],
        container_name: str
    ) -> list[str]:

        return [
            "podman",
            "run",
            "--rm",
            "--name", container_name,
            "--pull=never",
            "--network=none",
            "--userns=keep-id",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            "--read-only",
            "--http-proxy=false",
            "--log-driver=none",
            f"--memory={self.memory}",
            f"--cpus={self.cpus}",
            f"--pids-limit={self.pids_limit}",
            f"--timeout={self.timeout + 15}",
            "-v", f"{self.workspace}:/workspace:rw",
            "-w", "/workspace",
            *self._extra_options(),
            self.image,
            *command,
        ]

    def _extra_options(self) -> list[str]:
        return []
    
    def _validate_workspace(self) -> None:

        if not self.workspace.is_mount():
            raise RuntimeError(
                f"Workspace is not mounted: {self.workspace}"
            )

        if not os.access(self.workspace, os.W_OK):
            raise RuntimeError(
                f"Workspace is not writable: {self.workspace}"
            )

    
    def execute(
        self,
        command: list[str]
    ) -> ExecutionResult:

        self._validate_workspace()

        container_name = f"agent-{uuid4().hex}"

        podman_command = self._build_command(
            command,
            container_name
        )

        stdout = bytearray()
        stderr = bytearray()

        timed_out = False
        output_limit_exceeded = False
        cancelled = False
        completed = False

        if self.cancel_event is not None and self.cancel_event.is_set():
            raise RunCancelledError("Sandbox execution cancelled by user.")

        deadline = time.monotonic() + self.timeout

        process = subprocess.Popen(
            podman_command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            stdin=subprocess.DEVNULL,
            shell=False
        )

        try:
            with selectors.DefaultSelector() as selector:

                selector.register(
                    process.stdout,
                    selectors.EVENT_READ,
                    data=stdout
                )

                selector.register(
                    process.stderr,
                    selectors.EVENT_READ,
                    data=stderr
                )

                while selector.get_map():

                    if self.cancel_event is not None and self.cancel_event.is_set():
                        cancelled = True
                        break

                    remaining = deadline - time.monotonic()

                    if remaining <= 0:
                        timed_out = True
                        break

                    poll_timeout = (
                        min(remaining, 0.25)
                        if self.cancel_event is not None
                        else remaining
                    )

                    events = selector.select(
                        timeout=poll_timeout
                    )

                    for key, _ in events:

                        chunk = os.read(key.fd, 8192)

                        if not chunk:
                            selector.unregister(key.fileobj)
                            continue

                        buffer = key.data

                        available = (
                            self.max_output_bytes - len(buffer)
                        )

                        buffer.extend(chunk[:available])

                        if len(chunk) > available:
                            output_limit_exceeded = True
                            break

                    if output_limit_exceeded:
                        break

            if not timed_out and not output_limit_exceeded and not cancelled:

                process.wait(
                    timeout=max(
                        0, deadline - time.monotonic()
                    )
                )

                completed = True

        except subprocess.TimeoutExpired:
            timed_out = True

        finally:

            try:
                if not completed:
                    self._terminate_container(
                        process,
                        container_name
                    )
            finally:
                process.stdout.close()
                process.stderr.close()

        if cancelled:
            raise RunCancelledError("Sandbox execution cancelled by user.")

        returncode = process.returncode

        if timed_out:
            returncode = 124

        elif output_limit_exceeded:
            returncode = 125

        return ExecutionResult(
            stdout=stdout.decode(
                "utf-8", errors="replace"
            ),
            stderr=stderr.decode(
                "utf-8", errors="replace"
            ),
            returncode=returncode,
            timed_out=timed_out,
            output_limit_exceeded=output_limit_exceeded
        )
    
    def _terminate_container(
        self,
        process: subprocess.Popen,
        container_name: str
    ) -> None:

        try:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=10)

        finally:
            result = subprocess.run(
                [
                    "podman",
                    "rm",
                    "--force",
                    "--ignore",
                    container_name
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=15
            )

            if result.returncode != 0:
                raise RuntimeError(
                    f"Container cleanup failed: {container_name}"
                )


    def validate(self) -> bool:

        result = self.execute(["true"])

        return result.success
