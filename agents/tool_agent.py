
import json

from .abstract_agent import AbstractAgent


class ToolAgent(AbstractAgent):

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

            print(
                f"\n--- Iteration {iteration + 1} "
                f"/ {self.max_iterations} ---",
                flush=True
            )

            response = self.backend.generate(
                messages=self.messages,
                tools=self.tool_registry.get_schemas()
            )

            total_tokens += response.usage["total_tokens"]

            completion_tokens += response.usage[
                "completion_tokens"
            ]

            print(
                f"Total tokens: "
                f"{total_tokens}/{self.max_total_tokens}"
            )

            print(
                f"Generated tokens: "
                f"{completion_tokens}/{self.max_completion_tokens}"
            )

            print(f"Performance: {response.timings}")

            self.messages.append(response.message)

            if total_tokens >= self.max_total_tokens:
                raise RuntimeError(
                    "Token budget reached."
                )
            if completion_tokens >= self.max_completion_tokens:
                raise RuntimeError(
                    "Completion token budget reached."
                )                

            if response.finish_reason == "length":
                raise RuntimeError(
                    "Model output was truncated."
                )

            if not response.has_tool_calls:
                return response.content

            if (
                tool_call_count + len(response.tool_calls)
                > self.max_tool_calls
            ):
                raise RuntimeError(
                    "Maximum tool calls reached."
                )

            for tool_call in response.tool_calls:

                print("\n--- Tool Call ---")
                print(json.dumps(tool_call, indent=2))

                if self.require_approval:

                    approval = input("Execute tool? [y/N]: ")

                    if approval.lower() != "y":
                        raise RuntimeError(
                            "Execution cancelled by user."
                        )

                tool_response = (
                    self.tool_registry.execute_tool_call(
                        tool_call
                    )
                )

                tool_call_count += 1

                print("\n--- Tool Response ---")
                print(json.dumps(tool_response, indent=2))

                self.messages.append(tool_response)

        raise RuntimeError(
            "Maximum iterations reached."
        )
