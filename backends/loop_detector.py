"""Bounded, exact repetition detection for streamed reasoning, plus safe retries.

A retry must start a fresh request and must not execute any partial tool call.
Only feed reasoning text, never tool arguments or ordinary source code.
"""
from dataclasses import dataclass
from time import monotonic


class GenerationLoopError(RuntimeError):
    """The current stream contains a repeated reasoning sequence."""


class LoopDetector:
    def __init__(self, min_length=120, max_length=4000, repeats=3, scan_step=32):
        if not (32 <= min_length <= max_length <= 16000):
            raise ValueError('Invalid repetition length limits.')
        if not 3 <= repeats <= 6 or not 1 <= scan_step <= min_length:
            raise ValueError('Invalid repetition detection settings.')
        self.min_length = min_length
        self.max_length = max_length
        self.repeats = repeats
        self.scan_step = scan_step
        self._window_size = max_length * repeats + scan_step
        self._buffer = ''
        self._pending = 0

    def feed(self, text: str) -> None:
        """Raise immediately on an exact repeated suffix, across chunk boundaries."""
        if not isinstance(text, str):
            raise TypeError('Reasoning delta must be a string.')
        pos = 0
        while pos < len(text):
            size = min(self.scan_step - self._pending, len(text) - pos)
            self._buffer = (self._buffer + text[pos:pos + size])[-self._window_size:]
            self._pending += size
            pos += size
            if self._pending == self.scan_step:
                self._pending = 0
                self.check()

    def check(self) -> None:
        """Also call at stream completion to inspect the last partial interval."""
        buf = self._buffer
        max_period = min(self.max_length, len(buf) // self.repeats)
        if max_period < self.min_length:
            return
        # Any exact periodic suffix must repeat its final anchor at distance p.
        anchor = buf[-32:]
        end = len(buf) - 32
        lo = max(0, end - max_period)
        hi = end - self.min_length + 32
        while hi >= lo + 32:
            match = buf.rfind(anchor, lo, hi)
            if match < 0:
                return
            period = end - match
            unit = buf[-period:]
            if buf[-period * self.repeats:] == unit * self.repeats:
                # Avoid including generated text in the exception/log.
                raise GenerationLoopError(
                    f'Reasoning sequence repeated {self.repeats} times '
                    f'(period {period} characters).'
                )
            hi = match + 31


@dataclass
class RecoveryStats:
    loops_detected: int = 0
    retries: int = 0
    recovered: bool = False
    failed: bool = False
    discarded_wall_seconds: float = 0.0

    def to_dict(self):
        return {
            'loops_detected': self.loops_detected,
            'retries': self.retries,
            'recovered': self.recovered,
            'failed': self.failed,
            'discarded_wall_seconds': round(self.discarded_wall_seconds, 6),
        }


class GenerationRecovery:
    """Sequential request recovery; do not share across concurrent requests."""
    def __init__(self, max_retries=1):
        if type(max_retries) is not int or not 0 <= max_retries <= 2:
            raise ValueError('max_retries must be 0, 1 or 2.')
        self.max_retries = max_retries
        self.last_stats = RecoveryStats()

    def generate(self, send, payload, *, on_retry=None):
        self.last_stats = stats = RecoveryStats()
        for attempt in range(self.max_retries + 1):
            request = dict(payload)
            if attempt:
                request['temperature'] = min(1.0, max(0.7, float(payload.get('temperature', 0.6)) + 0.1 * attempt))
                request['dry_multiplier'] = max(1.0, float(payload.get('dry_multiplier', 0.0)))
                # A fresh random seed rather than repeating an explicitly fixed seed.
                request['seed'] = -1
            start = monotonic()
            try:
                result = send(request)
            except GenerationLoopError:
                stats.loops_detected += 1
                stats.discarded_wall_seconds += monotonic() - start
                if attempt >= self.max_retries:
                    stats.failed = True
                    raise
                stats.retries += 1
                message = 'Reasoning loop detected; discarding stream and retrying.'
                if on_retry is not None:
                    on_retry(message)
                else:
                    print(f'\n[{message}]', flush=True)
                continue
            except BaseException:
                if stats.loops_detected:
                    stats.failed = True
                raise
            # A length-truncated response is not a successful recovery.
            if stats.loops_detected:
                stats.recovered = getattr(result, 'finish_reason', None) in ('stop', 'tool_calls')
                stats.failed = not stats.recovered
            return result
