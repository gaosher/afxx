import json
import sys
import pytest
from afxx import cli, config, query_views as q
from afxx.afx import platform


def response(count=2015):
    return {"issue_id":"MF2768", "round_no":1, "tasks":[
        {"task_id":i+1, "case_key":"seed-"+str(i), "status":"done", "result":"fail" if i%2 else "pass",
         "function_status":"runtime_fail", "fail_stage":"fused_kernel", "detail":"x"*10000,
         "diagnostics":{"large":"y"*10000}}
        for i in range(count)]}


def test_default_page_is_bounded_and_counts_cover_whole_round():
    value=response()
    result=q.issue_tasks(value)
    assert result["task_count"] == 2015
    assert result["matched_count"] == 2015
    assert result["returned_count"] == 20 and result["next_offset"] == 20
    assert result["task_counts"]["result"] == {"pass":1008,"fail":1007}
    assert sum(row["count"] for row in result["task_joint_counts"]) == 2015
    assert all(row["detail_truncated"] and "diagnostics" not in row for row in result["tasks"])
    assert len(json.dumps(result)) < 20000
    assert len(value["tasks"][0]["detail"]) == 10000


def test_filter_before_pagination_and_full_only_expands_page():
    value=response(7)
    first=q.issue_tasks(value,result="fail",limit=2)
    assert [t["task_id"] for t in first["tasks"]] == [2,4]
    assert first["task_count"] == 7 and first["matched_count"] == 3
    last=q.issue_tasks(value,result="fail",limit=2,offset=first["next_offset"],full=True)
    assert last["tasks"] == [value["tasks"][5]]
    assert not last["has_more"] and last["next_offset"] is None
    assert q.issue_tasks(value,task_id=4,full=True)["tasks"] == [value["tasks"][3]]
    assert q.issue_tasks(value,result="unknown")["tasks"] == []
    assert q.issue_tasks(value,offset=100)["next_offset"] is None
    assert q.issue_tasks(response(0))["task_count"] == 0


def test_cli_routes_filters_to_bounded_view(monkeypatch):
    monkeypatch.setattr(config,"config",lambda *a:{})
    monkeypatch.setattr(config,"platform_settings",lambda *a,**kw:{})
    monkeypatch.setattr(platform,"issue_tasks",lambda *a:response(5))
    monkeypatch.setattr(sys,"argv",["afxx","verify","tasks","--issue-id","MF2768","--round-no","1",
                                  "--result","fail","--limit","1","--offset","1"])
    result=cli.main()
    assert result["tasks"][0]["task_id"] == 4 and result["returned_count"] == 1


@pytest.mark.parametrize('options',[['--limit','0'],['--limit','101'],['--offset','-1'],['--task-id','0']])
def test_invalid_page_does_not_fetch_tasks(monkeypatch,options):
    monkeypatch.setattr(config,"config",lambda *a:{})
    monkeypatch.setattr(config,"platform_settings",lambda *a,**kw:{})
    monkeypatch.setattr(platform,"issue_tasks",lambda *a:pytest.fail("invalid pagination must not fetch"))
    monkeypatch.setattr(sys,"argv",["afxx","verify","tasks","--issue-id","MF2768","--round-no","1",*options])
    with pytest.raises(ValueError):cli.main()
