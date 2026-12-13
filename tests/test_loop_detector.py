from types import SimpleNamespace

import pytest

from backends.loop_detector import GenerationLoopError, GenerationRecovery, LoopDetector

PARAGRAPH = ('Actually, maybe the issue is the field access on a reference to a Box. '
             'The first field already contains an integer, and the next field access fails. '
             'Let me reconsider the same compiler error again. ')


def test_repeated_paragraph():
    detector = LoopDetector()
    with pytest.raises(GenerationLoopError):
        detector.feed(PARAGRAPH * 4)


def test_stream_chunks():
    detector = LoopDetector()
    text = 'initial context\n' + PARAGRAPH * 4
    with pytest.raises(GenerationLoopError):
        for char in text:
            detector.feed(char)


def test_two_repetitions_allowed():
    detector = LoopDetector()
    detector.feed(PARAGRAPH * 2)
    detector.check()


def test_normal_reasoning():
    detector = LoopDetector()
    for i in range(500):
        detector.feed(f'Check unique operation {i}: expected distinct result {i*i+17}.\n')
    detector.check()
    assert len(detector._buffer) <= detector._window_size


def test_final_partial_interval():
    detector = LoopDetector(min_length=120, scan_step=32)
    unit = 'x' * 119 + 'y'
    detector.feed(unit * 3)
    with pytest.raises(GenerationLoopError):
        detector.check()


def test_recovery_success_and_payload_not_mutated():
    recovery = GenerationRecovery()
    calls = []
    payload = {'temperature': .6, 'max_tokens': 8192, 'messages': [{'role': 'user', 'content': 'task'}]}
    def send(request):
        calls.append(request)
        if len(calls) == 1:
            raise GenerationLoopError('loop')
        return SimpleNamespace(finish_reason='tool_calls')
    result = recovery.generate(send, payload)
    assert result.finish_reason == 'tool_calls'
    assert len(calls) == 2 and calls[1]['temperature'] > payload['temperature']
    assert calls[1]['max_tokens'] == 8192 and calls[1]['messages'] == payload['messages']
    assert 'seed' not in payload
    assert recovery.last_stats.retries == 1 and recovery.last_stats.recovered


def test_bounded_recovery():
    recovery = GenerationRecovery(max_retries=2)
    def send(_):
        raise GenerationLoopError('loop')
    with pytest.raises(GenerationLoopError):
        recovery.generate(send, {})
    assert recovery.last_stats.loops_detected == 3
    assert recovery.last_stats.retries == 2 and recovery.last_stats.failed


def test_no_retry_for_other_exception():
    recovery = GenerationRecovery()
    calls = []
    def send(payload):
        calls.append(payload)
        raise RuntimeError('network failure')
    with pytest.raises(RuntimeError, match='network failure'):
        recovery.generate(send, {})
    assert len(calls) == 1 and not recovery.last_stats.retries


def test_truncated_retry_is_not_recovered():
    recovery = GenerationRecovery()
    calls = iter([None, SimpleNamespace(finish_reason='length')])
    def send(_):
        result = next(calls)
        if result is None:
            raise GenerationLoopError('loop')
        return result
    recovery.generate(send, {})
    assert recovery.last_stats.failed and not recovery.last_stats.recovered


def test_stats_reset():
    recovery = GenerationRecovery(max_retries=0)
    def fail(_):
        raise GenerationLoopError('loop')
    with pytest.raises(GenerationLoopError):
        recovery.generate(fail, {})
    recovery.generate(lambda _: SimpleNamespace(finish_reason='stop'), {})
    assert recovery.last_stats.loops_detected == 0
    assert not recovery.last_stats.failed
