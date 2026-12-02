"""Preserve platform task-to-execution identity and per-execution environments."""
import copy
import json
import sys

import pytest
from afxx import cli, config, jobs, query_views
from afxx.afx import platform


@pytest.mark.parametrize('full', [False, True])
def test_verify_tasks_preserve_uuid_and_null(platform_cfg, monkeypatch, capsys, full):
    rows=[dict(task_id=1,case_key='same-seed',backend='af-mlir',status='done',result='fail',exec_uuid='target-execution-0001'),
          dict(task_id=2,case_key='same-seed',backend='af-legacy',status='done',result='invalid',exec_uuid=None)]
    calls=[]
    def request(c, method, path):
        calls.append((method,path))
        return copy.deepcopy(rows)
    monkeypatch.setattr(platform,'call',request)
    monkeypatch.setattr(config,'config',lambda path,scope:platform_cfg if scope=='platform' else pytest.fail('platform only'))
    monkeypatch.setattr(jobs,'local_preflight',lambda *a:pytest.fail('must not contact NPU'))
    monkeypatch.setattr(platform,'case_history',lambda *a,**kw:pytest.fail('must not infer UUID from history'))
    monkeypatch.setattr(sys,'argv',['afxx','verify','tasks','--issue-id','MF2768','--round-no','1']+(['--full'] if full else []))
    assert cli.cli()==0
    value=json.loads(capsys.readouterr().out)['data']
    assert [t['exec_uuid'] for t in value['tasks']]==['target-execution-0001',None]
    assert calls==[('GET','/api/issues/MF2768/rounds/1/tasks')]


@pytest.mark.parametrize('full', [False, True])
def test_history_each_execution_keeps_own_environment(platform_cfg,monkeypatch,capsys,full):
    raw={'case':{'case_key':'seed'},'executions':[
        {'exec_uuid':'exec-0001','env':{'torch_npu':'old','afx':'0.10','autofuse_binary':'a'*64,'cann':'9.2','extra':None}},
        {'exec_uuid':'exec-0002','env':{'torch_npu':'new','afx':'0.11','autofuse_binary':'b'*64,'cann':'9.3'}},
        {'exec_uuid':'exec-0003','env':{}}], 'total':3,'next_cursor':None}
    before=copy.deepcopy(raw)
    calls=[]
    monkeypatch.setattr(platform,'call',lambda c,m,p:calls.append((m,p)) or raw)
    monkeypatch.setattr(platform,'execution_detail',lambda *a:pytest.fail('history must not fan out to executions'))
    monkeypatch.setattr(config,'config',lambda path,scope:platform_cfg if scope=='platform' else pytest.fail('platform only'))
    monkeypatch.setattr(sys,'argv',['afxx','case','history','--case-key','seed','--limit','3']+(['--full'] if full else []))
    assert cli.cli()==0
    value=json.loads(capsys.readouterr().out)['data']
    assert raw==before
    if full:
        assert value==before
    else:
        assert value["executions"][0]["env"]=={"torch_npu": "old"}
    assert calls==[('GET','/api/cases/seed/history?limit=3')]
    assert value['executions'][0]['env'] != value['executions'][1]['env']
    assert value['executions'][2]['env']=={}


def test_task_filter_pagination_keeps_exact_execution_identity():
    rows=[dict(task_id=i,case_key='same-seed',result='fail',exec_uuid=f'exec-{i:04d}') for i in range(5)]
    value=query_views.issue_tasks(dict(issue_id='F001',round_no=2,tasks=rows),offset=2,limit=2,result='fail')
    assert [row['exec_uuid'] for row in value['tasks']]==['exec-0002','exec-0003']
    assert value['next_offset']==4


