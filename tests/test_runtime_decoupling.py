import io
import json
import threading
from unittest.mock import patch

import pytest

from agents.tool_agent import ToolAgent
from backends.abstract_backend import AbstractBackend, ModelResponse
from backends.qwen_backend import QwenBackend
from orchestration.supervisor import Supervisor
from runtime.events import EventSink, RunCancelledError
from tools.tool import Tool
from tools.tool_registry import ToolRegistry


class RecordingSink(EventSink):
    def __init__(self):
        self.events = []

    def on_iteration(self, iteration, max_iterations):
        self.events.append(("iteration", iteration, max_iterations))

    def on_stream_start(self):
        self.events.append(("stream_start",))

    def on_stream_delta(self, channel, text):
        self.events.append(("delta", channel, text))

    def on_stream_tool_call(self):
        self.events.append(("stream_tool_call",))

    def on_stream_end(self):
        self.events.append(("stream_end",))

    def on_tool_call(self, tool_call):
        self.events.append(("tool_call", tool_call["function"]["name"]))

    def on_tool_result(self, tool_call, tool_response):
        self.events.append(("tool_result", tool_call["function"]["name"]))

    def on_phase(self, phase, detail=""):
        self.events.append(("phase", phase, detail))

    def on_recovery(self, message):
        self.events.append(("recovery", message))


class SequenceBackend(AbstractBackend):
    def __init__(self, responses):
        self._responses = iter(responses)

    def generate(self, messages, tools=None):
        return next(self._responses)


def _agent_config(**overrides):
    base = {
        "system_prompt": "Test agent",
        "max_iterations": 5,
        "max_tool_calls": 10,
        "max_total_tokens": 100,
        "max_completion_tokens": 50,
        "require_approval": False,
    }
    base.update(overrides)
    return base


def test_tool_agent_allows_final_answer_at_token_budget():
    backend = SequenceBackend([
        ModelResponse(
            message={"role": "assistant", "content": "All done."},
            finish_reason="stop",
            usage={"prompt_tokens": 80, "completion_tokens": 50, "total_tokens": 130},
        )
    ])
    sink = RecordingSink()
    agent = ToolAgent(backend, ToolRegistry(), _agent_config(), event_sink=sink)
    assert agent.run("Finish task") == "All done."


def test_tool_agent_rejects_over_budget_before_tool_execution():
    backend = SequenceBackend([
        ModelResponse(
            message={
                "role": "assistant",
                "content": "",
                "tool_calls": [{
                    "id": "c1",
                    "type": "function",
                    "function": {"name": "ping", "arguments": "{}"},
                }],
            },
            finish_reason="tool_calls",
            usage={"prompt_tokens": 80, "completion_tokens": 30, "total_tokens": 110},
        )
    ])
    registry = ToolRegistry()
    registry.register(Tool("ping", "Ping", {"type": "object", "properties": {}}, lambda: {"ok": True}))
    agent = ToolAgent(backend, registry, _agent_config(), event_sink=RecordingSink())
    with pytest.raises(RuntimeError, match="Token budget reached"):
        agent.run("Call ping")


def test_tool_agent_custom_approval_handler_allow_and_deny():
    called = []
    registry = ToolRegistry()
    registry.register(Tool("ping", "Ping", {"type": "object", "properties": {}}, lambda: (called.append(1) or {"ok": True})))

    def make_backend():
        return SequenceBackend([
            ModelResponse(
                message={
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [{
                        "id": "c1",
                        "type": "function",
                        "function": {"name": "ping", "arguments": "{}"},
                    }],
                },
                finish_reason="tool_calls",
                usage={"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
            ),
            ModelResponse(
                message={"role": "assistant", "content": "Done"},
                finish_reason="stop",
                usage={"prompt_tokens": 15, "completion_tokens": 5, "total_tokens": 20},
            ),
        ])

    denied = ToolAgent(
        make_backend(),
        registry,
        _agent_config(require_approval=True),
        event_sink=RecordingSink(),
        approval_handler=lambda call: False,
    )
    with pytest.raises(RuntimeError, match="cancelled by user"):
        denied.run("Try ping")
    assert called == []

    approved = ToolAgent(
        make_backend(),
        registry,
        _agent_config(require_approval=True),
        event_sink=RecordingSink(),
        approval_handler=lambda call: True,
    )
    assert approved.run("Try ping") == "Done"
    assert called == [1]


def test_tool_agent_cancel_event_raises_run_cancelled():
    cancel = threading.Event()
    cancel.set()
    agent = ToolAgent(
        SequenceBackend([]),
        ToolRegistry(),
        _agent_config(),
        event_sink=RecordingSink(),
        cancel_event=cancel,
    )
    with pytest.raises(RunCancelledError):
        agent.run("Should cancel immediately")


def test_qwen_backend_streams_to_event_sink_and_respects_cancel():
    sse_lines = [
        b'data: {"choices":[{"delta":{"reasoning_content":"Think..."}}]}\n',
        b'data: {"choices":[{"delta":{"content":"Hello"}}]}\n',
        b'data: {"choices":[{"delta":{},"finish_reason":"stop"}],"usage":{"prompt_tokens":5,"completion_tokens":3,"total_tokens":8}}\n',
        b'data: [DONE]\n',
    ]

    class FakeHTTPResponse(io.BytesIO):
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False

    sink = RecordingSink()
    backend = QwenBackend(
        {
            "base_url": "http://127.0.0.1:8080/v1",
            "model": "qwen",
            "temperature": 0.6,
            "max_tokens": 128,
            "timeout": 10,
            "stream": True,
        },
        event_sink=sink,
    )
    with patch("urllib.request.urlopen", return_value=FakeHTTPResponse(b"".join(sse_lines))):
        resp = backend.generate([{"role": "user", "content": "hi"}])
    assert resp.content == "Hello"
    assert ("delta", "reasoning", "Think...") in sink.events
    assert ("delta", "content", "Hello") in sink.events

    cancel = threading.Event()
    cancel.set()
    cancelled_backend = QwenBackend(
        {
            "base_url": "http://127.0.0.1:8080/v1",
            "model": "qwen",
            "temperature": 0.6,
            "max_tokens": 128,
            "timeout": 10,
            "stream": True,
        },
        event_sink=RecordingSink(),
        cancel_event=cancel,
    )
    with pytest.raises(RunCancelledError):
        cancelled_backend.generate([{"role": "user", "content": "hi"}])


def test_supervisor_checkpoints_paused_on_cancel():
    class DummyWS:
        developer_workspace = "/tmp/dev"
        testing_workspace = "/tmp/test"

    cancel = threading.Event()
    cancel.set()
    supervisor = Supervisor(
        developer=None,
        tester=None,
        workspace_manager=DummyWS(),
        event_sink=RecordingSink(),
        cancel_event=cancel,
    )
    result = supervisor.run("demo", "seed", "fix bug")
    assert result.status == "paused"
    assert "Cancelled" in result.reason
