"""Transient context compaction; real history structure, simulated backend."""
import copy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from enable_context_manager import instrument, install
from orchestration.context_manager import ContextConfig, ContextManager
from orchestration.supervisor_budget import BudgetContext, BudgetedBackend


P = 'crate/src/lib.rs'
Q = 'crate/tests/test.rs'
TEXT = 'fn example() { let x = 1; }\n' * 180


def history():
    return [{'role': 'system', 'content': 'private system'},
            {'role': 'user', 'content': 'private task'}]


def batch(msgs, *tools):
    """tools are (name, args, data); return the corresponding result indices."""
    calls = []
    for i, (name, args, data) in enumerate(tools):
        calls.append({'id': f'call_{len(msgs)}_{i}', 'type': 'function',
                      'function': {'name': name, 'arguments': json.dumps(args)}})
    msgs.append({'role': 'assistant', 'content': None, 'reasoning_content': 'private reasoning', 'tool_calls': calls})
    indices = []
    for call, (_, _, data) in zip(calls, tools):
        indices.append(len(msgs))
        msgs.append({'role': 'tool', 'tool_call_id': call['id'], 'content': json.dumps(data)})
    return indices


def read(path=P, text=TEXT, **flags):
    return 'read_file', {'path': path}, {'returncode': 0, 'stdout': text, 'stderr': '', **flags}


def lines(path=P, revision=1, start=1, end=50, text=TEXT):
    return 'read_lines', {'path': path, 'start_line': start, 'end_line': end}, {
        'accepted': True, 'path': path, 'revision': revision, 'text': text,
        'start_line': start, 'end_line': end, 'total_lines': 300}


def write(path=P, **flags):
    return 'edit_file', {'path': path, 'old_content': 'a', 'new_content': 'b'}, {
        'returncode': 0, 'stdout': 'File edited successfully.', **flags}


def cargo(project='crate', tool='cargo_test', code=0, **flags):
    return tool, {'project': project}, {'returncode': code, 'stdout': (
        'test result: ok. 26 passed; 0 failed; 0 ignored; 0 measured;\n'
        'test result: FAILED. 5 passed; 1 failed; 0 ignored; 0 measured;\n' + TEXT),
        'stderr': 'error[E0599]: no method found\n' + TEXT, **flags}


def other(name='request_research'):
    return name, {'question': 'private research question'}, {'accepted': True, 'summary': TEXT}


def prep(msgs, **kw):
    cfg = ContextConfig(**{'keep_recent_tool_batches': 1, **kw})
    original = copy.deepcopy(msgs)
    updated, stats = ContextManager(cfg).prepare(msgs)
    assert msgs == original
    assert len(updated) == len(msgs)
    for a, b in zip(msgs, updated):
        assert a.get('role') == b.get('role')
        assert a.get('tool_call_id') == b.get('tool_call_id')
        if a['role'] != 'tool':
            assert a == b
    assert stats['removed_chars'] == stats['input_chars_before'] - stats['input_chars_after']
    assert stats['removed_chars'] >= 0
    return updated, stats


def compacted(msgs, idx):
    return json.loads(msgs[idx]['content']).get('context_compacted', False)


def test_new_read_supersedes_old_without_mutating_history():
    h = history(); old, = batch(h, read()); new, = batch(h, read(text=TEXT+'new'))
    out, s = prep(h)
    assert compacted(out, old) and out[new] == h[new]
    assert json.loads(out[old]['content'])['historical_only'] is True
    assert s['compacted_messages'] == 1 and s['removed_chars'] > 4000
    assert s['reasons'] == {'newer_successful_read_same_arguments': 1}


def test_recent_batches_protected_including_multiple_results():
    h = history(); a, b = batch(h, read(), read(Q)); c, d = batch(h, read(), read(Q))
    out, s = prep(h, keep_recent_tool_batches=2)
    assert h == out and s['compacted_messages'] == 0
    batch(h, other()); out, s = prep(h, keep_recent_tool_batches=2)
    assert compacted(out, a) and compacted(out, b)
    assert out[c] == h[c] and out[d] == h[d]


def test_old_read_after_write_is_historical_even_without_reread():
    h = history(); i, = batch(h, read()); j, = batch(h, write())
    out, s = prep(h)
    assert compacted(out, i) and out[j] == h[j]
    assert s['reasons'] == {'later_confirmed_write_to_same_path': 1}


