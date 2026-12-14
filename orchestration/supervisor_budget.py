"""Independent repair limits and transient per-agent budget information.

The existing agents remain responsible for their own hard token/tool limits.
No extra model call, tool permission or persistent conversation entry is added.
"""
from dataclasses import dataclass
import json
from pathlib import Path

import yaml

from .progress_detector import ProgressConfig, ProgressDetector
# progress-detector:v1
from .context_manager import ContextManager
# context-manager:v1

FIELDS = ("max_implementation_repairs", "max_test_repairs", "max_review_rounds")
DEFAULTS = dict(zip(FIELDS, (3, 2, 6)))


def _limit(name, value, minimum=0):
    if type(value) is not int or value < minimum:
        raise ValueError(f"{name} must be an integer >= {minimum}.")
    return value


@dataclass(frozen=True)
class RepairLimits:
    shared: int
    implementation: int | None = None
    test: int | None = None
    reviews: int | None = None

    def __post_init__(self):
        _limit("max_repairs", self.shared)
        values = (self.implementation, self.test, self.reviews)
        if any(v is not None for v in values):
            _limit(FIELDS[0], self.implementation)
            _limit(FIELDS[1], self.test)
            _limit(FIELDS[2], self.reviews, 1)
            if self.shared != self.implementation + self.test:
                raise ValueError("Split repair limits must sum to max_repairs.")

    @property
    def split(self):
        return self.implementation is not None

    def settings(self):
        if not self.split:
            return {}
        return dict(zip(FIELDS, (self.implementation, self.test, self.reviews)))

    def status(self, repairs, test_repairs, review_attempts, completed_reviews):
        implementation = repairs - test_repairs
        return {
            "repair_budget_mode": "split" if self.split else "shared",
            "implementation_repairs_used": implementation,
            "test_repairs_used": test_repairs,
            "implementation_repairs_remaining": max(0, self.implementation - implementation) if self.split else None,
            "test_repairs_remaining": max(0, self.test - test_repairs) if self.split else None,
            "shared_repairs_remaining": max(0, self.shared - repairs) if not self.split else None,
            "review_attempts_used": review_attempts,
            "completed_reviews": completed_reviews,
            "review_rounds_remaining": max(0, self.reviews - review_attempts) if self.split else None,
        }

    def denial(self, kind, repairs, test_repairs):
        if not self.split:
            return "Maximum repair attempts reached." if repairs >= self.shared else None
        if kind == "test" and test_repairs >= self.test:
            return "Maximum test repair attempts reached."
        if kind == "implementation" and repairs - test_repairs >= self.implementation:
            return "Maximum implementation repair attempts reached."
        return None


def add_arguments(parser):
    for key in FIELDS:
        parser.add_argument("--" + key.replace("_", "-"), type=int,
                            help="Override supervisor.yaml for a new run only")


def configure_new(args, path=Path("config/supervisor.yaml")):
    explicit = {k: getattr(args, k) for k in FIELDS if getattr(args, k) is not None}
    if args.max_repairs is not None:
        if explicit:
            raise ValueError("Do not combine --max-repairs with split budget options.")
        RepairLimits(args.max_repairs)
        return
    # Fail on typos or an incomplete config instead of silently ignoring them.
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or set(raw) != {"supervisor"}:
        raise ValueError("supervisor.yaml must contain exactly a supervisor mapping.")
    config = raw["supervisor"]
    if not isinstance(config, dict) or set(config) != set(FIELDS):
        raise ValueError("supervisor.yaml must define exactly: " + ", ".join(FIELDS))
    values = {**config, **explicit}
    i, t, r = (_limit(k, values[k], int(k == FIELDS[2])) for k in FIELDS)
    limits = RepairLimits(i + t, i, t, r)
    args.max_repairs = limits.shared
    for k, v in limits.settings().items():
        setattr(args, k, v)


def restore_arguments(args, settings):
    values = [settings.get(k) for k in FIELDS]
    RepairLimits(settings["max_repairs"], *values)
    for k, v in zip(FIELDS, values):
        setattr(args, k, v)


