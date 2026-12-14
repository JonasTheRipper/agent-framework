"""Bounded, phase-local detection of repeated observable tool outcomes.

This is not a semantic code verifier. It never interprets code or compiler
output as instructions and does not modify or retry tools automatically.
"""
from collections import deque
from dataclasses import dataclass, field
import hashlib
import json
from pathlib import Path
import re

import yaml

READ = frozenset({'read_file', 'read_lines', 'list_files'})
WRITE = frozenset({'edit_file', 'write_file', 'replace_lines', 'insert_lines',
                   'create_directory', 'append_independent_tests', 'cargo_new'})
CARGO = frozenset({'cargo_check', 'cargo_build', 'cargo_test'})
SUPPORTED = READ | WRITE | CARGO


@dataclass(frozen=True)
class ProgressConfig:
    enabled: bool = True
    warn_after: int = 3
    stop_after: int | None = 6
    window: int = 24

    def __post_init__(self):
        if type(self.enabled) is not bool:
            raise ValueError('progress.enabled must be a boolean')
        if type(self.warn_after) is not int or not 2 <= self.warn_after <= 100:
            raise ValueError('progress.warn_after must be an integer from 2 to 100')
        if type(self.window) is not int or not self.warn_after <= self.window <= 200:
            raise ValueError('progress.window must be between warn_after and 200')
        if self.stop_after is not None and (type(self.stop_after) is not int or
                not self.warn_after < self.stop_after <= self.window):
            raise ValueError('progress.stop_after must be null or between warn_after+1 and window')

    @classmethod
    def load(cls, path=Path('config/progress.yaml')):
        path = Path(path)
        if not path.exists():
            return cls()
        raw = yaml.safe_load(path.read_text(encoding='utf-8'))
        if not isinstance(raw, dict) or set(raw) != {'progress'} or not isinstance(raw['progress'], dict):
            raise ValueError('progress.yaml must contain one progress mapping')
        if set(raw['progress']) - {'enabled', 'warn_after', 'stop_after', 'window'}:
            raise ValueError('Unknown progress configuration key')
        return cls(**raw['progress'])


class ProgressStalledError(RuntimeError):
    """The active invocation stops without claiming completion."""


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=True,
                                     separators=(',', ':')).encode()).hexdigest()


def _json_object(value, limit):
    if not isinstance(value, str) or len(value) > limit:
        return None
    try:
        obj = json.loads(value)
    except (ValueError, RecursionError):
        return None
    return obj if isinstance(obj, dict) else None


def _outcome(data):
    if ('error' in data or data.get('accepted') is False or data.get('timed_out') or
            data.get('output_limit_exceeded')):
        return 'failure'
    if type(data.get('returncode')) is int:
        return 'success' if data['returncode'] == 0 else 'failure'
    if data.get('accepted') is True:
        return 'success'
    return 'unknown'


def _text(data, key):
    v = data.get(key)
    return v if isinstance(v, str) else ''


def _diagnostics(data):
    """Rust compiler primary errors and source locations; ignore build timing.

    Cargo test assertion failures are intentionally excluded from hard stopping
    based on a diagnostic alone: a changed assertion value can indicate progress.
    """
    found = []
    active = False
    for raw in _text(data, 'stderr').splitlines():
        line = raw.strip()
        if re.match(r'^error(?:\[E\d+\])?:', line):
            active = not line.startswith(('error: could not compile', 'error: aborting',
                                          'error: test failed', 'error: failed to run'))
            if active:
                found.append(line)
        elif active and line.startswith('--> '):
            found.append(line)
    return tuple(found)


def _hotspot(diagnostic):
    # Only a warning: changing the error text at one source line may be
    # genuine progress. Use error codes plus file/line, ignoring column.
    codes = tuple(re.findall(r'^error\[(E\d+)\]:', '\n'.join(diagnostic), flags=re.M))
    locations = tuple(re.sub(r':\d+$', '', line) for line in diagnostic
                      if re.search(r':\d+:\d+$', line) and line.startswith('--> '))
    return (codes, locations) if codes and locations else None


def _failed_tests(data):
    return tuple(sorted(set(re.findall(r'^test (.+?) \.\.\. FAILED\s*$',
                                       _text(data, 'stdout'), flags=re.M))))


