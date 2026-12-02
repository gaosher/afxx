"""Bounded concurrent reads of execution details through the public platform API."""
from concurrent.futures import ThreadPoolExecutor
import re

from afxx import common, query_views
from afxx.afx import platform


def query(c, exec_uuids, *, full=False, section=None, offset=None, limit=None):
    common.require(isinstance(exec_uuids, (list, tuple)) and 1 <= len(exec_uuids) <= 20,
                   "exec-uuids must contain 1 to 20 execution UUIDs")
    common.require(all(isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_-]{8,64}", value)
                       for value in exec_uuids), "invalid execution UUID")
    query_views.validate_execution_query(full, section, offset, limit)

    def read(identity):
        try:
            raw = platform.execution_detail(c, identity)
            data = query_views.execution(raw, full=full, section=section, offset=offset, limit=limit)
            return dict(exec_uuid=identity, ok=True, data=data, error=None)
        except common.WorkflowError as error:
            detail = dict(code=error.code, message=str(error))
        except Exception as error:
            detail = dict(code="EXECUTION_QUERY_FAILED",
                          message=f"执行记录查询或解析失败（{type(error).__name__}）")
        return dict(exec_uuid=identity, ok=False, data=None, error=detail)

    identities = list(dict.fromkeys(exec_uuids))
    with ThreadPoolExecutor(max_workers=min(4, len(identities))) as pool:
        records = dict(zip(identities, pool.map(read, identities)))
    items = [records[identity] for identity in exec_uuids]
    succeeded = sum(item["ok"] for item in items)
    return dict(total=len(items), unique_count=len(identities), succeeded=succeeded,
                failed=len(items) - succeeded, items=items)
