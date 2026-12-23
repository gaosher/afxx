"""Apply one validated AFX platform snapshot to an initialized environment."""
from copy import copy
from datetime import datetime
import json
import re
import sys

from afxx import ci_package, common, jobs
from afxx.afx import platform
from afxx.environment import runtime, update_client
from afxx.environment.python import validate_selection


def plan(data):
    def value(name, pattern=None):
        key = 'environment.' + name
        row = data.get(key) if isinstance(data, dict) else None
        item = row.get('value') if isinstance(row, dict) else None
        if pattern and not (isinstance(item, str) and re.fullmatch(pattern, item)):
            raise common.WorkflowError('PLATFORM_RESPONSE_INVALID', '平台配置缺失或无效：' + key)
        return item

    version = r'[0-9]+\.[0-9]+\.[0-9]+'
    date = r'[0-9]{8}'
    graph = value('graph_autofusion')
    common.require_code(graph == {'source': 'pipeline', 'version': '3175'}, 'PLATFORM_CONFIG_UNSUPPORTED',
                        'environment.graph_autofusion 仅支持 pipeline 3175')
    toolkit = value('cann_toolkit', date)
    common.require_code(value('cann_ops', date) == toolkit, 'PLATFORM_CONFIG_UNSUPPORTED',
                        '当前更新要求 CANN Toolkit 与 OPS 日期一致')
    triton = value('triton', version)
    nightly = value('triton_ascend', date)
    try:
        datetime.strptime(nightly, '%Y%m%d')
    except ValueError:
        raise common.WorkflowError('PLATFORM_RESPONSE_INVALID', 'environment.triton_ascend 日期无效') from None
    updates = validate_selection(dict(torch=value('torch', version + r'(?:\+cpu)?'),
                                      torch_npu=value('torch_npu', date), cann=toolkit, ops=True,
                                      triton=triton, triton_ascend=triton + '+dev' + nightly))
    return dict(python=value('python', version), updates=updates, graph_autofusion=graph)


def synchronize(c, args, submit):
    target = plan(platform.environment_config(c))
    jobs.local_preflight('update', False, c['connection'])
    probe = "import json,platform; print(json.dumps(dict(state='success',version=platform.python_version())))"
    current = jobs.remote(c, [runtime.python(c), '-I', '-c', probe])['version']
    common.require_code(current == target['python'], 'PYTHON_VERSION_MISMATCH',
                        f"当前 Python {current}，平台要求 {target['python']}；请先准备匹配的虚拟环境")
    print('平台目标：' + json.dumps(target, ensure_ascii=False), file=sys.stderr)
    package = ci_package.confirm(c, args.confirm_package, dry_run=args.dry_run, environment_config=target)
    if args.dry_run:
        return dict(state='confirmation_required', dry_run=True, target=target, ci_package=package)

    updates = target['updates']
    shutdown = update_client.confirm(jobs.environment_update_check(c, updates), args.stop_client)
    step = copy(args)
    step.command = 'update'
    update = submit(step, c, dict(command='update', updates=updates, client_shutdown=shutdown))
    result = dict(target=target, update_job_id=update['job'], update_state=update['state'])
    step = copy(args)
    step.command = 'deploy'
    try:
        deployed = submit(step, c, dict(command='deploy', ci_package=package, ignore_client=False))
    except common.WorkflowError as error:
        raise common.WorkflowError(error.code, '环境更新已成功，流水线包部署未确认成功：' + str(error),
                                   dict(error.data or {}, **result, task_type='deploy')) from error
    return dict(result, state=deployed['state'], phase='sync', workflow_id=deployed['workflow_id'], run=deployed['run'])
