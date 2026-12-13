import json
from types import SimpleNamespace

import pytest

from observability.checkpoints import ObservedCheckpointManager
from observability.instrumentation import ObservedBackend, ObservedToolRegistry
from observability.run_logger import RunLogger
from enable_observability import instrument, REPLACEMENTS


def read_metrics(path):
    return json.loads((path / 'metrics.json').read_text())


class Backend:
    stream = True

    def generate(self, messages, tools=None):
        return SimpleNamespace(usage={'prompt_tokens': 100, 'completion_tokens': 20, 'total_tokens': 120,
                                      'prompt_tokens_details': {'cached_tokens': 80}},
                               timings={'predicted_n': 20, 'predicted_ms': 500, 'cache_n': 90},
                               finish_reason='length', message={'content': 'private response'})


class Registry:
    def execute_tool_call(self, call):
        return {'role': 'tool', 'content': json.dumps({'returncode': 101, 'stdout': 'private source'})}


def test_model_and_tool_metrics(tmp_path):
    log = RunLogger()
    log.bind(tmp_path, 'review_running')
    backend = ObservedBackend(Backend(), log)
    assert backend.stream is True
    assert backend.generate([{'content': 'private prompt'}]).finish_reason == 'length'
    registry = ObservedToolRegistry(Registry(), log)
    result = registry.execute_tool_call({'function': {'name': 'cargo_test', 'arguments': 'private argument'}})
    assert json.loads(result['content'])['returncode'] == 101
    log.close()
    m = read_metrics(tmp_path)
    assert m['model_responses'] == m['tool_results'] == 1
    assert m['truncated_responses'] == m['tool_non_success'] == 1
    assert m['generation_tokens_per_second'] == 40
    assert m['tokens']['reasoning_tokens']['sum'] is None
    assert m['tokens']['cached_prompt_tokens']['sum'] == 80
    assert m['tokens']['llama_cache_n']['sum'] == 90
    assert m['tokens']['total_tokens']['sum'] == 120
    assert m['by_phase']['review_running']['model_responses'] == 1
    assert 'private' not in (tmp_path / 'events.jsonl').read_text()


def test_resume_preserves_counts(tmp_path):
    for _ in range(2):
        log = RunLogger()
        log.bind(tmp_path)
        ObservedBackend(Backend(), log).generate([])
        log.close()
    m = read_metrics(tmp_path)
    assert m['sessions_started'] == m['sessions_completed'] == 2
    assert m['tokens']['completion_tokens']['sum'] == 40
    assert m['model_responses'] == 2


def test_exception_propagates(tmp_path):
    class Broken:
        def generate(self, **kwargs):
            raise RuntimeError('private exception')
    log = RunLogger()
    log.bind(tmp_path)
    with pytest.raises(RuntimeError, match='private exception'):
        ObservedBackend(Broken(), log).generate([])
    log.close()
    m = read_metrics(tmp_path)
    assert m['model_exceptions'] == 1
    assert m['model_calls_without_end'] == 0
    assert 'private exception' not in (tmp_path / 'events.jsonl').read_text()


def test_incomplete_event_and_call(tmp_path):
    log = RunLogger()
    log.bind(tmp_path)
    log.emit('model_start', call='interrupted')
    with (tmp_path / 'events.jsonl').open('ab') as file:
        file.write(b'{"partial":')
    next_log = RunLogger()
    next_log.bind(tmp_path)
    next_log.close()
    m = read_metrics(tmp_path)
    assert m['sessions_started'] == 2
    assert m['sessions_completed'] == 1
    assert m['model_calls_without_end'] == 1


def test_checkpoint_integration(tmp_path):
    manager = ObservedCheckpointManager(tmp_path)
    with manager.exclusive():
        state = manager.create({'previous_review': None}, 'private task')
        state['phase'] = 'development_running'
        manager.save(state)
        ObservedBackend(Backend(), manager.logger).generate([])
        state['phase'] = 'finished'
        state['status'] = 'passed'
        manager.save(state)
    path = tmp_path / state['run_id']
    m = read_metrics(path)
    assert m['latest_checkpoint']['status'] == 'passed'
    assert m['by_phase']['development_running']['model_responses'] == 1
    assert 'private task' not in (path / 'events.jsonl').read_text()
    resumed = ObservedCheckpointManager(tmp_path)
    with resumed.exclusive():
        resumed.observe_resume(resumed.load(state['run_id']))
    assert read_metrics(path)['sessions_completed'] == 2


def test_corrupt_log_does_not_stop_backend(tmp_path):
    (tmp_path / 'events.jsonl').write_text('invalid\n')
    log = RunLogger()
    log.bind(tmp_path)
    assert log.disabled
    assert ObservedBackend(Backend(), log).generate([]).finish_reason == 'length'


def test_missing_usage_is_not_zero(tmp_path):
    class Missing:
        def generate(self, **kwargs):
            return SimpleNamespace(usage={}, timings={}, finish_reason='stop')
    log = RunLogger()
    log.bind(tmp_path)
    ObservedBackend(Missing(), log).generate([])
    log.close()
    assert read_metrics(tmp_path)['tokens']['total_tokens'] == {'sum': None, 'reported_responses': 0}


def test_patch_rejects_unknown_launcher():
    with pytest.raises(ValueError):
        instrument('print("not our launcher")\n')
