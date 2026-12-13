"""Transparent adapters for the existing backend and registry interfaces."""
import json
import math
import re
import time
from uuid import uuid4


def _mapping(value):
    return value if isinstance(value, dict) else {}


def _number(value):
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


def response_metrics(response):
    usage = _mapping(getattr(response, 'usage', None))
    timings = _mapping(getattr(response, 'timings', None))
    values = {key: usage.get(key) for key in ('prompt_tokens','completion_tokens','total_tokens')}
    values['reasoning_tokens'] = _mapping(usage.get('completion_tokens_details')).get('reasoning_tokens')
    values['cached_prompt_tokens'] = _mapping(usage.get('prompt_tokens_details')).get('cached_tokens')
    values['llama_cache_n'] = timings.get('cache_n')
    tokens = {k: v for k, v in values.items() if type(v) is int and v >= 0}
    finish = getattr(response, 'finish_reason', None)
    result = {'tokens': tokens, 'finish_reason': finish if finish in ('stop','length','tool_calls','content_filter','function_call') else 'other'}
    result.update({k: timings[k] for k in ('predicted_n','predicted_ms','prompt_n','prompt_ms') if _number(timings.get(k))})
    return result


def tool_outcome(result):
    try:
        data = json.loads(result['content'])
    except (ValueError, KeyError, TypeError):
        return 'unknown'
    if not isinstance(data, dict):
        return 'unknown'
    if ('error' in data or data.get('timed_out') or data.get('output_limit_exceeded')
            or data.get('accepted') is False):
        return 'non_success'
    if type(data.get('returncode')) is int:
        return 'success' if data['returncode'] == 0 else 'non_success'
    if data.get('accepted') is True:
        return 'success'
    return 'unknown'


class ObservedBackend:
    def __init__(self, backend, logger):
        self.backend = backend
        self.logger = logger

    def __getattr__(self, name):
        return getattr(self.backend, name)

    def generate(self, messages, tools=None):
        call = uuid4().hex
        self.logger.emit('model_start', call=call)
        start = time.monotonic()
        try:
            response = self.backend.generate(messages=messages, tools=tools)
        except BaseException as error:
            self.logger.emit('model_exception', call=call, seconds=time.monotonic()-start,
                             exception=type(error).__name__)
            raise
        finally:
            recovery = getattr(self.backend, 'generation_recovery', None)
            if recovery is not None and getattr(self.backend, 'stream', False):
                stats = recovery.last_stats
                if stats.loops_detected:
                    self.logger.emit('generation_recovery', call=call, **stats.to_dict())
        self.logger.emit('model_response', call=call, seconds=time.monotonic()-start,
                         **response_metrics(response))
        return response


class ObservedToolRegistry:
    def __init__(self, registry, logger):
        self.registry = registry
        self.logger = logger

    def __getattr__(self, name):
        return getattr(self.registry, name)

    def execute_tool_call(self, tool_call):
        name = _mapping(_mapping(tool_call).get('function')).get('name')
        if not isinstance(name, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', name):
            name = 'unknown'
        call = uuid4().hex
        self.logger.emit('tool_start', call=call, name=name)
        start = time.monotonic()
        try:
            result = self.registry.execute_tool_call(tool_call)
        except BaseException as error:
            self.logger.emit('tool_exception', call=call, name=name, seconds=time.monotonic()-start,
                             exception=type(error).__name__)
            raise
        self.logger.emit('tool_result', call=call, name=name, seconds=time.monotonic()-start,
                         outcome=tool_outcome(result))
        return result
