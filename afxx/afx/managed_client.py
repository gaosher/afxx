"""Portable AFX lifecycle adapter, executed in the remote Python environment."""
import contextlib
import io
import json
import os
from pathlib import Path
import sys
import time


DISCONNECT_CODES = ('FileNotFoundError', 'ConnectionRefusedError', 'ConnectionResetError', 'BrokenPipeError', 'EOFError', 'JSONDecodeError')


class ClientError(Exception):
    def __init__(self, code, message):
        self.code = code
        super().__init__(message)


def alive(pid):
    try:
        return Path(f"/proc/{int(pid)}/stat").read_text().rsplit(")", 1)[1].split()[0] != "Z"
    except (OSError, ValueError, IndexError):
        return False


def client_command(argv):
    """Identify resident entrypoints, excluding task/stage workers and CLI callers."""
    if '-c' in argv:
        index = argv.index('-c')
        bootstrap = ('import sys; sys.path.insert(0, sys.argv[1]); '
                     'from autofusex.client.supervisor import run; '
                     'raise SystemExit(run(sys.argv[2], sys.argv[3]))')
        if index + 1 >= len(argv) or ' '.join(argv[index + 1].split()) != bootstrap:
            return None
        return dict(legacy=False, supervisor=True,
                    directory=argv[index + 3] if len(argv) == index + 5 else None)
    if '-m' in argv:
        index = argv.index('-m')
        if index + 1 >= len(argv) or argv[index + 1] not in ('afx', 'autofusex', 'autofusex.client'):
            return None
        args = argv[index + 2:]
    elif len(argv) >= 1 and Path(argv[0]).name in ('afx', 'autofusex'):
        args = argv[1:]
    elif len(argv) >= 2 and Path(argv[1]).name in ('afx', 'autofusex'):
        args = argv[2:]
    else:
        return None
    legacy = args[:3] == ['platform', 'client', 'run']
    daemon = args[:2] in (['daemon', 'run'], ['daemon', 'supervise'])
    if not (legacy or daemon):
        return None
    directory = None
    if '--data-dir' in args:
        index = args.index('--data-dir')
        directory = args[index + 1] if index + 1 < len(args) else None
    return dict(legacy=legacy, supervisor=daemon and args[1] == 'supervise', directory=directory)


def live_clients():
    """Discover current-user resident clients; a supervisor and its child count once."""
    found = []
    for proc in Path('/proc').glob('[0-9]*'):
        try:
            if proc.stat().st_uid != os.getuid() or not alive(proc.name):
                continue
            argv = (proc / 'cmdline').read_bytes().decode().rstrip('\0').split('\0')
            command = client_command(argv)
            if command is None:
                continue
            directory = command['directory']
            if not directory:
                env = dict(part.split('=', 1) for part in (proc/'environ').read_text().split('\0') if '=' in part)
                directory = env.get('AUTOFUSEX_HOME')
            parent = int((proc/'stat').read_text().rsplit(')', 1)[1].split()[1])
            found.append({'pid': int(proc.name), 'parent': parent,
                          'home': str(Path(directory).resolve()) if directory else None,
                          'legacy': command['legacy'], 'supervisor': command['supervisor']})
        except (OSError, ValueError, IndexError):
            continue
    return [item for item in found if not (item['supervisor'] and any(
        child['parent'] == item['pid'] and not child['legacy'] and not child['supervisor']
        and child['home'] == item['home'] for child in found))]


def selected_client():
    clients = live_clients()
    if len(clients) > 1:
        raise ClientError('PLATFORM_CLIENT_CONFLICT', 'multiple live AFX clients: ' + json.dumps(clients))
    if clients and (clients[0]['legacy'] or not clients[0]['home']):
        raise ClientError('PLATFORM_CLIENT_UNTRACKED', 'live client is legacy or its home cannot be determined')
    return clients[0] if clients else None


