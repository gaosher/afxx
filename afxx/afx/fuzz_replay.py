"""AFX batch replay through the client retest queue and public receipts."""
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

from afxx import common
from afxx.afx import replay

TERMINAL = {'completed', 'cancelled', 'interrupted'}


def validate_options(c, request):
    common.require_code(isinstance(request.get('dump', False), bool), 'INVALID_ARGUMENT', 'dump must be boolean')
    backends = request.get('backends')
    common.require_code(isinstance(backends, list) and bool(backends)
                        and all(isinstance(b, str) and b in replay.BACKENDS for b in backends)
                        and len(set(backends)) == len(backends),
                        'INVALID_ARGUMENT', 'backends must be nonempty, unique supported backend names')
    common.require_code('upload' not in request and 'upload' not in c, 'INVALID_ARGUMENT',
                        'use no_upload instead of the upload option')
    common.require_code(isinstance(request.get('no_upload', False), bool), 'INVALID_ARGUMENT', 'no_upload must be boolean')
    common.require_code(isinstance(request.get('seeds'), list) and 1 <= len(request['seeds']) <= 1000,
                        'INVALID_ARGUMENT', 'replay requires 1..1000 seeds in a single batch')


def command(interpreter, seeds, *, backends, dump=False, database=None, no_upload=False):
    common.require_code(backends, 'INVALID_ARGUMENT', 'replay requires at least one backend')
    argv = [interpreter, '-m', 'afx', 'replay', *seeds]
    for backend in backends:
        argv += ['--backend', backend]
    if database is not None:
        argv += ['--database', str(database)]
    if no_upload:
        argv.append('--no-upload')
    return argv + (['--dump'] if dump else [])


def objects(text):
    decoder, values, offset = json.JSONDecoder(), [], 0
    while offset < len(text):
        if text[offset] == '{' and (offset == 0 or text[offset-1] == '\n'):
            try:
                value, size = decoder.raw_decode(text[offset:])
                values.append(value); offset += size
                continue
            except ValueError:
                pass
        end = text.find('\n', offset)
        offset = len(text) if end < 0 else end + 1
    return values


def public(args):
    result = subprocess.run([sys.executable, '-m', 'afx', *args], capture_output=True, text=True, timeout=60)
    values = objects(result.stdout)
    common.require_code(bool(values), 'AFX_PROTOCOL_ERROR', 'AFX returned no JSON: ' + ' '.join(args[:2]))
    value = values[-1]
    if value.get('ok') is False:
        error = value.get('error') or {}
        raise common.WorkflowError(error.get('code', 'AFX_COMMAND_FAILED'), error.get('message', 'AFX command failed'))
    common.require_code(result.returncode == 0, 'AFX_COMMAND_FAILED', 'AFX command failed: ' + ' '.join(args[:2]))
    return value.get('data', value)


def invoke(argv, timeout, log):
    with log.open('w') as out, subprocess.Popen(argv, stdout=out, stderr=subprocess.STDOUT, start_new_session=True) as process:
        try:
            code = process.wait(timeout=timeout)
        except BaseException:
            try:
                os.killpg(process.pid, signal.SIGTERM); process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL); process.wait()
            except ProcessLookupError:
                process.wait()
            raise
    return code, objects(log.read_text(errors='replace'))


def read_attempt(database, identity):
    attempt = public(['results', 'list', str(database), '--attempt', identity])
    common.require_code(attempt.get('id') == identity, 'AFX_PROTOCOL_ERROR', 'attempt identity mismatch')
    return attempt


def call(argv, timeout, log):
    code, values = invoke(argv, timeout, log)
    common.require_code(bool(values), 'AFX_PROTOCOL_ERROR', 'AFX returned no receipt; inspect ' + str(log))
    envelope = values[-1]
    if envelope.get('ok') is False:
        error = envelope.get('error') or {}
        raise common.WorkflowError(error.get('code', 'AFX_COMMAND_FAILED'), error.get('message', 'AFX replay failed'))
    common.require_code(code == 0, 'AFX_COMMAND_FAILED', 'AFX replay failed; inspect ' + str(log))
    return envelope.get('data', envelope)