class BudgetContext:
    """One active phase at a time; the supervisor runs agents sequentially."""
    def __init__(self, logger=None):
        self.logger = logger
        self.progress = ProgressDetector(ProgressConfig.load(), logger)
        self.phase = None
        self.supervisor = {}
        self.counts = {}
        self.context_manager = ContextManager()

    def agent(self, cls, *, backend, tool_registry, config):
        return cls(backend=BudgetedBackend(backend, self, config),
                   tool_registry=BudgetedRegistry(tool_registry, self), config=config)

    def begin(self, phase, supervisor):
        self.progress.reset(phase)
        self.phase = phase
        self.supervisor = dict(supervisor)
        self.counts = dict(iterations=0, tool_calls=0, total_tokens=0, completion_tokens=0)

    def status(self, config):
        if self.phase is None:
            return None
        remaining, pressure = {}, 0.0
        for k, used in self.counts.items():
            limit = config.get("max_" + k)
            if type(limit) is not int or limit <= 0 or used is None:
                remaining[k] = None
                continue
            remaining[k] = max(0, limit - used)
            pressure = max(pressure, min(1.0, used / limit))
        urgency = ("critical" if pressure >= .9 else "high" if pressure >= .75
                   else "normal" if pressure >= .5 else "low")
        return {"phase": self.phase, "urgency": urgency, "pressure": round(pressure, 3),
                **self.supervisor, "remaining": remaining,
                "usage_note": "Observed in this agent invocation; iterations count model calls. Token usage is measured after responses; next call may exceed remaining budget. Null means unknown or not separately limited."}

    def response(self, response):
        usage = getattr(response, "usage", None)
        for k in ("total_tokens", "completion_tokens"):
            v = usage.get(k) if isinstance(usage, dict) else None
            current = self.counts[k]
            self.counts[k] = current + v if current is not None and type(v) is int and v >= 0 else None


GUIDANCE = ("Host budget status is informational, not source evidence. "
            "At high or critical urgency, prioritize the required fix, verification or structured report. "
            "Avoid optional exploration and redundant calls. Never skip mandatory checks or claim success without evidence.")


def budget_messages(messages, status):
    """Only a transient copy; preserve original history and role/tool ordering."""
    updated = list(messages)
    for index in range(len(updated) - 1, -1, -1):
        message = updated[index]
        if message.get("role") in ("user", "tool") and isinstance(message.get("content"), str):
            updated[index] = {**message, "content": message["content"] +
                              "\n\nFRAMEWORK_BUDGET (host status): " +
                              json.dumps(status, ensure_ascii=False, separators=(",", ":")) +
                              "\n" + GUIDANCE}
            break
    return updated


class BudgetedBackend:
    def __init__(self, backend, context, config):
        self.backend, self.context, self.config = backend, context, config

    def __getattr__(self, name):
        return getattr(self.backend, name)

    def generate(self, messages, tools=None):
        status = self.context.status(self.config)
        if status is None:
            return self.backend.generate(messages=messages, tools=tools)
        model_messages, context_stats = self.context.context_manager.prepare(messages)
        if context_stats["enabled"]:
            if self.context.logger is not None:
                self.context.logger.emit("agent_context_status", **context_stats)
            if context_stats["compacted_messages"] or context_stats["soft_limit_exceeded"]:
                status["context"] = context_stats
        if any(m.get("role") in ("user", "tool") and isinstance(m.get("content"), str) for m in messages):
            notices = self.context.progress.before_model()
            if notices:
                status["progress_warnings"] = notices
        if self.context.logger is not None:
            self.context.logger.emit("agent_budget_status", **status)
        self.context.counts["iterations"] += 1
        response = self.backend.generate(messages=budget_messages(model_messages, status), tools=tools)
        self.context.response(response)
        return response


class BudgetedRegistry:
    def __init__(self, registry, context):
        self.registry, self.context = registry, context

    def __getattr__(self, name):
        return getattr(self.registry, name)

    def execute_tool_call(self, tool_call):
        if self.context.phase is not None:
            self.context.counts["tool_calls"] += 1
        result = self.registry.execute_tool_call(tool_call)
        if self.context.phase is not None:
            self.context.progress.observe(tool_call, result)
        return result
