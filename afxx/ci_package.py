"""Select and pin a PR artifact before downloading or changing an installation."""
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
import platform
import sys
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from afxx import common

BASE = 'https://ascend-ci.obs.cn-north-4.myhuaweicloud.com/CANN/graph-autofusion/ci/package/3175'


def artifact_url(machine, os_id, version):
    if machine == 'aarch64' and os_id == 'ubuntu' and version == '24.04':
        filename = 'cann-graph-autofusion_linux-aarch64_ubuntu24.run'
    elif machine == 'x86_64':
        filename = 'cann-graph-autofusion_linux-x86_64.run'
    else:
        raise common.WorkflowError('PACKAGE_TARGET_UNSUPPORTED', f'没有匹配的流水线包：{machine} {os_id} {version}')
    return f'{BASE}/{filename}'


def headers_identity(headers):
    etag, modified = headers.get('ETag'), headers.get('Last-Modified')
    common.require_code(bool(etag and modified and not etag.startswith('W/')), 'PACKAGE_METADATA_INVALID',
                        '包缺少可靠的 ETag 或 Last-Modified，不能确认')
    size = int(headers.get('Content-Length', '0'))
    common.require_code(size > 0, 'PACKAGE_METADATA_INVALID', '包大小无效')
    stamp = parsedate_to_datetime(modified).astimezone(timezone.utc).isoformat()
    return {'etag': etag, 'last_modified': modified, 'updated_at': stamp, 'size': size}


def preview(c):
    from afxx import jobs
    script = "import json,platform; o=platform.freedesktop_os_release(); print(json.dumps(dict(state='success',machine=platform.machine(),os_id=o.get('ID'),version=o.get('VERSION_ID'))))"
    target = jobs.remote(c, ['python3', '-c', script])
    url = artifact_url(target['machine'], target['os_id'], target['version'])
    try:
        with urlopen(Request(url, method='HEAD'), timeout=30) as response:
            record = headers_identity(response.headers)
    except (OSError, ValueError) as error:
        raise common.WorkflowError('PACKAGE_METADATA_UNAVAILABLE', f'无法查询流水线包：{url}；{error}') from error
    record.update(pr=3175, url=url, environment=c['connection']['environment'], target={k: target[k] for k in ('machine', 'os_id', 'version')})
    record['confirmation'] = common.digest(record)
    return record


def confirm(c, token=None, *, dry_run=False, environment_config=None):
    record = preview(c)
    if environment_config is not None:
        record['confirmation'] = common.digest([record['confirmation'], environment_config])
    if dry_run:
        return record
    if token is not None:
        if token != record['confirmation']:
            raise common.WorkflowError('PACKAGE_CHANGED', '包或目标环境已变化，请重新查看时间并确认',
                                       {'ci_package': record})
        return record
    if not sys.stdin.isatty():
        raise common.WorkflowError('PACKAGE_CONFIRMATION_REQUIRED',
            '请向用户展示包更新时间并确认，再传 --confirm-package <confirmation>；尚未下载或安装', {'ci_package': record})
    updated_at = datetime.fromisoformat(record["updated_at"]).astimezone(timezone(timedelta(hours=8))).isoformat()
    print(f"PR: 3175\n包: {record['url']}\nOBS 包更新时间 (UTC+8): {updated_at}\n"
          f"大小: {record['size']} bytes\nETag: {record['etag']}\n"
          '该时间不证明产物对应 PR 最新提交，请核对是否为预期版本。', file=sys.stderr)
    print('确认下载并安装？[y/N]: ', end='', file=sys.stderr, flush=True)
    common.require_code(input().strip().lower() in ('y', 'yes'), 'PACKAGE_NOT_CONFIRMED', '已取消，未下载或安装')
    return record


def download(record, job):
    target = platform.freedesktop_os_release()
    expected = artifact_url(platform.machine(), target.get('ID'), target.get('VERSION_ID'))
    common.require_code(record['url'] == expected, 'PACKAGE_TARGET_CHANGED', '远端架构或系统与确认时不同')
    package = job / 'packages' / Path(expected).name
    package.parent.mkdir(exist_ok=True)
    temporary = package.with_suffix('.partial')
    common.phase(job, 'package_download')
    print(f"[deploy] downloading {expected} ({record['updated_at']})", flush=True)
    try:
        request = Request(expected, headers={'If-Match': record['etag']})
        with urlopen(request, timeout=60) as response, temporary.open('wb') as output:
            actual = headers_identity(response.headers)
            common.require_code(all(actual[k] == record[k] for k in actual), 'PACKAGE_CHANGED',
                                '确认后的流水线包已变化；请重新确认')
            received = 0
            while chunk := response.read(1024 * 1024):
                output.write(chunk)
                received += len(chunk)
            common.require_code(received == record['size'], 'PACKAGE_DOWNLOAD_FAILED', '包下载不完整')
        temporary.replace(package)
    except HTTPError as error:
        code = 'PACKAGE_CHANGED' if error.code == 412 else 'PACKAGE_DOWNLOAD_FAILED'
        raise common.WorkflowError(code, f'流水线包下载失败：HTTP {error.code}；请重新查询包信息') from error
    except (OSError, URLError) as error:
        raise common.WorkflowError('PACKAGE_DOWNLOAD_FAILED', str(error)) from error
    finally:
        temporary.unlink(missing_ok=True)
    return package