def validate_receipt(receipt, targets, previous=None):
    common.require_code(isinstance(receipt, dict) and isinstance(receipt.get('request_id'), str)
                        and bool(receipt['request_id']), 'AFX_PROTOCOL_ERROR', 'missing AFX request_id')
    keys = ('task_ids', 'attempt_ids', 'states', 'reasons')
    common.require_code(all(isinstance(receipt.get(k), list) and len(receipt[k]) == len(targets) for k in keys)
                        and all(isinstance(i, str) and i for i in receipt['task_ids'])
                        and len(set(receipt['task_ids'])) == len(targets),
                        'AFX_PROTOCOL_ERROR', 'incomplete or duplicate task receipt')
    common.require_code(isinstance(receipt.get('database'), str) and Path(receipt['database']).is_absolute()
                        and isinstance(receipt.get('queue'), str) and Path(receipt['queue']).is_absolute()
                        and isinstance(receipt.get('no_upload'), bool),
                        'AFX_PROTOCOL_ERROR', 'invalid replay database, queue or upload policy')
    if previous:
        common.require_code(all(receipt.get(k) == previous.get(k) for k in
                            ('request_id', 'task_ids', 'database', 'queue', 'no_upload')),
                            'AFX_PROTOCOL_ERROR', 'AFX replay identity changed while waiting')


