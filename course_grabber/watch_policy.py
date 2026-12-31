"""Display-only watch snapshots; never start, stop or authorize a monitor."""
import math


DEFAULT_FOCUS_AFTER_SECONDS = 300.0


def _duration(value, field):
    if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
        raise ValueError(f'{field} must be a finite nonnegative number')
    return float(value)


def watch_snapshot(*, run_id=None, mode='interactive', active=False,
                   elapsed_seconds=0.0, reason=None,
                   focus_after_seconds=DEFAULT_FOCUS_AFTER_SECONDS):
    """Project core-owned run state into a display suggestion.

    The caller computes elapsed time with its monotonic clock and freezes it
    after the last task stops. Appends and context refreshes keep the same run.
    Reason is an existing sanitized code, not a new diagnosis or raw exception.
    A frontend may suppress Focus for an account/run after a manual exit; this
    suggestion is never permission to submit, resume or replay an operation.
    """
    if mode not in ('interactive', 'long'):
        raise ValueError('mode must be interactive or long')
    if run_id is not None and (not isinstance(run_id, str) or not run_id.strip()):
        raise ValueError('run_id must be a nonempty string or None')
    if type(active) is not bool:
        raise ValueError('active must be a boolean')
    if active and run_id is None:
        raise ValueError('an active watch requires a run_id')
    if reason is not None and not isinstance(reason, str):
        raise ValueError('reason must be a sanitized code or None')
    elapsed = _duration(elapsed_seconds, 'elapsed_seconds')
    threshold = _duration(focus_after_seconds, 'focus_after_seconds')
    return {
        'run_id': run_id,
        'mode': mode,
        'active': active,
        'elapsed_seconds': elapsed,
        'reason': reason,
        'focus_due': bool(active and mode == 'long' and elapsed >= threshold),
    }
