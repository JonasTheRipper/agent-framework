
import threading

from runtime.events import (
    ApprovalHandler,
    ConsoleEventSink,
    EventSink,
    RunCancelledError,
    cli_approval_handler,
)
from .abstract_agent import AbstractAgent


class ToolAgent(AbstractAgent):

    def __init__(
        self,
        backend,
        tool_registry,
        config: dict,
        *,
        event_sink: EventSink | None = None,
        approval_handler: ApprovalHandler | None = None,
        cancel_event: threading.Event | None = None,
    ):
        super().__init__(
            backend=backend,
            tool_registry=tool_registry,
            config=config,
        )
        self.event_sink = event_sink if event_sink is not None else ConsoleEventSink()
        self.approval_handler = approval_handler if approval_handler is not None else cli_approval_handler
        self.cancel_event = cancel_event

    def _check_cancelled(self) -> None:
        if self.cancel_event is not None and self.cancel_event.is_set():
            raise RunCancelledError("Run cancelled by user.")

    def run(self, task: str) -> str:

        self.messages = [
            {
                "role": "system",
                "content": self.system_prompt
            },
            {
                "role": "user",
                "content": task
            }
        ]

        total_tokens = 0
        completion_tokens = 0
        tool_call_count = 0

        for iteration in range(self.max_iterations):
            self._check_cancelled()
            self.event_sink.on_iteration(iteration + 1, self.max_iterations)

            response = self.backend.generate(
                messages=self.messages,
                tools=self.tool_registry.get_schemas()
            )
            self._check_cancelled()

            total_tokens += response.usage.get("total_tokens", 0)
            completion_tokens += response.usage.get("completion_tokens", 0)

            self.event_sink.on_usage(
                total_tokens=total_tokens,
                max_total_tokens=self.max_total_tokens,
                completion_tokens=completion_tokens,
                max_completion_tokens=self.max_completion_tokens,
                timings=response.timings,
            )

            self.messages.append(response.message)

            if response.finish_reason == "length":
                raise RuntimeError(
                    "Model output was truncated."
                )

            if not response.has_tool_calls:
                return response.content

            if total_tokens >= self.max_total_tokens:
                raise RuntimeError(
                    "Token budget reached."
                )
            if completion_tokens >= self.max_completion_tokens:
                raise RuntimeError(
                    "Completion token budget reached."
                )

            if (
                tool_call_count + len(response.tool_calls)
                > self.max_tool_calls
            ):
                raise RuntimeError(
                    "Maximum tool calls reached."
                )

            for tool_call in response.tool_calls:
                self._check_cancelled()
                self.event_sink.on_tool_call(tool_call)

                if self.require_approval:
                    if not self.approval_handler(tool_call):
                        raise RuntimeError(
                            "Execution cancelled by user."
                        )

                self._check_cancelled()
                tool_response = (
                    self.tool_registry.execute_tool_call(
                        tool_call
                    )
                )

                tool_call_count += 1
                self.event_sink.on_tool_result(tool_call, tool_response)

                self.messages.append(tool_response)

        raise RuntimeError(
            "Maximum iterations reached."
        )