def execute(job):
    from autofusex.client.paths import data_home
    from afxx.afx.managed_client import selected_client
    job = Path(job)
    c, request = common.read(job / 'config.yaml'), common.read(job / 'request.json')
    validate_options(c, request)
    selected = selected_client()
    home = Path(selected['home']) if selected else data_home()
    os.environ['AUTOFUSEX_HOME'] = str(home)
    normalized = replay.normalized_seeds(common.capture(replay.seed_command(sys.executable, request['seeds'])))
    seeds = dict(normalized)  # Preserve the validated canonical seed order.
    backends = request['backends']
    targets = [(seed, backend) for seed in seeds for backend in backends]
    previous = common.read(job / 'result.json') if (job / 'result.json').exists() else {}
    receipt = previous.get('afx_receipt')
    no_upload = request.get('no_upload', False)
    local_database = job / 'results.sqlite' if no_upload else None
    attempts = {a['id']: a for a in previous.get('attempts', [])}
    references = []
    deadline = time.monotonic() + c['replay']['batch_timeout_seconds']
    common.update_record(job / 'result.json', execution_mode='client_replay', client_home=str(home),
                         results_dir=str(job), dump_enabled=request.get('dump', False))

    def collect(value):
        nonlocal references
        validate_receipt(value, targets, receipt)
        common.require_code(not no_upload or value['no_upload'], 'UPLOAD_POLICY_CONFLICT',
                            'AFX did not honor no_upload; inspect the submitted request')
        common.require_code(local_database is None or Path(value['database']).resolve() == local_database.resolve(),
                            'AFX_PROTOCOL_ERROR', 'AFX did not honor the private result database')
        # Preserve the batch identity before reading individual results or waiting.
        common.update_record(job / 'result.json', afx_request_id=value['request_id'], afx_receipt=value,
                             submission_state='submitted', debug_directories=value.get('debug_directories', []),
                             dump_association='afx_manifest', upload={
                                 'enabled': not value['no_upload'], 'owner': 'client',
                                 'state': 'disabled' if value['no_upload'] else 'delegated',
                                 'server_confirmation': 'not_checked'})
        references = []
        for index, (seed, backend) in enumerate(targets):
            task = dict(id=value['task_ids'][index], attempt_id=value['attempt_ids'][index],
                        state=value['states'][index], reason=value['reasons'][index], seed=seed, backend=backend)
            entry = dict(seed=seed, backend=backend, state='pending', tasks=[task],
                         database=value['database'], afx_request_id=value['request_id'])
            references.append(entry)
            if task['state'] == 'completed':
                try:
                    identity = task['attempt_id']
                    common.require_code(isinstance(identity, str) and bool(identity), 'AFX_PROTOCOL_ERROR', 'completed task has no attempt ID')
                    attempt = attempts.get(identity) or read_attempt(Path(value['database']), identity)
                    common.require_code(attempt.get('seed') == seed and attempt.get('backend') == backend,
                                        'AFX_PROTOCOL_ERROR', 'attempt does not match submitted seed/backend')
                    attempts[identity] = attempt
                    common.require_code(attempt.get('status') != 'ok' or
                        sorted(s['shape_index'] for s in attempt.get('shape_results', [])) == list(range(seeds[seed])),
                        'REPLAY_INCOMPLETE', 'successful attempt has incomplete shapes')
                    entry.update(state='collected', attempt_ids=[identity])
                except Exception as error:
                    entry.update(state='result_unknown', error_code=getattr(error, 'code', 'AFX_RESULT_FAILED'), error=str(error))
            elif task['state'] in TERMINAL:
                entry['state'] = 'collected'  # Report AFX cancellation/interruption without inventing a result.
        unresolved = [{'seed': e['seed'], 'backend': e['backend']} for e in references if e['state'] != 'collected']
        common.update_record(job / 'result.json', references=references, attempts=list(attempts.values()),
            batch={'total':len(targets), 'submitted':len(targets), 'complete':not unresolved,
                   'unresolved':unresolved, 'unsubmitted':[], 'stopped':False},
            errors=[e['error'] for e in references if 'error' in e],
            execution_environments={i:a.get('contexts', {}).get('environment', {}) for i,a in attempts.items()})

    if receipt is None:
        common.require_code(previous.get('submission_state') not in ('submitting', 'unknown'),
                            'REPLAY_SUBMISSION_UNKNOWN', 'submission response missing; inspect replay-submit.log; do not resubmit')
        argv = command(sys.executable, list(seeds), dump=request.get('dump', False), backends=backends,
                       database=local_database, no_upload=no_upload)
        common.phase(job, 'replay_submit')
        common.update_record(job / 'result.json', submission_state='submitting', submission_command=argv,
                             batch={'total':len(targets), 'submitted':0, 'complete':False})
        try:
            receipt = call(argv, min(60, c['replay']['batch_timeout_seconds']), job / 'replay-submit.log')
        except BaseException:
            common.update_record(job / 'result.json', submission_state='unknown')
            raise
        # Even a malformed receipt may carry the recovery key.
        common.update_record(job / 'result.json', afx_request_id=receipt.get('request_id'), afx_receipt=receipt)
    collect(receipt)
    while any(state not in TERMINAL for state in receipt['states']):
        remaining = deadline - time.monotonic()
        common.require_code(remaining > 0, 'REPLAY_WAIT_TIMEOUT',
                            'AFX tasks are still running; request_id=' + receipt['request_id'] + '; do not resubmit')
        seconds = min(60, remaining)
        common.phase(job, 'replay_wait', afx_request_id=receipt['request_id'])
        argv = [sys.executable, '-m', 'afx', 'replay', '--request-id', receipt['request_id'],
                '--wait', '--timeout', str(seconds)]
        updated = call(argv, seconds + 30, job / 'replay-wait.log')
        collect(updated)
        receipt = updated
    common.require_code(all(e['state'] == 'collected' for e in references), 'REPLAY_INCOMPLETE',
                        'replay finished with missing or inconsistent results; see result.json')


def main():
    try:
        from importlib.metadata import version
        from packaging.version import Version
        installed = version('autofusex')
        common.require_code(Version(installed) >= Version('0.13.4'), 'AFX_VERSION_UNSUPPORTED',
                            'batch replay requires AFX >= 0.13.4; installed: ' + installed)
        execute(Path(sys.argv[1]))
    except Exception as error:
        common.update_record(Path(sys.argv[1]) / 'result.json',
                             error_code=getattr(error, 'code', 'AFX_REPLAY_FAILED'), error=str(error))
        print(str(error), file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
