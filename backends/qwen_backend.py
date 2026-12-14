
import json
import threading
import urllib.request
import urllib.error
from runtime.events import ConsoleEventSink, EventSink, RunCancelledError
from .loop_detector import LoopDetector, GenerationRecovery
from .abstract_backend import (
    AbstractBackend,
    ModelResponse,
)


class QwenBackend(AbstractBackend):

    def __init__(
        self,
        config: dict,
        *,
        event_sink: EventSink | None = None,
        cancel_event: threading.Event | None = None,
    ):

        self.base_url = config["base_url"].rstrip("/")
        self.model = config["model"]
        self.temperature = config["temperature"]
        self.max_tokens = config["max_tokens"]
        self.timeout = config["timeout"]

        self.stream = config.get("stream", False)
        self.show_reasoning = config.get(
            "show_reasoning", True
        )
        self.event_sink = (
            event_sink
            if event_sink is not None
            else ConsoleEventSink(show_reasoning=self.show_reasoning)
        )
        self.cancel_event = cancel_event
        self.generation_recovery = GenerationRecovery(
            max_retries=config.get("max_generation_retries", 1)
        )
        self.sampling_parameters = {
            "repeat_penalty": config.get("repeat_penalty", 1.05),
            "repeat_last_n": config.get("repeat_last_n", 1024),
            "dry_multiplier": config.get("dry_multiplier", 0.8),
            "dry_base": config.get("dry_base", 1.75),
            "dry_allowed_length": config.get("dry_allowed_length", 4),
            "dry_penalty_last_n": config.get("dry_penalty_last_n", 2048),
        }

    def _check_cancelled(self) -> None:
        if self.cancel_event is not None and self.cancel_event.is_set():
            raise RunCancelledError("Generation cancelled by user.")

    def generate(
        self,
        messages: list[dict],
        tools: list[dict] | None = None
    ) -> ModelResponse:
        self._check_cancelled()

        payload = {
            "model": self.model,
            "messages": messages,
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
            "stream": self.stream,
        }

        payload.update(self.sampling_parameters)

        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"

        if self.stream:

            payload["stream_options"] = {
                "include_usage": True
            }

            return self.generation_recovery.generate(
                self._send_stream_request,
                payload,
                on_retry=self.event_sink.on_recovery,
            )

        response = self._send_request(payload)

        return self._parse_response(response)


    def _send_request(self, payload: dict) -> dict:

        request = urllib.request.Request(
            url=f"{self.base_url}/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json"
            },
            method="POST",
        )

        try:
            with urllib.request.urlopen(
                request,
                timeout=self.timeout
            ) as response:

                return json.load(response)

        except urllib.error.HTTPError as error:

            detail = error.read(4096).decode(
                "utf-8", errors="replace"
            )

            raise RuntimeError(
                f"Qwen API error: {error.code}: {detail}"
            ) from error

        except (urllib.error.URLError, TimeoutError) as error:

            raise RuntimeError(
                f"Could not communicate with Qwen: {error}"
            ) from error

    def _parse_response(self, response: dict) -> ModelResponse:

        choice = response["choices"][0]

        return ModelResponse(
            message=choice["message"],
            finish_reason=choice["finish_reason"],
            usage=response.get("usage") or {},
            timings=response.get("timings") or {},
        )


    def _send_stream_request(
        self,
        payload: dict
    ) -> ModelResponse:
        detector = LoopDetector()
        request = urllib.request.Request(
            url=f"{self.base_url}/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Accept": "text/event-stream"
            },
            method="POST"
        )

        content = ""
        reasoning = ""

        tool_calls = {}

        usage = {}
        timings = {}

        finish_reason = None
        stream_finished = False

        self.event_sink.on_stream_start()

        try:
            with urllib.request.urlopen(
                request,
                timeout=self.timeout
            ) as response:

                for raw_line in response:
                    self._check_cancelled()

                    line = raw_line.decode("utf-8").strip()

                    if not line.startswith("data:"):
                        continue

                    data = line[5:].strip()

                    if data == "[DONE]":
                        stream_finished = True
                        break

                    chunk = json.loads(data)

                    if chunk.get("error"):
                        raise RuntimeError(
                            f"Streaming error: {chunk['error']}"
                        )

                    if chunk.get("usage"):
                        usage = chunk["usage"]

                    if chunk.get("timings"):
                        timings = chunk["timings"]

                    choices = chunk.get("choices", [])

                    if not choices:
                        continue


                    choice = choices[0]
                    delta = choice.get("delta") or {}

                    if choice.get("finish_reason"):
                        finish_reason = choice["finish_reason"]

                    reasoning_delta = (
                        delta.get("reasoning_content") or ""
                    )

                    content_delta = (
                        delta.get("content") or ""
                    )

                    if reasoning_delta:

                        detector.feed(reasoning_delta)

                        reasoning += reasoning_delta
                        self.event_sink.on_stream_delta("reasoning", reasoning_delta)


                    if content_delta:

                        content += content_delta
                        self.event_sink.on_stream_delta("content", content_delta)

                    for call in delta.get("tool_calls") or []:

                        index = call["index"]

                        if index not in tool_calls:

                            tool_calls[index] = {
                                "id": "",
                                "type": "function",
                                "function": {
                                    "name": "",
                                    "arguments": ""
                                }
                            }

                            self.event_sink.on_stream_tool_call()

                        target = tool_calls[index]

                        if call.get("id"):
                            target["id"] = call["id"]

                        function = call.get("function") or {}

                        target["function"]["name"] += (
                            function.get("name") or ""
                        )

                        target["function"]["arguments"] += (
                            function.get("arguments") or ""
                        )

        except urllib.error.HTTPError as error:

            detail = error.read(4096).decode(
                "utf-8", errors="replace"
            )

            raise RuntimeError(
                f"Qwen API error: {error.code}: {detail}"
            ) from error

        except (urllib.error.URLError, TimeoutError) as error:

            raise RuntimeError(
                f"Streaming connection failed: {error}"
            ) from error

        self.event_sink.on_stream_end()

        if not stream_finished or finish_reason is None:
            raise RuntimeError(
                "Incomplete streaming response."
            )

        if "total_tokens" not in usage:
            raise RuntimeError(
                "Streaming response has no token usage."
            )

        message = {
            "role": "assistant",
            "content": content
        }

        if reasoning:
            message["reasoning_content"] = reasoning

        if tool_calls:

            message["tool_calls"] = [
                tool_calls[index]
                for index in sorted(tool_calls)
            ]

        if finish_reason == "tool_calls":

            if not tool_calls:
                raise RuntimeError("Missing tool calls.")

            for call in message["tool_calls"]:

                if not call["id"] or not call["function"]["name"]:
                    raise RuntimeError("Incomplete tool call.")

                json.loads(call["function"]["arguments"])
        detector.check()
        return ModelResponse(
            message=message,
            finish_reason=finish_reason,
            usage=usage,
            timings=timings
        )

    @staticmethod
    def _print_delta(text: str) -> None:

        safe_text = "".join(
            char for char in text
            if char.isprintable() or char in "\n\t"
        )

        print(safe_text, end="", flush=True)