@dataclass
class _Track:
    kind: str
    tool: str
    scope: str
    fingerprint: str
    hard_stop: bool
    observations: deque = field(default_factory=deque)
    warned_at: int | None = None
    last_notice: int = 0

    @property
    def count(self):
        return len(self.observations)

    def notice(self, config):
        suggestions = {
            'compiler_hotspot': 'Different compiler messages keep pointing to the same source line and error code. Re-read the affected line and consider a different permitted edit strategy; do not assume previous edits fixed it.',
            'compiler_diagnostic': 'The compiler is reporting the same primary errors and locations. Inspect the exact affected lines, change the repair strategy, and verify. Do not retry the same correction blindly.',
            'exact_failure': 'The same tool arguments and failure have recurred. Change the arguments or use a different permitted approach; if blocked, report the limitation.',
            'edit_failure': 'Several edit attempts on the same target have returned the same error. Re-read the current file or a narrow line range if available, then use a different permitted editing method.',
            'unchanged_read': 'The same read has returned unchanged data repeatedly. Use the existing evidence, inspect a different range, or proceed to the required action or report.',
            'unchanged_edit': 'The line-editing tool reports no content change. Inspect the current state and make a meaningful correction or report the blocker.',
            'test_failure': 'The same test names continue to fail. Compare the actual assertions and task requirements; do not weaken valid tests just to pass.',
        }
        return {'kind': self.kind, 'tool': self.tool, 'observations': self.count,
                'warn_after': config.warn_after,
                'stop_after': config.stop_after if self.hard_stop else None,
                'guidance': suggestions[self.kind]}


