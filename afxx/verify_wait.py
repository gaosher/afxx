"""Client-side blocking verification watcher; never submits or changes tasks."""
import math
import sys
import time

from afxx import common
from afxx.afx import platform


def wait_for_verify(c, issue_id, round_no, *, timeout=None):
    platform.validate_issue_id(issue_id)
    common.require(type(round_no) is int and 1 <= round_no <= 999999, 'invalid round number')
    common.require(timeout is None or (type(timeout) in (int, float) and math.isfinite(timeout) and timeout > 0),
                   'timeout must be a positive finite number')
    deadline = None if timeout is None else time.monotonic() + timeout
    latest = None
    try:
        while True:
            # No --wait here: this watcher owns the polling cadence.
            latest = platform.verify_check(c, issue_id, round_no)
            phase = latest['phase']
            summary = latest.get(phase) or {}
            counts = summary.get('counts', {})
            text = f"{issue_id} round {round_no} {phase}: {latest['state']} {counts}"
            print(('\r\033[2K' if sys.stderr.isatty() else '') + text,
                  end='' if sys.stderr.isatty() else '\n', file=sys.stderr, flush=True)
            state = latest['state']
            terminal = latest.get('terminal', state in ('passed', 'failed', 'invalid'))
            if latest.get('failure_count', 0) or (state != 'running' and not latest.get('awaiting_regression')):
                event = 'failure_detected' if latest.get('failure_count', 0) else 'completed' if state == 'passed' else 'attention'
                return dict(latest, event=event, terminal=terminal)
            remaining = None if deadline is None else deadline - time.monotonic()
            if remaining is not None and remaining <= 0:
                return dict(latest, event='timeout', timed_out=True, terminal=False)
            time.sleep(120 if remaining is None else min(120, remaining))
            if deadline is not None and time.monotonic() >= deadline:
                return dict(latest, event='timeout', timed_out=True, terminal=False)
    except KeyboardInterrupt:
        raise common.WorkflowError('WAIT_INTERRUPTED', '已停止等待，平台任务未取消；重新执行同一 issue/round 的 verify wait 可继续。',
                                   dict(latest or {}, issue_id=issue_id, round_no=round_no, terminal=False)) from None
    finally:
        if sys.stderr.isatty():
            print(file=sys.stderr, flush=True)
