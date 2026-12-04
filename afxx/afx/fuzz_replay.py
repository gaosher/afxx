"""AFX 0.4.1 replay and exact-result tracking; no shared database archive."""
import json
import os
from pathlib import Path
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
from contextlib import closing

from afxx import common, config
from afxx.afx import replay


def validate_options(c, request):
    backends = request.get('backends')
    common.require_code(backends is None or (isinstance(backends, list) and bool(backends)
                        and all(isinstance(b, str) and b in replay.BACKENDS for b in backends)
                        and len(set(backends)) == len(backends)),
                        'INVALID_ARGUMENT', 'backends must be nonempty, unique supported backend names')
    common.require_code('upload' not in request and 'upload' not in c, 'INVALID_ARGUMENT',
                        'use no_upload instead of the upload option')


def command(interpreter, seed, dump=False, backend=None, database=None):
    argv = [interpreter, '-m', 'afx', 'fuzz', 'replay', seed, '--save']
    if database is not None:
        argv += ["--database", str(database)]
    if backend is not None:
        argv += ['--backend', backend]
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


def task_rows(queue, ids, home):
    # No public CLI currently maps task IDs to attempts. Keep this fallback read-only.
    common.require_code(queue.is_absolute() and home.resolve() in queue.resolve().parents
                        and queue.name == 'tasks.sqlite'
                        and not any(p.is_symlink() for p in (queue, *queue.parents)),
                        'AFX_PROTOCOL_ERROR', 'invalid AFX queue path')
    with closing(sqlite3.connect(queue.as_uri() + '?mode=ro', uri=True)) as db:
        db.row_factory = sqlite3.Row
        rows = [dict(row) for identity in ids for row in db.execute(
            'SELECT id,state,attempt_id,seed,execution,reason FROM tasks WHERE id=?', (identity,))]
    common.require_code(bool(ids) and len(rows) == len(set(ids)) == len(ids), 'AFX_PROTOCOL_ERROR', 'missing or duplicate replay tasks')
    return rows


def resolve_receipt(receipt, home, database, deadline, checkpoint):
    if 'task_ids' not in receipt:
        ids = [a['attempt_id'] for a in receipt.get('attempts', [])]
        common.require_code(bool(ids) and len(ids) == len(set(ids)), 'AFX_PROTOCOL_ERROR', 'missing replay attempt IDs')
        return database, ids
    if receipt.get('databases'):
        common.require_code(len(receipt['databases']) == 1, 'AFX_PROTOCOL_ERROR', 'multiple replay result databases')
        database = Path(receipt['databases'][0])
    queue = Path(receipt['queue'])
    while True:
        rows = task_rows(queue, receipt['task_ids'], home)
        checkpoint(rows)
        skipped = [row for row in rows if row['state'] == 'cancelled'
                   and row['reason'] == 'no_autofuse_coverage']
        terminal = all(row['state'] in ('completed', 'cancelled', 'interrupted', 'failed') for row in rows)
        if terminal and any(row['state'] in ('cancelled', 'interrupted', 'failed') and row not in skipped for row in rows):
            raise common.WorkflowError('AFX_REPLAY_FAILED', 'replay tasks failed: ' + json.dumps(rows))
        if skipped and all(row in skipped or row['state'] == 'completed' for row in rows):
            # Empty identities is reserved for an explicitly confirmed coverage skip.
            return database, []
        if all(row['state'] == 'completed' and row['attempt_id'] for row in rows):
            return (queue.parent / 'results.sqlite' if queue.parent.parent.name == 'runs' and not receipt.get('databases') else database,
                    [row['attempt_id'] for row in rows])
        common.require_code(time.monotonic() < deadline, 'REPLAY_WAIT_TIMEOUT',
                            'tasks are still running; receipt preserved; do not resubmit')
        time.sleep(2)


def read_attempt(database, identity):
    attempt = public(['results', 'list', str(database), '--attempt', identity])
    common.require_code(attempt.get('id') == identity, 'AFX_PROTOCOL_ERROR', 'attempt identity mismatch')
    return attempt