def execute(settings, run, legacy):
    home = Path(settings['home'])
    action = settings.get('action', 'start')
    timeout = settings.get('timeout', 300)
    deadline = time.monotonic() + timeout
    prefix = ['--data-dir', str(home)]
    selected = selected_client()
    if selected and Path(selected['home']).resolve() != home.resolve():
        raise ClientError('PLATFORM_CLIENT_CONFLICT', 'live client changed during lifecycle operation; query status again')
    conflicts = []
    stopping = False
    daemon_pid = selected['pid'] if selected else None
    supervisor_pid = None

    def status():
        while True:
            try:
                # The daemon endpoint does not collect/import AF or require CANN setup.
                return legacy(['daemon', 'status', '--data-dir', str(home)])
            except (FileNotFoundError, ConnectionRefusedError, ConnectionResetError, BrokenPipeError, EOFError, ClientError) as error:
                code = error.code if isinstance(error, ClientError) else type(error).__name__
                if code not in DISCONNECT_CODES:
                    raise
                resident = selected_client()
                if not resident and not (daemon_pid and alive(daemon_pid)) and not (supervisor_pid and alive(supervisor_pid)):
                    return None
                if not stopping:
                    raise ClientError('PLATFORM_CLIENT_ENDPOINT_UNAVAILABLE',
                        'AFX daemon is alive but its control endpoint is unavailable; '
                        + json.dumps(dict(pid=resident['pid'] if resident else daemon_pid,
                                          home=str(home), log=str(home/'manager-start.log'),
                                          cause=code)) + '; no process was terminated') from error
                wait()

    def wait():
        if time.monotonic() >= deadline:
            raise ClientError('PLATFORM_CLIENT_TIMEOUT', 'client operation timed out; query client status; no forced termination performed')
        time.sleep(1)

    def view(value):
        initialized = (home/'client.json').exists()
        runs = value.get('runs', []) if value else []
        active = [r for r in runs if r['state'] in ('preparing','running','paused','pausing','draining','cancelling','needs_attention')]
        state = 'uninitialized' if not initialized and not value else 'stopped' if not value else 'idle'
        if active:
            state = 'draining' if any(r['state'] in ('draining','cancelling') for r in active) else 'running' if any(r['state']=='running' for r in active) else active[0]['state']
        identity = json.loads((home/'config.json').read_text()).get('source_id') if (home/'config.json').exists() else None
        return dict(state=state, daemon_running=bool(value), machine_id=identity, runs=runs,
                    active_operation=value.get('active_operation') if value else None,
                    pid=value.get('pid') if value else None, conflicts=conflicts,
                    retest_readiness='not_checked')

    current = status()
    if action == 'status':
        result = view(current)
        if current and settings.get('inspect'):
            result['execution_environment'] = legacy(['env', 'status', 'local', '--data-dir', str(home)])
            result['active_runs'] = [legacy(['task', 'inspect', r['id'], '--data-dir', str(home)])
                for r in current.get('runs', []) if r['state'] in ('running','paused','preparing','pausing','draining','cancelling','needs_attention')]
        return result

    if action.startswith(('fuzz-', 'retest-')):
        if not current:
            raise ClientError('PLATFORM_CLIENT_NOT_RUNNING', 'no live client for workload control')
        return platform_workload(home, action, timeout)

    if action == 'restart' and not current:
        raise ClientError('PLATFORM_CLIENT_NOT_RUNNING', 'no live client to restart; use client start')

    if action == 'restart' and settings.get('local_environment'):
        execute(dict(settings, action='shutdown'), run, legacy)
        was_running = view(current)['state'] == 'running'
        return execute(dict(settings, action='start', daemon_only=not was_running), run, legacy)

    if action in ('stop', 'restart'):
        if action == 'stop' and current is None:
            return view(None)
        return run(prefix + [action])

    # Existing client configuration belongs to AFX; workflow settings only seed a new home.
    if action == 'start' and not (home/'client.json').exists():
        token = Path(settings['token_file']).read_text().strip() if settings.get('token_file') else None
        if not token or any(c.isspace() for c in token):
            raise ClientError('CONFIG_INVALID', 'fill platform.client_token_file to initialize AFX client')
        if (home/'platform-client.json').exists() and not (home/'config.json').exists():
            raise ClientError('PLATFORM_CLIENT_MIGRATION_REQUIRED', 'legacy client identity requires explicit migration before managed init')
        argv = prefix + ['init','--endpoint',settings['endpoint'],'--token',token]
        run(argv)

    # Environment replacement requires confirmed daemon/supervisor shutdown.
    if action == 'shutdown' and current:
        daemon_pid = current.get('pid')
        supervisor_pid = None
        try:
            parent = Path(f'/proc/{daemon_pid}/stat').read_text().rsplit(')', 1)[1].split()[1]
            argv = Path(f'/proc/{parent}/cmdline').read_bytes().decode().rstrip('\0').split('\0')
            command = client_command(argv)
            if command and command['supervisor']:
                supervisor_pid = int(parent)
        except OSError:
            pass
        stopping = True
        try:
            run(prefix + ['stop'])
        except ClientError as error:
            if error.code not in DISCONNECT_CODES or status() is not None:
                raise
        while True:
            current = status()
            if current is None:
                break
            active = view(current)['state'] not in ('idle','stopped','uninitialized')
            if not active and not current.get('active_operation'):
                try:
                    legacy(['daemon','stop','--data-dir',str(home)])
                    break
                except ClientError as error:
                    # Retry only AFX's explicit draining race; preserve other failures.
                    if error.code == 'ValueError' and str(error) in (
                            'finish active operations and tasks before stopping daemon',
                            'ValueError: finish active operations and tasks before stopping daemon'):
                        pass
                    elif error.code in DISCONNECT_CODES and status() is None:
                        break
                    else:
                        raise
            wait()
        while status() is not None or (daemon_pid and alive(daemon_pid)) or (supervisor_pid and alive(supervisor_pid)):
            wait()
    if action == 'shutdown':
        return view(None)

    replaced = None
    if settings.get('local_environment') and current is None:
        import tempfile
        with tempfile.NamedTemporaryFile(mode='w', suffix='.json', dir=home) as config_file:
            json.dump(settings['local_environment'], config_file)
            config_file.flush()
            replaced = run(prefix + ['env', 'replace-local', config_file.name])
        if (replaced.get('python') != settings['local_environment']['python'] or
                replaced.get('env') != settings['local_environment']['env']):
            raise ClientError('PLATFORM_CLIENT_ENVIRONMENT_MISMATCH', 'replace-local returned a different execution environment')

    def verified(result):
        if replaced is not None:
            observed = legacy(['env', 'status', 'local', '--data-dir', str(home)])
            if any(observed.get(key) != replaced.get(key) for key in ('python', 'env', 'revision')):
                raise ClientError('PLATFORM_CLIENT_ENVIRONMENT_MISMATCH', 'local execution environment changed during client startup')
            result['execution_environment_revision'] = replaced.get('revision')
        return result

    if settings.get('daemon_only', True):
        legacy(['daemon', 'start', '--data-dir', str(home)])
        result = view(status())
        if not result['daemon_running']:
            raise ClientError('PLATFORM_CLIENT_START_FAILED', 'AFX daemon did not become available')
        return verified(result)

    session = run(prefix + ['start'])
    ids = session.get('run_ids') or [session.get('run_id')]
    while True:
        current = status()
        states = {r['id']:r['state'] for r in current.get('runs', [])} if current else {}
        if ids and all(states.get(i) == 'running' for i in ids):
            return verified(dict(view(current), session=session, status=current))
        if not current or any(states.get(i) not in ('preparing','running') for i in ids):
            raise ClientError('PLATFORM_CLIENT_START_FAILED', 'AFX execution session did not become running')
        wait()