def test_history_compact_bounds_payload_and_preserves_page():
    raw = {"case": {"case_key": "seed", "graph": "x" * 10000,
                    "coverage_exclusions": [{"diagnostics": "x" * 1000}] * 100},
           "executions": [{"exec_uuid": "exec-1", "log_summary": "e" * 1000,
                           "diagnostics": "x" * 10000}],
           "total": 200, "next_cursor": 123}
    before = copy.deepcopy(raw)
    compact = query_views.case_history(raw)
    assert compact["case"] == {"case_key": "seed"}
    assert compact["coverage_exclusion_count"] == 100
    assert compact["total"] == 200 and compact["returned_count"] == 1
    assert compact["next_cursor"] == 123
    assert compact["executions"] == [{"exec_uuid": "exec-1", "env": None,
                                      "log_summary": "e" * 240, "summary_truncated": True}]
    assert query_views.case_history(raw, full=True) == before
    assert raw == before


def test_history_default_page_size(platform_cfg, monkeypatch, capsys):
    calls = []
    raw = {"case": {"case_key": "seed"}, "executions": [], "total": 0, "next_cursor": None}
    monkeypatch.setattr(platform, "call", lambda c, m, p: calls.append(p) or raw)
    monkeypatch.setattr(config, "config", lambda *a, **kw: platform_cfg)
    monkeypatch.setattr(sys, "argv", ["afxx", "case", "history", "--case-key", "seed"])
    assert cli.cli() == 0
    assert calls == ["/api/cases/seed/history?limit=10"]
    assert json.loads(capsys.readouterr().out)["data"]["returned_count"] == 0


def test_history_default_hides_optional_identity_and_environment():
    raw = {"case": {"case_key": "seed", "case_source": "baize_torch", "case_revision": 2},
           "executions": [{"exec_uuid": "execution", "user_name": "user", "client_name": "node",
                           "case_revision": 1, "stale_graph": True, "npu_arch": "arch",
                           "env": {"torch_npu": "version", "torch": "torch-version", "afx": "afx-version",
                                   "cann": "cann-version", "autofuse_binary": "a" * 64}}],
           "total": 1, "next_cursor": None}
    original = copy.deepcopy(raw)
    compact = query_views.case_history(raw)
    assert compact["case"] == {"case_key": "seed", "case_source": "baize_torch"}
    assert compact["executions"] == [{"exec_uuid": "execution", "user_name": "user",
                                      "npu_arch": "arch", "env": {"torch_npu": "version"}}]
    assert query_views.case_history(raw, full=True) == original
    assert raw == original


@pytest.mark.parametrize("full", [False, True])
def test_issue_detail_compact_and_full(platform_cfg, monkeypatch, capsys, full):
    raw = {"issue_id": "F001", "status": "claimed", "round_no": 2,
           "owner_user": "user", "log_summary": "x" * 1000, "fix_ref": "commit",
           "knowledge_id": None, "close_reason": "", "duplicate_of": "F002",
           "events": [{"detail": "event"}] * 100, "rounds": [{"round_no": 1}],
           "repro": {"cases": ["seed"] * 100}, "fix_sha256": "a" * 64}
    original = copy.deepcopy(raw)
    calls = []
    monkeypatch.setattr(platform, "call", lambda c, m, p: calls.append((m, p)) or raw)
    monkeypatch.setattr(config, "config", lambda *a, **kw: platform_cfg)
    monkeypatch.setattr(sys, "argv", ["afxx", "issue", "detail", "--issue-id", "F001"]
                        + (["--full"] if full else []))
    assert cli.cli() == 0
    result = json.loads(capsys.readouterr().out)["data"]
    assert result == (original if full else {
        "issue_id": "F001", "status": "claimed", "round_no": 2, "owner_user": "user",
        "log_summary": "x" * 240, "summary_truncated": True,
        "fix_ref": "commit", "duplicate_of": "F002"})
    assert raw == original
    assert calls == [("GET", "/api/issues/F001")]


def test_issue_detail_short_summary_not_marked_truncated():
    assert query_views.issue_detail({"issue_id": "F001", "log_summary": "brief"}) == {
        "issue_id": "F001", "log_summary": "brief"}