@pytest.mark.parametrize('flags', [{'returncode': 1}, {'timed_out': True},
                                  {'output_limit_exceeded': True}, {'accepted': False},
                                  {'changed': False}, {'error': 'failure'}])
def test_unconfirmed_write_never_invalidates(flags):
    h = history(); batch(h, read()); batch(h, write(**flags)); assert prep(h)[0] == h


@pytest.mark.parametrize('flags', [{'returncode': 1}, {'timed_out': True},
                                  {'output_limit_exceeded': True}, {'stdout': None}])
def test_failed_or_incomplete_read_never_supersedes(flags):
    h = history(); batch(h, read()); batch(h, read(**flags)); assert prep(h)[0] == h


def test_distinct_paths_and_ranges_retained():
    h = history(); batch(h, read()); batch(h, read(Q)); batch(h, lines(start=1,end=50)); batch(h, lines(start=51,end=100));
    assert prep(h)[0] == h


def test_repeated_line_read_keeps_latest_revision_and_range():
    h = history(); a, = batch(h, lines(revision=1)); b, = batch(h, lines(revision=2));
    out, s = prep(h)
    assert compacted(out, a) and json.loads(out[b]['content'])['revision'] == 2
    assert s['compacted_messages'] == 1


def test_line_edit_invalidation_and_latest_read_retained():
    h = history(); a, = batch(h, lines()); batch(h, ('replace_lines', {'path': P, 'revision': 1}, {'accepted': True, 'changed': True})); b, = batch(h, lines(revision=2, start=51,end=100))
    out, _ = prep(h)
    assert compacted(out, a) and out[b] == h[b]


def test_new_cargo_result_preserves_old_status_counts_and_latest_evidence():
    h = history(); a, = batch(h, cargo(code=101)); b, = batch(h, cargo(code=0)); out, s = prep(h)
    old = json.loads(out[a]['content'])
    assert old['historical_status']['returncode'] == 101
    assert old['historical_test_counts'] == {'passed':31, 'failed':1, 'ignored':0}
    assert 'stdout' not in old and out[b] == h[b]
    assert s['reasons'] == {'newer_complete_cargo_result_same_arguments': 1}


def test_distinct_cargo_commands_projects_and_arguments_retained():
    h = history(); batch(h, cargo()); batch(h, cargo(project='other')); batch(h, cargo(tool='cargo_check')); batch(h, ('cargo_test', {'project':'crate', 'filter':'foo'}, cargo()[2]));
    assert prep(h)[0] == h


@pytest.mark.parametrize('flags', [{'timed_out': True}, {'output_limit_exceeded': True}, {'error':'failure'}, {'stderr':None}])
def test_incomplete_cargo_result_does_not_displace_last_complete_result(flags):
    h = history(); batch(h, cargo()); batch(h, cargo(**flags)); assert prep(h)[0] == h


def test_research_report_and_unknown_tools_remain_verbatim():
    h = history()
    for name in ('request_research', 'submit_test_report', 'search_in_pdf', 'read_pdf_page', 'unknown'):
        batch(h, other(name)); batch(h, other(name))
    assert prep(h)[0] == h


def test_small_outputs_not_replaced_and_large_unsuperseded_context_reported():
    h = history(); batch(h, read(text='short')); batch(h, read(text='short')); batch(h, other());
    out, s = prep(h, soft_limit_chars=1000)
    assert out == h and s['soft_limit_exceeded'] and s['removed_chars'] == 0


@pytest.mark.parametrize('kind', ['missing_call_id','duplicate_id','unmatched_call','bad_args','bad_content'])
def test_malformed_history_does_not_destroy_evidence(kind):
    h = history(); a, = batch(h, read()); b, = batch(h, read());
    if kind == 'missing_call_id': h[b].pop('tool_call_id')
    elif kind == 'duplicate_id': h[b-1]['tool_calls'][0]['id'] = h[a]['tool_call_id']
    elif kind == 'unmatched_call': h.pop()
    elif kind == 'bad_args': h[b-1]['tool_calls'][0]['function']['arguments'] = '{bad'
    elif kind == 'bad_content': h[b]['content'] = 'not JSON'
    out, s = prep(h)
    assert out == h and not s['compacted_messages']