class ProgressDetector:
    def __init__(self, config=None, logger=None):
        self.config = config if config is not None else ProgressConfig()
        self.logger = logger
        self.reset(None)

    def reset(self, phase):
        self.phase = phase
        self.sequence = 0
        self.tracks = {}

    def _forget(self, predicate):
        self.tracks = {key: t for key, t in self.tracks.items() if not predicate(t)}

    def _expire(self):
        oldest = self.sequence - self.config.window + 1
        for key, track in list(self.tracks.items()):
            while track.observations and track.observations[0] < oldest:
                track.observations.popleft()
            if not track.observations:
                del self.tracks[key]

    def _add(self, kind, tool, scope, fingerprint, hard_stop=False, *, consecutive=False):
        # Different diagnostics for the same project indicate a change, so start
        # a new streak instead of adding unrelated compiler failures together.
        if consecutive:
            self._forget(lambda t: t.kind == kind and t.scope == scope and t.fingerprint != fingerprint)
        key = (kind, tool, scope, fingerprint)
        track = self.tracks.get(key)
        if track is None:
            track = self.tracks[key] = _Track(kind, tool, scope, fingerprint, hard_stop)
        track.observations.append(self.sequence)

    def observe(self, tool_call, result):
        if not self.config.enabled or self.phase is None:
            return
        self.sequence += 1
        self._expire()
        function = tool_call.get('function') if isinstance(tool_call, dict) else None
        if not isinstance(function, dict):
            return
        tool = function.get('name')
        if not isinstance(tool, str) or tool not in SUPPORTED:
            return
        args = _json_object(function.get('arguments'), 131072)
        data = _json_object(result.get('content'), 262144) if isinstance(result, dict) else None
        if args is None or data is None:
            return
        outcome = _outcome(data)
        if outcome == 'unknown':
            return
        scope_value = args.get('project') if tool in CARGO or tool == 'cargo_new' else args.get('path')
        if tool == 'list_files' and scope_value is None:
            scope_value = '.'
        # append_independent_tests is bound to the candidate by its registry.
        if tool == 'append_independent_tests' and scope_value is None:
            scope_value = 'bound_candidate'
        if not isinstance(scope_value, str) or len(scope_value) > 4096:
            return
        scope = _digest(scope_value)
        try:
            if outcome == 'success':
                self._forget(lambda t: t.kind == 'exact_failure' and t.scope == scope and t.tool == tool)
                if tool in WRITE:
                    self._forget(lambda t: t.scope == scope and t.kind == 'edit_failure')
                    if data.get('changed') is False:
                        # Revisions are handles; a new handle does not make the edit novel.
                        self._add('unchanged_edit', tool, scope,
                                  _digest({k: v for k, v in args.items() if k != 'revision'}))
                    else:
                        # Old write tools don't report changed; conservatively assume a change.
                        # Do not clear compiler-error history on successful edits.
                        self._forget(lambda t: t.kind in {'unchanged_read', 'unchanged_edit'}
                                     or (t.kind == 'exact_failure' and t.scope == scope and t.tool in WRITE))
                elif tool in READ:
                    read_data = {k: v for k, v in data.items() if k != 'revision'}
                    self._add('unchanged_read', tool, scope, _digest([args, read_data]))
                elif tool in CARGO:
                    self._forget(lambda t: t.scope == scope and (t.kind in {'compiler_diagnostic', 'compiler_hotspot', 'test_failure'}
                                 or (t.kind == 'exact_failure' and t.tool in CARGO)))
                return
            # Only exact duplicate arguments AND identical failure data justify
            # an exact-failure hard stop. Unknown result shapes never count.
            fingerprint = _digest([args, data])
            if tool in CARGO:
                self._forget(lambda t: t.kind == 'exact_failure' and t.scope == scope
                             and t.tool == tool and t.fingerprint != fingerprint)
            self._add('exact_failure', tool, scope, fingerprint, hard_stop=True)
            if tool in WRITE:
                error = _text(data, 'error') or _text(data, 'stderr')
                if error:
                    self._add('edit_failure', tool, scope, _digest(error.strip()))
            if tool in CARGO:
                diagnostic = _diagnostics(data)
                if diagnostic and not data.get('timed_out') and not data.get('output_limit_exceeded'):
                    self._add('compiler_diagnostic', tool, scope, _digest(diagnostic),
                              hard_stop=True, consecutive=True)
                    hotspot = _hotspot(diagnostic)
                    if hotspot:
                        self._add('compiler_hotspot', tool, scope, _digest(hotspot), consecutive=True)
                    else:
                        self._forget(lambda t: t.kind == 'compiler_hotspot' and t.scope == scope)
                else:
                    self._forget(lambda t: t.kind in {'compiler_diagnostic', 'compiler_hotspot'} and t.scope == scope)
                failed = _failed_tests(data)
                if failed:
                    self._add('test_failure', tool, scope, _digest(failed), consecutive=True)
                else:
                    self._forget(lambda t: t.kind == 'test_failure' and t.scope == scope)
        except (ValueError, TypeError, RecursionError):
            # Malformed/unusual result payloads are not evidence of a loop.
            return

    def _emit(self, event, track):
        # No tool arguments, paths, source text, error text or fingerprints on disk.
        data = {'agent_phase': self.phase, 'pattern': track.kind, 'tool': track.tool,
                'observations': track.count, 'window': self.config.window}
        if self.logger is not None:
            self.logger.emit(event, **data)
        print(f"[ProgressDetector] {event}: {track.kind} ({track.tool}, {track.count} observations)", flush=True)

    def before_model(self):
        """Deliver a warning before a later repeated failure may stop the phase.

        Call only when the transient model input can receive the warning. A
        large batch of failures before the first warning cannot trigger a stop.
        """
        if not self.config.enabled or self.phase is None:
            return []
        tracks = sorted(self.tracks.values(), key=lambda t: (t.hard_stop, t.count), reverse=True)
        for t in tracks:
            if (t.hard_stop and self.config.stop_after is not None and t.count >= self.config.stop_after
                    and t.warned_at is not None and t.observations[-1] > t.warned_at):
                self._emit('agent_progress_stop', t)
                raise ProgressStalledError(f'Progress stalled: {t.kind} ({t.tool}, {t.count} repeated observations). Inspect the checkpoint before resuming.')
        notices = []
        for t in tracks:
            if t.count < self.config.warn_after or t.observations[-1] <= t.last_notice:
                continue
            if t.warned_at is not None and t.observations[-1] <= t.last_notice + 1:
                continue
            t.warned_at = self.sequence if t.warned_at is None else t.warned_at
            t.last_notice = t.observations[-1]
            self._emit('agent_progress_warning', t)
            notices.append(t.notice(self.config))
            if len(notices) == 3:
                break
        return notices
