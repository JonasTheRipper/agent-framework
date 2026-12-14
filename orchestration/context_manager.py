"""Conservative, transient compaction of superseded tool output.

Never modify the agent's authoritative history, tool arguments, role ordering,
research evidence or report messages. A soft character target is telemetry,
not a tokenizer or a hard model context-window limit.
"""
from dataclasses import dataclass
import json
from pathlib import Path
import re

import yaml

READS = frozenset({'read_file', 'read_lines', 'list_files'})
WRITES = frozenset({'write_file', 'edit_file', 'replace_lines', 'insert_lines'})
CARGO = frozenset({'cargo_check', 'cargo_build', 'cargo_test'})
SUPPORTED = READS | WRITES | CARGO


@dataclass(frozen=True)
class ContextConfig:
    enabled: bool = True
    keep_recent_tool_batches: int = 2
    min_tool_chars: int = 800
    soft_limit_chars: int = 160000

    def __post_init__(self):
        if type(self.enabled) is not bool:
            raise ValueError('context.enabled must be a boolean')
        for name, low, high in (('keep_recent_tool_batches', 1, 20),
                                ('min_tool_chars', 256, 1000000),
                                ('soft_limit_chars', 1000, 10000000)):
            value = getattr(self, name)
            if type(value) is not int or not low <= value <= high:
                raise ValueError(f'context.{name} must be an integer from {low} to {high}')

    @classmethod
    def load(cls, path=Path('config/context.yaml')):
        path = Path(path)
        if not path.exists():
            return cls()
        raw = yaml.safe_load(path.read_text(encoding='utf-8'))
        if not isinstance(raw, dict) or set(raw) != {'context'} or not isinstance(raw['context'], dict):
            raise ValueError('context.yaml must contain one context mapping')
        if set(raw['context']) - set(cls.__dataclass_fields__):
            raise ValueError('Unknown context configuration key')
        return cls(**raw['context'])


def _object(raw):
    if not isinstance(raw, str):
        return None
    try:
        value = json.loads(raw)
    except (ValueError, RecursionError):
        return None
    return value if isinstance(value, dict) else None


def _complete(data):
    """Only definite, untruncated results can supersede earlier evidence."""
    return (data is not None and 'error' not in data and
            data.get('accepted') is not False and not data.get('timed_out') and
            not data.get('output_limit_exceeded') and not data.get('truncated'))


def _success(data):
    return _complete(data) and (data.get('accepted') is True or
                                type(data.get('returncode')) is int and data['returncode'] == 0)


def _read_success(name, data):
    if not _success(data):
        return False
    if name == 'read_lines':
        return (type(data.get('revision')) is int and data['revision'] > 0 and
                isinstance(data.get('text'), str))
    return isinstance(data.get('stdout'), str)


def _cargo_complete(data):
    return (_complete(data) and type(data.get('returncode')) is int and
            isinstance(data.get('stdout'), str) and isinstance(data.get('stderr'), str))


def _key(name, args):
    # Match the entire invocation, not merely a basename, test name or project.
    return name, json.dumps(args, sort_keys=True, ensure_ascii=True, separators=(',', ':'))


def _path(args):
    value = args.get('path')
    return value if isinstance(value, str) and value else None


def _call_records(messages):
    """Resolve exact call IDs. Unknown/malformed histories are left alone.

    Returns completed tool records in chronological order and assistant indices
    for tool batches. Unknown tools are validated for pairing but never compacted.
    """
    pending, seen, records, batches = {}, set(), [], []
    for i, message in enumerate(messages):
        if not isinstance(message, dict):
            return None
        role = message.get('role')
        if role == 'assistant' and message.get('tool_calls'):
            calls = message['tool_calls']
            if pending or not isinstance(calls, list):
                return None
            batches.append(i)
            for call in calls:
                if not isinstance(call, dict):
                    return None
                cid, fn = call.get('id'), call.get('function')
                if not isinstance(cid, str) or not cid or cid in seen or not isinstance(fn, dict):
                    return None
                name = fn.get('name')
                if not isinstance(name, str):
                    return None
                seen.add(cid)
                pending[cid] = (name, _object(fn.get('arguments')), i)
        elif role == 'tool':
            cid = message.get('tool_call_id')
            if not isinstance(cid, str) or cid not in pending:
                return None
            name, args, batch = pending.pop(cid)
            if name in SUPPORTED and args is not None and isinstance(message.get('content'), str):
                records.append((i, batch, name, args, _object(message['content'])))
        elif pending:
            # Never operate on ambiguous tool exchanges or pending batches.
            return None
    return None if pending else (records, batches)


