"""Wait for one fixed deployment run."""
from afxx.run_wait import wait_for_run


def wait_for_deploy(c, workflow_id, run=None, *, timeout=None):
    return wait_for_run(c, workflow_id, run, kind="deploy", timeout=timeout)