def test_disabled_mode_passthrough():
    h = history(); batch(h, read()); batch(h, read()); out,s = prep(h, enabled=False)
    assert h == out and s['history_validated'] is None and not s['enabled']


@pytest.mark.parametrize('kwargs', [{'enabled':1},{'keep_recent_tool_batches':0}, {'min_tool_chars':10}, {'soft_limit_chars':True}])
def test_config_validation(kwargs):
    with pytest.raises(ValueError): ContextConfig(**kwargs)


def test_yaml_config_validation(tmp_path):
    p = tmp_path/'context.yaml'; p.write_text('context:\n  enabled: false\n')
    assert not ContextConfig.load(p).enabled
    p.write_text('context:\n  unexpected: true\n')
    with pytest.raises(ValueError): ContextConfig.load(p)


def test_integration_one_model_call_and_logs_no_private_content(tmp_path):
    from observability.run_logger import RunLogger
    from observability.instrumentation import ObservedBackend
    logger = RunLogger(); logger.bind(tmp_path,'review')
    context = BudgetContext(logger); context.context_manager = ContextManager(ContextConfig(keep_recent_tool_batches=1))
    context.begin('review', {'review_rounds_remaining':4})
    class Backend:
        def __init__(self): self.calls = []
        def generate(self, messages, tools=None):
            self.calls.append((copy.deepcopy(messages), tools))
            return SimpleNamespace(usage={'total_tokens':120,'completion_tokens':20}, timings={}, finish_reason='stop')
    raw = Backend(); backend = BudgetedBackend(ObservedBackend(raw, logger), context, {'max_iterations':30})
    h = history(); a, = batch(h, read(text=TEXT+' private source')); b, = batch(h, read()); original=copy.deepcopy(h)
    tools = [{'type':'function','function':{'name':'read_file'}}]
    backend.generate(h,tools)
    assert h == original and len(raw.calls) == 1 and raw.calls[0][1] == tools
    out = raw.calls[0][0]; assert compacted(out,a) and 'FRAMEWORK_BUDGET' in out[b]['content']
    assert context.counts['iterations'] == 1 and context.counts['total_tokens'] == 120
    assert 'review_rounds_remaining' in out[b]['content']
    logger.close(); log = (tmp_path/'events.jsonl').read_text()
    assert 'agent_context_status' in log and 'agent_budget_status' in log and 'model_response' in log
    assert all(x not in log for x in ('private task','private system','private reasoning','private source',P))


def test_installer_idempotent_and_prior_installer_compatible():
    from enable_progress_detector import instrument as progress_instrument
    installed = (Path(__file__).resolve().parents[1]/'orchestration/supervisor_budget.py').read_text()
    assert instrument(installed) == installed
    assert progress_instrument(installed) == installed
    with pytest.raises(ValueError): instrument('class BudgetContext: pass\n')
    with pytest.raises(ValueError): instrument(installed.replace('self.context_manager = ContextManager()', 'pass'))


def test_install_check_backup_and_idempotence(tmp_path):
    source = (Path(__file__).resolve().parents[1]/'orchestration/supervisor_budget.py').read_text()
    # Reverse our narrow known patch points to reconstruct the prior adapter.
    start = source.index('        model_messages, context_stats =')
    end = source.index('        if any(m.get("role")',start)
    old = (source[:start]+source[end:]).replace('from .context_manager import ContextManager\n# context-manager:v1\n','').replace('        self.context_manager = ContextManager()\n','').replace('budget_messages(model_messages, status)','budget_messages(messages, status)')
    (tmp_path/'orchestration').mkdir(); (tmp_path/'config').mkdir()
    p=tmp_path/'orchestration/supervisor_budget.py'; p.write_text(old)
    (tmp_path/'orchestration/context_manager.py').write_text('# test')
    (tmp_path/'config/context.yaml').write_text('context: {}')
    assert 'Compatible' in install(tmp_path, check=True) and p.read_text()==old
    assert 'installed' in install(tmp_path) and p.read_text()==source
    assert p.with_name(p.name+'.pre_context_manager').read_text()==old
    assert install(tmp_path)=='Already installed.'