def platform_workload(home, action, timeout, *, api=None):
    """Use platform workload controls for the identity actually advertised by this daemon."""
    import sqlite3
    import uuid
    workload, operation = action.split('-', 1)
    if workload not in ('fuzz', 'retest') or operation not in ('start', 'stop', 'status'):
        raise ClientError('INVALID_ARGUMENT', 'invalid workload action')
    # The persisted heartbeat identity can differ from config.json.source_id after upgrades.
    try:
        with contextlib.closing(sqlite3.connect((home/'manager.sqlite').as_uri() + '?mode=ro', uri=True)) as db:
            row = db.execute("SELECT value FROM metadata WHERE key='machine_id'").fetchone()
        identity = json.loads(row[0]) if row else None
    except (OSError, ValueError, sqlite3.Error) as error:
        raise ClientError('PLATFORM_CLIENT_IDENTITY_UNAVAILABLE', 'cannot read advertised client identity; wait for a successful heartbeat') from error
    if not isinstance(identity, str) or not identity:
        raise ClientError('PLATFORM_CLIENT_IDENTITY_UNAVAILABLE', 'no advertised client identity; wait for a successful heartbeat')
    if api is None:
        from autofusex.client.platform_transport import API
        client = json.loads((home/'client.json').read_text())
        if client.get('mode') != 'managed':
            raise ClientError('PLATFORM_CLIENT_NOT_MANAGED', 'independent workload controls require a managed platform client')
        api = API(client['endpoint'], client['token'], timeout=min(timeout, 30))
    def call(method, path, body=None):
        try:
            return api.call(method, path, body, attempts=1)
        except Exception as error:
            raise ClientError(getattr(error, 'code', 'PLATFORM_CLIENT_CONTROL_FAILED'), str(error)) from error
    summary = call('GET', '/api/ops/summary?scope=mine')
    clients = [client for client in summary.get('clients', [])
               if client.get('machine_id') == identity and client.get('client_home') == str(home)]
    if len(clients) != 1:
        raise ClientError('PLATFORM_CLIENT_IDENTITY_UNAVAILABLE', 'expected exactly one platform client matching advertised identity and home')
    client = clients[0]
    observed = (client.get('workload_states') or {}).get(workload)
    if not isinstance(observed, dict):
        raise ClientError('PLATFORM_CLIENT_UNSUPPORTED', 'AFX has not advertised independent workload control support')
    result = dict(client_id=client['client_id'], machine_id=identity,
                  workload=workload, state=observed.get('state', 'unknown'),
                  online=client.get('online'), last_heartbeat_at=client.get('last_heartbeat_at'),
                  observed=observed, pending=(client.get('workload_controls') or {}).get(workload))
    if operation != 'status':
        receipt = call('POST', '/api/clients/daemon', dict(client_id=client['client_id'], workload=workload,
                       state='running' if operation == 'start' else 'stopped', request_key=str(uuid.uuid4())))
        result.update(command_state='accepted', control=receipt)
    return result


