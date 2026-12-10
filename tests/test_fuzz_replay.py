import json
import subprocess
import sys
import types

import pytest
from afxx import common
from afxx.afx import fuzz_replay as m


@pytest.fixture
def batch(cfg, tmp_path, monkeypatch):
    job = tmp_path / 'job'
    job.mkdir()
    paths = types.ModuleType('autofusex.client.paths')
    paths.data_home = lambda: tmp_path
    monkeypatch.setitem(sys.modules, paths.__name__, paths)
    from afxx.afx import managed_client
    monkeypatch.setattr(managed_client, 'selected_client', lambda: None)
    common.write(job / 'config.yaml', cfg)
    common.write(job / 'request.json', {'seeds': ['123', '456'], 'backends': ['cpu', 'af-mlir']})
    monkeypatch.setattr(common, 'capture', lambda *a: '[["123",1],["456",1]]')
    receipt = dict(request_id='batch-id', queue=str(tmp_path/'retest/shared/tasks.sqlite'),
        database=str(tmp_path/'retest/shared/results.sqlite'), no_upload=False,
        task_ids=['t0','t1','t2','t3'], attempt_ids=['a0','a1','a2','a3'],
        states=['completed']*4, reasons=['']*4, debug_directories=[str(tmp_path/'debug/batch')])
    attempts = {f'a{i}': dict(id=f'a{i}', seed=seed, backend=backend, status='ok',
        shape_results=[dict(shape_index=0, correctness='pass')], contexts={'environment': {}})
        for i,(seed,backend) in enumerate((s,b) for s in ['123','456'] for b in ['cpu','af-mlir'])}
    monkeypatch.setattr(m, 'read_attempt', lambda db, identity: attempts[identity])
    calls = []
    def call(argv, timeout, log):
        calls.append(argv)
        return dict(receipt)
    monkeypatch.setattr(m, 'call', call)
    return job, receipt, attempts, calls


def test_batch_requires_explicit_backends(batch):
    job, _, _, calls = batch
    common.write(job / 'request.json', {'seeds': ['123', '456']})
    with pytest.raises(common.WorkflowError, match='backends must be nonempty'):
        m.execute(job)
    assert calls == []
    with pytest.raises(common.WorkflowError, match='at least one backend'):
        m.command(sys.executable, ['123'], backends=[])


def test_batch_only_submits_and_collects_requested_backend(batch):
    job, receipt, attempts, calls = batch
    common.write(job / 'request.json', {'seeds': ['123', '456'], 'backends': ['af-legacy']})
    for key in ('task_ids', 'attempt_ids', 'states', 'reasons'):
        receipt[key] = receipt[key][1::2]
    for attempt_id in receipt['attempt_ids']:
        attempts[attempt_id]['backend'] = 'af-legacy'
    m.execute(job)
    assert calls[0][6:] == ['--backend', 'af-legacy']
    report = common.read(job / 'result.json')
    assert report['batch']['complete']
    assert report['batch']['total'] == 2
    assert len(report['attempts']) == 2
    assert {row['backend'] for row in report['attempts']} == {'af-legacy'}


def test_one_batch_and_resume(batch):
    job, receipt, attempts, calls = batch
    m.execute(job)
    assert len(calls) == 1
    assert calls[0][3:6] == ['replay', '123', '456']
    assert calls[0][6:] == ['--backend', 'cpu', '--backend', 'af-mlir']
    assert '--database' not in calls[0] and '--wait' not in calls[0]
    report = common.read(job/'result.json')
    assert report['afx_request_id'] == 'batch-id'
    assert report['batch']['complete'] and len(report['attempts']) == 4
    assert report['upload']['state'] == 'delegated'
    m.execute(job)
    assert len(calls) == 1  # Durable receipt prevents repeat submission.


def test_private_database_uses_same_queue(batch):
    job, receipt, attempts, calls = batch
    common.write(job/'request.json', {'seeds':['123','456'], 'backends':['cpu','af-mlir'], 'no_upload':True})
    receipt.update(database=str(job/'results.sqlite'), no_upload=True)
    m.execute(job)
    assert '--no-upload' in calls[0] and '--standalone' not in calls[0]
    assert calls[0][calls[0].index('--database')+1] == str(job/'results.sqlite')
    report = common.read(job/'result.json')
    assert report['afx_receipt']['queue'] == receipt['queue']
    assert report['upload']['state'] == 'disabled'


def test_wait_queries_saved_id(batch, monkeypatch):
    job, receipt, attempts, calls = batch
    def call(argv, timeout, log):
        calls.append(argv)
        if len(calls) == 1:
            return dict(receipt, states=['pending']*4, attempt_ids=[None]*4)
        assert common.read(job/'result.json')['afx_request_id'] == 'batch-id'
        assert argv[3:7] == ['replay','--request-id','batch-id','--wait']
        return receipt
    monkeypatch.setattr(m, 'call', call)
    m.execute(job)
    assert len(calls) == 2


def test_wait_timeout_keeps_receipt_and_does_not_resubmit(batch, monkeypatch):
    job, receipt, attempts, calls = batch
    receipt.update(states=['pending']*4, attempt_ids=[None]*4)
    ticks=iter([0,100000])
    monkeypatch.setattr(m.time,'monotonic',lambda:next(ticks))
    with pytest.raises(common.WorkflowError, match='still running'):
        m.execute(job)
    assert common.read(job/'result.json')['afx_receipt']['request_id']=='batch-id'
    assert len(calls)==1


