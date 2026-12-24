"""Confirm and coordinate the client occupying an environment update target."""
from contextlib import contextmanager
from pathlib import Path
import sys
import time

from afxx import common
from afxx.afx import launcher, managed_client
from afxx.environment import runtime


def require(condition, code, message, data=None):
    if not condition:
        raise common.WorkflowError(code, message, data)


def occupants(c, selection):
    busy = {}
    paths = [] if set(selection) == {'agent_cli'} else [c['runtime']['venv_dir']]
    if selection.get('cann'):
        paths.append(c['runtime']['install_root'])
    for path in paths:
        try:
            runtime.check_idle(path)
        except common.WorkflowError as error:
            if error.code != 'ENVIRONMENT_IN_USE':
                raise
            busy.update({item['pid']: item for item in error.data['processes']})
    return list(busy.values())


def belongs(pid, client):
    """Accept the verified resident, its supervisor, and its live descendants."""
    if pid == client['pid']:
        return True
    if pid == client.get('parent'):
        try:
            argv = Path(f'/proc/{pid}/cmdline').read_bytes().decode().rstrip('\0').split('\0')
            command = managed_client.client_command(argv)
            return bool(command and command['supervisor'] and command['directory']
                        and Path(command['directory']).resolve() == Path(client['home']).resolve())
        except OSError:
            return False
    seen = set()
    while pid > 1 and pid not in seen:
        seen.add(pid)
        try:
            pid = int(Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()[1])
        except (OSError, ValueError, IndexError):
            return False
        if pid == client['pid']:
            return True
    return False


def inspect(c, selection):
    processes = occupants(c, selection)
    if not processes:
        return {'client': None, 'processes': []}
    try:
        client = managed_client.selected_client()
    except managed_client.ClientError as error:
        raise common.WorkflowError(error.code, str(error), {'processes': processes}) from error
    require(client and not client['supervisor'] and
                        all(belongs(item['pid'], client) for item in processes),
                        'ENVIRONMENT_IN_USE', '存在不属于当前 AFX daemon 的占用进程；请手动退出后重试',
                        dict(processes=processes, **({'client': client} if client else {})))
    identity = {'home': client['home'], 'pid': client['pid'],
                'start_time': launcher.process_identity(client['pid'])}
    require(identity['start_time'] is not None, 'ENVIRONMENT_IN_USE',
                        '客户端身份发生变化，请重新检查', {'processes': processes})
    return {'client': identity, 'processes': processes}


def confirm(report, authorized=False):
    if not report['client']:
        return None
    if not authorized and sys.stdin.isatty():
        print('更新环境前需要完整关闭 AFX 客户端（执行进程、daemon、supervisor）：', file=sys.stderr)
        for item in report['processes']:
            print(f"  PID {item['pid']}: {item['command']}", file=sys.stderr)
        print('更新成功或回滚完成后恢复 daemon。允许关闭？[y/N]: ', end='', file=sys.stderr, flush=True)
        authorized = input().strip().lower() in ('y', 'yes')
    require(authorized, 'CLIENT_SHUTDOWN_CONFIRMATION_REQUIRED',
                        '未授权关闭客户端；确认后使用 env update 原参数加 --stop-client 重试', report)
    return report['client']


def wait_idle(c, selection, known, timeout=60):
    """Wait only for identified pre-shutdown occupants; never kill residual processes."""
    deadline = time.monotonic() + timeout
    while True:
        busy = occupants(c, selection)
        if not busy:
            return
        unchanged = all(item['pid'] in known and known[item['pid']] is not None
                        and launcher.process_identity(item['pid']) == known[item['pid']]
                        for item in busy)
        if not unchanged or time.monotonic() >= deadline:
            raise common.WorkflowError('ENVIRONMENT_IN_USE',
                '客户端关闭后环境仍被进程占用；未更新环境，保持客户端停止', {'processes': busy})
        time.sleep(0.5)


@contextmanager
def coordinate(c, job, selection):
    report = inspect(c, selection)
    identity = report['client']
    if identity is None:
        yield
        return
    request = common.read(job/'request.json') if (job/'request.json').exists() else {}
    require(request.get('client_shutdown') == identity,
                        'CLIENT_SHUTDOWN_CONFIRMATION_REQUIRED',
                        '占用客户端未获授权或身份已变化；请重新提交更新并确认关闭', report)
    home = identity['home']
    with common.lock(Path(home)/'launch.lock'):
        checked = inspect(c, selection)
        require(checked['client'] == identity,
                            'ENVIRONMENT_IN_USE', '客户端身份已变化，请重新提交更新')
        def save(state, **fields):
            common.update_record(job/'result.json', client_coordination=dict(
                state=state, before=identity, **fields))
        known = {item['pid']: launcher.process_identity(item['pid']) for item in checked['processes']}
        save('stopping')
        print(f"[update] 正在关闭 AFX 客户端 PID {identity['pid']}", flush=True)
        try:
            stopped = launcher.control(c, 'shutdown', home=home, lock_held=True)
            require(stopped.get('state') == 'stopped' and not stopped.get('daemon_running'),
                    'UPDATE_CLIENT_STOP_FAILED', '客户端未完整停止，更新已取消')
        except Exception as error:
            save('stop_failed', error=str(error))
            raise
        save('stopped')
        failure = None
        drained = False
        try:
            save('draining')
            print('[update] 等待客户端执行进程退出（最长 60 秒）', flush=True)
            wait_idle(c, selection, known)
            drained = True
            yield
        except BaseException as error:
            failure = error
            raise
        finally:
            marker = runtime.env_manifest_path(c)
            ready = marker.is_file() and common.read(marker).get('state') == 'ready'
            if not drained:
                save('held_stopped', reason='execution_processes_remaining')
            elif not ready:
                save('held_stopped', reason='environment_not_ready')
            else:
                try:
                    print('[update] 正在恢复 AFX daemon', flush=True)
                    after = launcher.control(c, 'start', home=home, lock_held=True, daemon_only=True)
                    require(after.get('daemon_running'), 'UPDATE_CLIENT_RESTORE_FAILED',
                                        '更新后未能恢复 AFX daemon')
                    save('restored', after=after)
                except Exception as error:
                    save('restore_failed', error=str(error))
                    if failure is None:
                        raise common.WorkflowError('UPDATE_CLIENT_RESTORE_FAILED',
                                                   '环境已更新，但 AFX daemon 恢复失败：' + str(error)) from error
