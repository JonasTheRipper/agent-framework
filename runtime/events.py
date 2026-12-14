"""Structured runtime events, cooperative cancellation, and approval callbacks.

Allows both CLI entrypoints and an interactive web frontend to observe live
streaming output, phase changes, and tool calls without coupling core agents
or backends to stdout/stdin.
"""
from __future__ import annotations

import json
from typing import Callable


class RunCancelledError(RuntimeError):
    """Raised when a run is cooperatively cancelled via a cancel_event."""


ApprovalHandler = Callable[[dict], bool]


def cli_approval_handler(tool_call: dict) -> bool:
    approval = input("Execute tool? [y/N]: ")
    return approval.lower() == "y"


class EventSink:
    """Base event sink with no-op defaults for every runtime hook."""

    def on_iteration(self, iteration: int, max_iterations: int) -> None:
        pass

    def on_usage(
        self,
        total_tokens: int,
        max_total_tokens: int,
        completion_tokens: int,
        max_completion_tokens: int,
        timings: dict,
    ) -> None:
        pass

    def on_stream_start(self) -> None:
        pass

    def on_stream_delta(self, channel: str, text: str) -> None:
        pass

    def on_stream_tool_call(self) -> None:
        pass

    def on_stream_end(self) -> None:
        pass

    def on_tool_call(self, tool_call: dict) -> None:
        pass

    def on_tool_result(self, tool_call: dict, tool_response: dict) -> None:
        pass

    def on_phase(self, phase: str, detail: str = "") -> None:
        pass

    def on_git_checkpoint(self, commit: str, label: str, changed: bool) -> None:
        pass

    def on_recovery(self, message: str) -> None:
        pass


class NullEventSink(EventSink):
    """Silent sink that discards all UI/console events."""


class ConsoleEventSink(EventSink):
    """Default terminal sink preserving the existing CLI stdout format."""

    def __init__(self, *, show_reasoning: bool = True):
        self.show_reasoning = show_reasoning
        self._current_section: str | None = None

    @staticmethod
    def _print_delta(text: str) -> None:
        safe_text = "".join(
            char for char in text
            if char.isprintable() or char in "\n\t"
        )
        print(safe_text, end="", flush=True)

    def on_iteration(self, iteration: int, max_iterations: int) -> None:
        print(f"\n--- Iteration {iteration} / {max_iterations} ---", flush=True)

    def on_usage(
        self,
        total_tokens: int,
        max_total_tokens: int,
        completion_tokens: int,
        max_completion_tokens: int,
        timings: dict,
    ) -> None:
        print(f"Total tokens: {total_tokens}/{max_total_tokens}")
        print(f"Generated tokens: {completion_tokens}/{max_completion_tokens}")
        print(f"Performance: {timings}")

    def on_stream_start(self) -> None:
        self._current_section = None
        print("\n--- Live Inference ---", flush=True)

    def on_stream_delta(self, channel: str, text: str) -> None:
        if channel == "reasoning":
            if not self.show_reasoning:
                return
            if self._current_section != "reasoning":
                print("\n[Thinking]")
                self._current_section = "reasoning"
            self._print_delta(text)
        elif channel == "content":
            if self._current_section != "content":
                print("\n[Response]")
                self._current_section = "content"
            self._print_delta(text)

    def on_stream_tool_call(self) -> None:
        print("\n[Generating Tool Call]", flush=True)

    def on_stream_end(self) -> None:
        self._current_section = None
        print("\n", flush=True)

    def on_tool_call(self, tool_call: dict) -> None:
        print("\n--- Tool Call ---")
        print(json.dumps(tool_call, indent=2))

    def on_tool_result(self, tool_call: dict, tool_response: dict) -> None:
        print("\n--- Tool Response ---")
        print(json.dumps(tool_response, indent=2))

    def on_phase(self, phase: str, detail: str = "") -> None:
        heading = detail or phase
        print(f"\n=== {heading} ===", flush=True)

    def on_git_checkpoint(self, commit: str, label: str, changed: bool) -> None:
        print(f"Git checkpoint: {commit} ({label})", flush=True)

    def on_recovery(self, message: str) -> None:
        print(f"\n[{message}]", flush=True)
