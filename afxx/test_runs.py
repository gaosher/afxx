"""Read test run history without executing repository tests."""
from afxx import jobs, run_groups


def view(c, entry, full=False):
    out = {k: v for k, v in entry.items() if k not in ('execution', 'seeds')}
    if entry['dry_run']:
        return out
    raw = jobs.query_job(c, entry['execution'])
    out.update({k: raw[k] for k in ('state', 'phase', 'error', 'error_code', 'log', 'exit_code') if k in raw})
    report = raw.get('result.json', {})
    out.update({k: report[k] for k in ('passed', 'module', 'suite', 'build_resources', 'source') if k in report})
    if full:
        out.update(result=report, environment=raw.get('environment.json', {}))
    return out


def status(c, workflow_id, run=None, full=False):
    c = run_groups.history_config(c, workflow_id, 'test')
    return {'workflow_id': workflow_id, **view(c, run_groups.select(c, workflow_id, run, 'test'), full)}


def list_runs(c, workflow_id):
    c = run_groups.history_config(c, workflow_id, 'test')
    return {'workflow_id': workflow_id, 'runs': [view(c, entry) for entry in run_groups.load(c, workflow_id, 'test')['runs']]}


def wait(c, workflow_id, run=None, *, timeout=None):
    from afxx.run_wait import wait_for_run
    return wait_for_run(c, workflow_id, run, kind="test", timeout=timeout)