def test_lost_submission_is_not_repeated(batch, monkeypatch):
    job, receipt, attempts, calls = batch
    def call(*a):
        calls.append('submit')
        raise subprocess.TimeoutExpired('afx', 60)
    monkeypatch.setattr(m,'call',call)
    with pytest.raises(subprocess.TimeoutExpired): m.execute(job)
    with pytest.raises(common.WorkflowError,match='submission response missing'): m.execute(job)
    assert calls == ['submit']


def test_cancelled_and_failed_do_not_hide_other_results(batch):
    job, receipt, attempts, calls = batch
    receipt['states'][0]='cancelled'
    receipt['reasons'][0]='no_autofuse_coverage'
    receipt['attempt_ids'][0]=None
    attempts['a1']['status']='runtime_fail'
    m.execute(job)
    report=common.read(job/'result.json')
    assert report['batch']['complete'] and len(report['attempts'])==3
    assert report['references'][0]['tasks'][0]['state']=='cancelled'
    assert report['references'][0]['tasks'][0]['reason']=='no_autofuse_coverage'


@pytest.mark.parametrize('failure',['missing','shape','identity'])
def test_bad_result_collects_other_tasks(batch, failure):
    job, receipt, attempts, calls=batch
    if failure=='missing': del attempts['a0']
    if failure=='shape': attempts['a0']['shape_results']=[]
    if failure=='identity': attempts['a0']['seed']='other'
    with pytest.raises(common.WorkflowError,match='missing or inconsistent'):m.execute(job)
    report=common.read(job/'result.json')
    assert report['references'][0]['state']=='result_unknown'
    assert all(r['state']=='collected' for r in report['references'][1:])


@pytest.mark.parametrize('field', ['task_ids','attempt_ids','states','reasons'])
def test_malformed_receipt(batch,field):
    job,receipt,_,_=batch
    receipt[field].pop()
    with pytest.raises(common.WorkflowError,match='incomplete'):m.execute(job)


def test_changed_identity(batch):
    _, receipt, _, _=batch
    with pytest.raises(common.WorkflowError,match='identity changed'):
        m.validate_receipt(dict(receipt,request_id='other'),range(4),receipt)


@pytest.mark.parametrize('seeds',[[],['seed']*1001])
def test_batch_size(cfg,seeds):
    with pytest.raises(common.WorkflowError, match='1..1000 seeds'):
        m.validate_options(cfg, {'seeds': seeds, 'backends': ['cpu']})


def test_noisy_receipt_and_exact_public_result(monkeypatch,tmp_path):
    assert m.objects('CANN log\n{\n"task_ids": ["a"]\n}\nmore log\n')==[{'task_ids':['a']}]
    def run(argv,**kwargs):
        assert argv[-3:]==[str(tmp_path/'db'),'--attempt','a']
        return subprocess.CompletedProcess(argv,0,'noise\n{"id":"a"}\n','')
    monkeypatch.setattr(m.subprocess,'run',run)
    assert m.read_attempt(tmp_path/'db','a')=={'id':'a'}


def test_timeout_stops_cli_group(monkeypatch,tmp_path):
    signals=[]
    class Process:
        pid=123
        def __enter__(self):return self
        def __exit__(self,*a):pass
        def wait(self,timeout=None):
            if timeout!=10:raise subprocess.TimeoutExpired('afx',timeout)
            return -15
    monkeypatch.setattr(m.subprocess,'Popen',lambda argv,**kw:Process())
    monkeypatch.setattr(m.os,'killpg',lambda *a:signals.append(a))
    with pytest.raises(subprocess.TimeoutExpired):m.invoke(['afx'],1,tmp_path/'log')
    assert signals==[(123,m.signal.SIGTERM)]


def test_job_database_does_not_expose_bundle_as_evidence(batch):
    job, _, _, _ = batch
    (job/'results.sqlite').touch()
    (job/'job.log').write_text('running')
    (job/'afxx').mkdir()
    (job/'afxx/private.py').write_text('not evidence')
    evidence=m.replay.collect_evidence(job,job,False)
    names={row['path'] for row in evidence['files']}
    assert str(job/'results.sqlite') in names
    assert str(job/'job.log') in names
    assert str(job/'config.yaml') not in names
    assert str(job/'afxx/private.py') not in names


def test_private_policy_rejection(batch):
    job, receipt, _, _=batch
    common.write(job/'request.json',{'seeds':['123','456'],'backends':['cpu','af-mlir'],'no_upload':True})
    with pytest.raises(common.WorkflowError,match='did not honor no_upload'):m.execute(job)
    assert common.read(job/'result.json')['afx_request_id']=='batch-id'


@pytest.mark.parametrize("dump", [None, False, True])
def test_dump_is_controlled_by_request(batch, dump):
    job, receipt, attempts, calls = batch
    request = common.read(job / 'request.json')
    if dump is not None:
        request['dump'] = dump
    common.write(job / 'request.json', request)
    m.execute(job)
    assert ('--dump' in calls[0]) is (dump is True)
    assert common.read(job / 'result.json')['dump_enabled'] is (dump is True)


@pytest.mark.parametrize("dump", [None, 1, "true"])
def test_dump_request_requires_boolean(cfg, dump):
    with pytest.raises(common.WorkflowError, match='dump must be boolean'):
        m.validate_options(cfg, {'seeds': ['123'], 'backends': ['cpu'], 'dump': dump})