def upload_results(c, attempts):
    """Sync ONLY selected attempts via a disposable staging DB, never the source DB.

    The public sync CLI is database-scoped. AFX's repository writer preserves
    normalized content and UUIDs; validate hashes before any network call.
    """
    from autofusex.execution.storage import ResultRepository
    settings = config.platform_settings(c)
    with tempfile.TemporaryDirectory(prefix='afxx-upload-') as directory:
        database = Path(directory) / 'results.sqlite'
        repository = ResultRepository(database)
        for attempt in attempts:
            contexts = attempt['contexts']
            value = dict(attempt, execution=contexts['execution'], evaluation=contexts['evaluation'])
            repository.save(value, environment=contexts['environment'], attempt_id=attempt['id'])
            saved = repository.detail(attempt['id'])
            common.require_code(saved['result_hash'] == attempt['result_hash'], 'UPLOAD_CONTENT_MISMATCH',
                                'AFX normalized upload content differs from original attempt')
            with sqlite3.connect(database) as db:
                db.execute('UPDATE attempts SET created_at=? WHERE id=?', (attempt['created_at'], attempt['id']))
        common.require_code(bool(attempts), 'UPLOAD_EMPTY', 'no selected results to upload')
        receipt = public(['sync', 'once', '--endpoint', settings['url'], '--token-file',
                          (settings.get('client_token_file') or settings['remote_token_file']), '--results', str(database),
                          '--state', str(Path(directory) / 'sync.sqlite')])
        # The public receipt counts attempted uploads, including rejects.
        with closing(sqlite3.connect((Path(directory) / 'sync.sqlite').as_uri() + '?mode=ro', uri=True)) as state:
            rejected = state.execute('SELECT attempt_id,reason FROM rejected').fetchall()
        common.require_code(not rejected and receipt.get('uploaded') == len(attempts),
                            'REPLAY_UPLOAD_FAILED', 'AFX did not accept all selected attempts: ' + str(rejected))
    return {'scope': 'selected_attempts_only', 'attempt_ids': [a['id'] for a in attempts], 'receipt': receipt}


def dump_directories(home):
    # Workers may be reused: observe file changes, not just new directories.
    roots = [home / 'debug', *home.glob('runs/*/debug')]
    observed = {}
    for root in roots:
        if not root.is_dir() or root.is_symlink():
            continue
        for worker in root.glob('**/worker-*'):
            if not worker.is_dir() or any(p.is_symlink() for p in (worker, *worker.parents)):
                continue
            count, newest = 0, 0
            for directory, dirs, files in os.walk(worker, followlinks=False):
                dirs[:] = [name for name in dirs if not (Path(directory) / name).is_symlink()]
                for name in files:
                    path = Path(directory) / name
                    try:
                        if path.is_symlink() or not path.is_file():
                            continue
                        newest = max(newest, path.stat().st_mtime_ns)
                        count += 1
                    except FileNotFoundError:
                        continue  # AFX cleanup may run concurrently.
            observed[str(worker.resolve())] = (count, newest)
    return observed