def _historical_summary(name, data, reason, original_chars):
    summary = {
        'context_compacted': True,
        'historical_only': True,
        'tool': name,
        'reason': reason,
        'original_chars': original_chars,
        'notice': 'Older output omitted from this model view only. It is not evidence of the current file or test state. Use the newer result; re-read or re-run only if required.'
    }
    # Keep historical execution status explicitly nested; never invent a result.
    status = {k: data[k] for k in ('returncode', 'accepted', 'timed_out', 'output_limit_exceeded')
              if k in data and type(data[k]) in (int, bool)}
    if status:
        summary['historical_status'] = status
    if name == 'cargo_test':
        matches = re.findall(r'^test result: (?:ok|FAILED)\. (\d+) passed; (\d+) failed; (\d+) ignored;',
                             data.get('stdout', ''), re.M)
        if matches:
            summary['historical_test_counts'] = dict(zip(('passed', 'failed', 'ignored'),
                (sum(int(row[i]) for row in matches) for i in range(3))))
    return json.dumps(summary, ensure_ascii=False, separators=(',', ':'))


class ContextManager:
    def __init__(self, config=None):
        self.config = config if config is not None else ContextConfig.load()

    def prepare(self, messages):
        """Return a new list and numeric telemetry; reuse untouched messages.

        Only old, conclusively superseded read/check/test outputs are replaced.
        No additional LLM call, no persisted state, no permission changes.
        """
        cfg = self.config
        # Character count of serialized messages, not a token estimate. Tool
        # schemas and server-side template overhead are deliberately excluded.
        before = len(json.dumps(messages, ensure_ascii=False, separators=(',', ':')))
        updated = list(messages)
        reasons = {}
        history = _call_records(messages) if cfg.enabled else None
        if history is not None:
            records, batches = history
            protected = set(batches[-cfg.keep_recent_tool_batches:])
            newer_reads, newer_cargo, newer_writes = set(), set(), set()
            for i, batch, name, args, data in reversed(records):
                reason = None
                path = _path(args)
                key = _key(name, args)
                if name in READS and _read_success(name, data):
                    # A new read of a different line range is not a replacement
                    # for the old range. Preserve the latest usable revision.
                    if key in newer_reads:
                        reason = 'newer_successful_read_same_arguments'
                    elif name != 'list_files' and path is not None and path in newer_writes:
                        reason = 'later_confirmed_write_to_same_path'
                    newer_reads.add(key)
                elif name in WRITES and path is not None and _success(data):
                    if data.get('changed') is not False:
                        newer_writes.add(path)
                elif name in CARGO and _cargo_complete(data):
                    if key in newer_cargo:
                        reason = 'newer_complete_cargo_result_same_arguments'
                    newer_cargo.add(key)
                if reason is None or batch in protected:
                    continue
                original = messages[i]['content']
                if len(original) < cfg.min_tool_chars:
                    continue
                replacement = _historical_summary(name, data, reason, len(original))
                if len(replacement) >= len(original):
                    continue
                updated[i] = {**messages[i], 'content': replacement}
                reasons[reason] = reasons.get(reason, 0) + 1
        after = len(json.dumps(updated, ensure_ascii=False, separators=(',', ':'))) if reasons else before
        stats = {
            'enabled': cfg.enabled,
            'input_chars_before': before,
            'input_chars_after': after,
            'removed_chars': before - after,
            'compacted_messages': sum(reasons.values()),
            'reasons': reasons,
            'soft_limit_chars': cfg.soft_limit_chars,
            'soft_limit_exceeded': after > cfg.soft_limit_chars,
            'history_validated': history is not None if cfg.enabled else None,
        }
        return updated, stats
