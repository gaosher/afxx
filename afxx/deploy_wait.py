"""Wait for one fixed deployment run without fetching complete reports."""
import math
import sys
import time
from afxx import common, jobs, run_groups


def wait_for_deploy(c, workflow_id, run=None, *, timeout=None):
    common.require(timeout is None or (type(timeout) in (int, float) and math.isfinite(timeout) and timeout > 0),
                   'timeout must be a positive finite number')
    c = run_groups.history_config(c, workflow_id, 'deploy')
    entry = run_groups.select(c, workflow_id, run, 'deploy')
    identity = dict(workflow_id=workflow_id, run=entry['run'], task_type='deploy')
    common.require_code(not entry['dry_run'], 'INVALID_ARGUMENT', 'cannot wait for a dry-run deployment')
    deadline = None if timeout is None else time.monotonic() + timeout
    latest = dict(identity)
    try:
        while True:
            data = jobs.query_status(c, entry['execution'])
            latest = dict({k:v for k,v in data.items() if k not in ('job', 'job_id')}, **identity)
            state = latest['state']
            coordination = latest.get('client_coordination', {}).get('state')
            text = f"{workflow_id} deploy run-{entry['run']}: {state} {latest.get('phase', '')}"
            if coordination:
                text += ' client=' + coordination
            print(('\r\033[2K' if sys.stderr.isatty() else '') + text,
                  end='' if sys.stderr.isatty() else '\n', file=sys.stderr, flush=True)
            if state == 'failed':
                return dict(latest, event='failed', terminal=True, passed=False)
            if state == 'success':
                # Package installation alone cannot establish successful client restoration.
                passed = coordination in (None, 'restored', 'unchanged')
                return dict(latest, event='completed' if passed else 'attention', terminal=True, passed=passed)
            if state not in ('queued', 'running'):
                return dict(latest, event='attention', terminal=False, passed=False)
            remaining = None if deadline is None else deadline - time.monotonic()
            if remaining is not None and remaining <= 0:
                return dict(latest, event='timeout', timed_out=True, terminal=False, passed=False)
            time.sleep(60 if remaining is None else min(60, remaining))
            if deadline is not None and time.monotonic() >= deadline:
                return dict(latest, event='timeout', timed_out=True, terminal=False, passed=False)
    except KeyboardInterrupt:
        raise common.WorkflowError('WAIT_INTERRUPTED', 'Deploy wait interrupted; remote deployment is not cancelled. Resume the same workflow_id/run.',
                                   dict(latest, terminal=False)) from None
    except common.WorkflowError as error:
        raise common.WorkflowError(error.code, str(error), dict(latest, terminal=False)) from error
    finally:
        if sys.stderr.isatty():
            print(file=sys.stderr, flush=True)
