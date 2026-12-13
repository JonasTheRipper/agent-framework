"""Aggregate completed calls; missing counters are never treated as measured zero."""
from collections import Counter, defaultdict

TOKEN_FIELDS = ('prompt_tokens', 'completion_tokens', 'total_tokens',
                'reasoning_tokens', 'cached_prompt_tokens', 'llama_cache_n')


def aggregate(events):
    groups = defaultdict(list)
    for event in events:
        groups[event.get('phase', 'unknown')].append(event)
    result = summarize(events)
    result['by_phase'] = {}
    for phase, items in groups.items():
        summary = summarize(items)
        for field in ('sessions_started', 'sessions_completed', 'completed_session_wall_seconds'):
            summary.pop(field)
        result['by_phase'][phase] = summary
    result['latest_checkpoint'] = next((e['data'] for e in reversed(events)
                                        if e['type'] == 'checkpoint'), None)
    result['schema_version'] = 1
    return result


def summarize(events):
    types = Counter(e['type'] for e in events)
    responses = [e['data'] for e in events if e['type'] == 'model_response']
    tools = [e['data'] for e in events if e['type'] == 'tool_result']
    tokens = {}
    for field in TOKEN_FIELDS:
        values = [r['tokens'][field] for r in responses if field in r['tokens']]
        tokens[field] = {'sum': sum(values) if values else None,
                         'reported_responses': len(values)}
    timed = [r for r in responses if r.get('predicted_ms', 0) > 0 and 'predicted_n' in r]
    duration = sum(r['predicted_ms'] for r in timed)
    return {
        'sessions_started': types['session_start'],
        'sessions_completed': types['session_end'],
        'completed_session_wall_seconds': round(sum(e['data']['seconds'] for e in events
                                                   if e['type'] == 'session_end'), 6),
        'model_calls_started': types['model_start'],
        'model_responses': types['model_response'],
        'model_exceptions': types['model_exception'],
        'model_calls_without_end': types['model_start'] - types['model_response'] - types['model_exception'],
        'truncated_responses': sum(r.get('finish_reason') == 'length' for r in responses),
        'generation_loops_detected': sum(e['data']['loops_detected'] for e in events if e['type'] == 'generation_recovery'),
        'generation_retries': sum(e['data']['retries'] for e in events if e['type'] == 'generation_recovery'),
        'generation_recovery_successes': sum(e['data']['recovered'] for e in events if e['type'] == 'generation_recovery'),
        'generation_recovery_failures': sum(e['data']['failed'] for e in events if e['type'] == 'generation_recovery'),
        'generation_discarded_wall_seconds': round(sum(e['data']['discarded_wall_seconds'] for e in events if e['type'] == 'generation_recovery'), 6),
        'tokens': tokens,
        'generation_tokens_per_second': round(1000 * sum(r['predicted_n'] for r in timed) / duration, 3) if duration else None,
        'model_wall_seconds': round(sum(e['data']['seconds'] for e in events if e['type'] in {'model_response','model_exception'}), 6),
        'tool_calls_started': types['tool_start'],
        'tool_results': types['tool_result'],
        'tool_exceptions': types['tool_exception'],
        'tool_calls_without_end': types['tool_start'] - types['tool_result'] - types['tool_exception'],
        'tool_non_success': sum(t['outcome'] == 'non_success' for t in tools),
        'tool_unknown_outcome': sum(t['outcome'] == 'unknown' for t in tools),
        'tool_calls_by_name': dict(Counter(e['data']['name'] for e in events if e['type'] == 'tool_start')),
        'tool_wall_seconds': round(sum(e['data']['seconds'] for e in events if e['type'] in {'tool_result','tool_exception'}), 6),
    }