def execute(job):
    from autofusex.client.paths import data_home, results_database
    job = Path(job)
    c, request = common.read(job / 'config.yaml'), common.read(job / 'request.json')
    from afxx.afx.managed_client import selected_client
    selected = selected_client()
    home = Path(selected['home']) if selected else data_home()
    # Route through the unique live client even if active-home points elsewhere.
    os.environ['AUTOFUSEX_HOME'] = str(home)
    validate_options(c, request)
    no_upload = request.get('no_upload', False)
    common.require_code(isinstance(no_upload, bool), 'INVALID_ARGUMENT', 'no_upload must be boolean')
    active = []
    if selected and not no_upload:
        state = public(['daemon', 'status', '--data-dir', str(home)])
        active = [run for run in state.get('runs', []) if run['state'] in
                  ('running', 'preparing', 'paused', 'pausing', 'draining', 'needs_attention')]
        for run in active:
            spec = public(['task', 'inspect', run['id'], '--data-dir', str(home)]).get('spec', {})
            spec = spec.get('spec', spec)
            common.require_code(spec.get('results', {}).get('upload', True) is True,
                                'UPLOAD_POLICY_CONFLICT',
                                'active AFX session has upload disabled; enable session upload before replay')
    if not active and not no_upload:
        settings = config.platform_settings(c)
        common.require_code(Path(settings.get('client_token_file') or settings['remote_token_file']).is_file(),
                            'PLATFORM_CREDENTIAL_MISSING',
                            'standalone upload requires platform.client_token_file')
    results = job if no_upload else Path(c['replay']['results_dir']) / common.execution_id(job)
    results.mkdir(parents=True, exist_ok=True)
    local_database = results / 'results.sqlite' if no_upload else None
    dump = c['replay']['dump']
    before = dump_directories(home) if dump else {}
    common.update_record(job / 'result.json', execution_mode='fuzz_replay', client_home=str(home),
        results_dir=str(results), upload={'enabled': not no_upload, 'state': 'disabled' if no_upload else 'awaiting_execution'},
        references=[], attempts=[], dump_enabled=dump)
    normalized = replay.normalized_seeds(common.capture(replay.seed_command(sys.executable, request['seeds'])))
    references, attempts = [], []
    standalone_attempts, client_attempt_ids = [], []
    stopped = None
    targets = [(index, seed, backend) for index, seed in enumerate(request['seeds'])
               for backend in request.get('backends', [None])]
    common.update_record(job / 'result.json', batch={'complete': False, 'total': len(targets)})
    try:
        for target_index, (index, seed, backend) in enumerate(targets):
            argv = command(sys.executable, seed, dump=dump, backend=backend, database=local_database)
            if no_upload:
                argv.extend(['--no-upload', '--standalone'])
            log = job / ('replay-' + str(target_index + 1) + '.log')
            entry = {'seed': seed, 'command': argv, 'log': str(log), 'state': 'submitting'}
            if backend is not None:
                entry['backend'] = backend
            references.append(entry)
            common.phase(job, 'fuzz_replay', seed=seed)
            def checkpoint(rows):
                entry['tasks'] = rows
                groups = {json.loads(row['execution']).get('dump_group') for row in rows}
                entry['debug_directories'] = sorted(set(entry.get('debug_directories', [])) | {
                    str(home / 'debug' / group) for group in groups if group})
                common.update_record(job / 'result.json', debug_directories=sorted({
                    path for ref in references for path in ref.get('debug_directories', [])}))
                common.update_record(job / 'result.json', references=references)
            common.update_record(job / 'result.json', references=references)
            deadline = time.monotonic() + c['replay']['batch_timeout_seconds']
            stage = 'submit'
            try:
                try:
                    code, values = invoke(argv, c['replay']['batch_timeout_seconds'], log)
                except subprocess.TimeoutExpired:
                    # The CLI may have printed a receipt before its connection timed out.
                    code, values = None, objects(log.read_text(errors='replace')) if log.exists() else []
                entry['exit_code'] = code
                receipt = next((v for v in reversed(values) if 'task_ids' in v or 'attempts' in v), None)
                if receipt is None:
                    entry['state'] = 'submission_unknown'
                    raise common.WorkflowError('REPLAY_WAIT_TIMEOUT' if code is None else 'AFX_PROTOCOL_ERROR',
                                               'no task/attempt receipt; inspect ' + str(log) + '; do not resubmit')
                entry['receipt'] = receipt
                directories = sorted({path for value in values for path in value.get('debug_directories', [])})
                entry['debug_directories'] = directories
                common.update_record(job / 'result.json', debug_directories=sorted({
                    path for ref in references for path in ref.get('debug_directories', [])}))
                entry['upload_owner'] = 'client' if 'task_ids' in receipt else 'afxx'
                stage = 'wait'
                database, identities = resolve_receipt(receipt, home, local_database or results_database(home), deadline, checkpoint)
                if not identities:
                    entry.update(state='collected')
                    continue
                entry.update(database=str(database), attempt_ids=identities)
                stage = 'read'
                current = []
                for identity in identities:
                    value = read_attempt(database, identity)
                    current.append(value)
                    attempts.append(value)
                    if entry['upload_owner'] == 'client':
                        client_attempt_ids.append(identity)
                    else:
                        standalone_attempts.append(value)
                expected_seed, shapes = normalized[index]
                expected = {(expected_seed, name): shapes for name in
                            ([backend] if backend is not None else ['cpu', 'af-mlir'])}
                entry['state'] = 'collected'
                expected_seed, shapes = normalized[index]
                if ({(a['seed'], a['backend']) for a in current} !=
                        set(expected) or
                        any(a['status'] == 'ok' and
                            sorted(v['shape_index'] for v in a['shape_results']) != list(range(shapes))
                            for a in current)):
                    entry['state'] = 'result_unknown'
                if code not in (0, None) and 'task_ids' not in receipt:
                    entry['exit_code'] = code
            except Exception as error:
                error_code = getattr(error, 'code', 'AFX_REPLAY_FAILED')
                entry.update(error_code=error_code, error=str(error))
                if stage == 'wait' and error_code == 'REPLAY_WAIT_TIMEOUT':
                    entry['state'] = 'pending'
                elif stage == 'wait' and isinstance(error, common.WorkflowError) and error_code == 'AFX_REPLAY_FAILED':
                    entry['state'] = 'collected'
                elif stage == 'read' and (isinstance(error, subprocess.TimeoutExpired) or
                        error_code in ('AFX_COMMAND_FAILED', 'RESULT_NOT_FOUND', 'ATTEMPT_NOT_FOUND')):
                    entry['state'] = 'result_unknown'
                else:
                    # Queue, protocol, authorization and unexpected infrastructure errors
                    # cannot safely be treated as a failure of just this seed.
                    entry.setdefault('state', 'blocked')
                    if entry['state'] == 'submitting':
                        entry['state'] = 'blocked'
                    stopped = error
                    break
            finally:
                common.update_record(job / 'result.json', references=references, attempts=attempts)
        unresolved = [({'seed': e['seed'], 'backend': e['backend']} if 'backend' in e else e['seed'])
                      for e in references if e['state'] != 'collected']
        unsubmitted = ([{'seed': seed, 'backend': backend} for _, seed, backend in targets[len(references):]]
                       if request.get('backends') else request['seeds'][len(references):])
        complete = not unresolved and not unsubmitted
        report = dict(attempts=attempts,
                      batch={'complete': complete, 'submitted': len(references), 'total': len(targets),
                             'unresolved': unresolved, 'unsubmitted': unsubmitted, 'stopped': stopped is not None},
                      errors=[e.get('error', '; '.join(e.get('errors', []))) for e in references
                              if e['state'] != 'collected'],
                      execution_environments={a['id']: a.get('contexts', {}).get('environment', {}) for a in attempts})
        queued = any(e.get('upload_owner') == 'client' for e in references)
        common.update_record(job / 'result.json', **report, upload={
            'enabled': not no_upload, 'owner': None if no_upload else ('client' if queued else 'afxx'),
            'state': 'disabled' if no_upload else ('delegated' if queued else 'not_applicable'),
            'client_attempt_ids': client_attempt_ids, 'server_confirmation': 'not_checked'})
        if standalone_attempts and not no_upload:
            common.phase(job, 'replay_upload')
            try:
                receipt = upload_results(c, standalone_attempts)
            except Exception as error:
                common.update_record(job / 'result.json', upload={'enabled': True, 'owner': 'afxx',
                                     'state': 'failed', 'error': str(error)})
                raise
            common.update_record(job / 'result.json', upload={'enabled': True, 'owner': 'mixed' if queued else 'afxx',
                'state': 'delegated' if queued else 'synced',
                'client_attempt_ids': client_attempt_ids, **receipt})
        if stopped:
            raise stopped
        common.require_code(complete, 'REPLAY_INCOMPLETE', 'replay results incomplete; see result.json')
    finally:
        if dump:
            if common.read(job / 'result.json').get('debug_directories'):
                common.update_record(job / 'result.json', dump_association='afx_manifest')
            else:
                common.update_record(job / 'result.json', dump_roots=sorted(path for path, stamp in dump_directories(home).items()
                                      if before.get(path) != stamp),
                    dump_association='candidate_worker_directories; shared workers may contain other tasks')


def main():
    try:
        from importlib.metadata import version
        from packaging.version import Version
        installed = version('autofusex')
        common.require_code(Version(installed) >= Version('0.4.1'), 'AFX_VERSION_UNSUPPORTED',
                            'replay requires AFX >= 0.4.1; installed: ' + installed)
        execute(Path(sys.argv[1]))
    except Exception as error:
        common.update_record(Path(sys.argv[1]) / 'result.json',
                             error_code=getattr(error, 'code', 'AFX_REPLAY_FAILED'), error=str(error))
        print(str(error), file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