def public_command(argv):
    """Use the public router in-process so init tokens never enter process argv."""
    from autofusex.cli import main as afx_main
    if argv[:1] == ['--data-dir']:
        argv = argv[2:] + argv[:2]
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        code = afx_main(argv)
    try:
        body = json.loads(output.getvalue())
    except ValueError:
        raise ClientError('AFX_PROTOCOL_ERROR', 'AFX returned an invalid JSON response') from None
    if not body.get('ok'):
        error = body.get('error') or {}
        raise ClientError(error.get('code') or 'PLATFORM_CLIENT_CONTROL_FAILED',
                          error.get('message') or 'AFX command failed (exit code ' + str(code) + ')')
    return body['data']


def main():
    settings = json.loads(sys.argv[1])
    try:
        with contextlib.redirect_stdout(sys.stderr):
            result = execute(settings, public_command, public_command)
    except ClientError as error:
        result = {'error': error.code, 'message': str(error)}
    except Exception as error:
        print('AFX client failed: ' + type(error).__name__ + ': ' + str(error), file=sys.stderr)
        result = {'error': 'PLATFORM_CLIENT_CONTROL_FAILED', 'message': type(error).__name__ + ': ' + str(error)}
    print(json.dumps(result))


if __name__ == '__main__':
    main()
