"""Register the shared stdio server in local agent configuration files."""
import io
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import tomlkit

from afxx import common, integration_json

MCP_AGENTS = ('codex', 'claude-code', 'deepseek-harness', 'opencode')


def _require(condition, message):
    common.require_code(condition, 'MCP_CONFIG_CONFLICT', message)


def _object(parent, key):
    value = parent.setdefault(key, {})
    _require(isinstance(value, dict), f'{key} must be an object')
    return value


def _launch(server, *, combined=False):
    _require('url' not in server and server.get('type', 'local') not in ('http', 'sse', 'remote')
             and server.get('transport', 'stdio') == 'stdio',
             'afxx is registered as an HTTP/remote server; refusing to replace it with stdio')
    args = server.get('command' if combined else 'args', [])
    _require(isinstance(args, list) and all(isinstance(arg, str) for arg in args),
             'existing afxx command arguments must be a list of strings')
    _require(not args or 'mcp' in args, 'existing afxx arguments do not identify an MCP server')
    extra = args[args.index('mcp') + 1:] if 'mcp' in args else []
    # Keep the venv interpreter path, not the resolved symlink target.
    return os.path.abspath(sys.executable), ['-m', 'afxx.cli', 'mcp', *extra]


def _opencode_format(document, requested):
    if requested:
        return requested
    mcp = document.get('mcp', {})
    _require(isinstance(mcp, dict), 'mcp must be an object')
    if 'servers' in mcp:
        return 'v2'
    if any(isinstance(value, dict) and 'type' in value for value in mcp.values()):
        return 'v1'
    if shutil.which('opencode'):
        try:
            result = subprocess.run(['opencode', '--version'], capture_output=True, text=True, timeout=10, check=False)
            match = re.fullmatch(r'(?:opencode\s+)?v?(\d+)\.\d+\.\d+[^\n]*', result.stdout.strip())
            if result.returncode == 0 and match:
                return 'v1' if int(match[1]) == 1 else 'v2'
        except (OSError, subprocess.TimeoutExpired):
            pass
    raise common.WorkflowError('MCP_CONFIG_CONFLICT',
                               'Cannot determine OpenCode config format; pass --opencode-format v1 or v2')


def _target(agent, profile):
    if agent == 'codex':
        return Path(os.environ.get('CODEX_HOME', str(Path.home() / '.codex'))).expanduser() / 'config.toml'
    if agent == 'claude-code':
        override = os.environ.get('CLAUDE_CONFIG_DIR')
        return Path(override).expanduser() / '.claude.json' if override else Path.home() / '.claude.json'
    if agent == 'deepseek-harness':
        root = Path(os.environ.get('DSH_HOME', str(Path.home() / '.dsh'))).expanduser()
        directory = root / 'profiles' / (profile or 'web')
        _require((directory / 'package.json').is_file(),
                 'Initialize the DeepSeek Harness profile first (dsh --profile NAME); then retry')
        return directory / 'cordis.patch.yml'
    override = os.environ.get('OPENCODE_CONFIG')
    if override:
        return Path(override).expanduser()
    root = Path(os.environ.get('XDG_CONFIG_HOME', str(Path.home() / '.config'))).expanduser() / 'opencode'
    candidates = [root / name for name in ('opencode.json', 'opencode.jsonc')]
    present = [path for path in candidates if path.exists()]
    _require(len(present) <= 1, 'Both opencode.json and opencode.jsonc exist; select one with OPENCODE_CONFIG')
    return present[0] if present else candidates[0]


def _codex(original):
    document = tomlkit.parse(original)
    server = _object(_object(document, 'mcp_servers'), 'afxx')
    command, args = _launch(server)
    server['command'], server['args'] = command, args
    return tomlkit.dumps(document), command, args, {}


def _json_agent(original, agent, format):
    text = original or '{}\n'
    document, _ = integration_json.parse(text)
    if agent == 'claude-code':
        fields = ('mcpServers', 'afxx')
        server = _object(_object(document, 'mcpServers'), 'afxx')
        command, args = _launch(server)
        changes = {'type': 'stdio', 'command': command, 'args': args}
        details = {'scope': 'user'}
    else:
        format = _opencode_format(document, format)
        mcp = _object(document, 'mcp')
        _require(not (format == 'v1' and 'servers' in mcp) and
                 not (format == 'v2' and any(isinstance(v, dict) and 'type' in v for v in mcp.values())),
                 'OpenCode format conflicts with the existing mcp structure; migrate it with OpenCode first')
        fields = ('mcp', 'servers', 'afxx') if format == 'v2' else ('mcp', 'afxx')
        servers = _object(mcp, 'servers') if format == 'v2' else mcp
        server = _object(servers, 'afxx')
        command, args = _launch(server, combined=True)
        changes = {'type': 'local', 'command': [command, *args]}
        details = {'format': format}
    for key, value in changes.items():
        if server.get(key) != value:
            text = integration_json.set_field(text, (*fields, key), value)
    return text, command, args, details


def _deepseek(original):
    try:
        from ruamel.yaml import YAML
        from ruamel.yaml.error import YAMLError
    except ImportError as exc:
        raise common.WorkflowError(
            "MCP_DEPENDENCY_MISSING", "Install afxx[mcp] in the current Python environment first") from exc
    yaml = YAML()
    yaml.preserve_quotes = True
    try:
        document = yaml.load(original) if original.strip() else []
    except YAMLError as exc:
        raise common.WorkflowError("MCP_CONFIG_INVALID", "Invalid DeepSeek profile YAML") from exc
    _require(isinstance(document, list), 'DeepSeek profile patch must be a list')
    matches = []

    def visit(entries):
        for entry in entries:
            _require(isinstance(entry, dict), 'DeepSeek patch entries must be objects')
            if 'insert' in entry:
                _require(isinstance(entry['insert'], list), 'DeepSeek insert must be a list')
                visit(entry['insert'])
            config = entry.get('config', {})
            if isinstance(config, dict) and config.get('serverName') == 'afxx':
                _require(entry.get('name') in ('@deepseek-ai/dsh-mcp-client',
                                              '@deepseek-ai/dsh-mcp-manager/server'),
                         'afxx belongs to an unsupported DeepSeek patch row')
                matches.append(config)
            elif entry.get('id') == 'mcp-afxx':
                _require(False, 'mcp-afxx row exists without an identifiable afxx server')
            if isinstance(config, dict) and isinstance(config.get('servers'), dict) and 'afxx' in config['servers']:
                _require(False, 'afxx already belongs to DeepSeek MCP manager settings; migrate that entry first')

    visit(document)
    _require(len(matches) <= 1, 'Multiple afxx entries in DeepSeek profile patch')
    if matches:
        server = matches[0]
    else:
        server = {'serverName': 'afxx', 'transport': 'stdio'}
        document.append({'insert': [{'id': 'mcp-afxx', 'name': '@deepseek-ai/dsh-mcp-client', 'config': server}]})
    command, args = _launch(server)
    if matches and server.get('command') == command and server.get('args') == args and server.get('transport') == 'stdio':
        return original, command, args, {}
    server.update(transport='stdio', command=command, args=args)
    stream = io.StringIO()
    yaml.dump(document, stream)
    return stream.getvalue(), command, args, {}


def upgrade_mcp(*, agent='codex', profile=None, opencode_format=None):
    from importlib.util import find_spec
    common.require_code(agent in MCP_AGENTS, 'INVALID_ARGUMENT', 'Unsupported MCP agent')
    common.require_code(profile is None or (agent == 'deepseek-harness' and
                        re.fullmatch(r'[A-Za-z0-9_-]+', profile)), 'INVALID_ARGUMENT',
                        '--profile is only supported for DeepSeek Harness and must be a profile name')
    common.require_code(opencode_format is None or (agent == 'opencode' and opencode_format in ('v1', 'v2')),
                        'INVALID_ARGUMENT', '--opencode-format is only supported for OpenCode')
    common.require_code(find_spec('mcp') is not None, 'MCP_DEPENDENCY_MISSING',
                        'Install afxx[mcp] in the current Python environment first')
    path = _target(agent, profile).absolute()
    path.parent.mkdir(parents=True, exist_ok=True)
    with common.lock(path.parent / '.afxx-mcp-upgrade.lock'):
        _require(not path.is_symlink(), 'MCP config is a symlink; update its target explicitly')
        original = path.read_text() if path.exists() else ''
        try:
            if agent == 'codex':
                updated, command, args, details = _codex(original)
            elif agent == 'deepseek-harness':
                updated, command, args, details = _deepseek(original)
                details['profile'] = profile or 'web'
            else:
                updated, command, args, details = _json_agent(original, agent, opencode_format)
        except common.WorkflowError:
            raise
        except (ValueError, TypeError, tomlkit.exceptions.ParseError) as exc:
            raise common.WorkflowError('MCP_CONFIG_INVALID', f'Invalid {agent} configuration: {path}') from exc
        backup = None
        if updated != original:
            # Other clients do not share our lock. Refuse an observed concurrent edit.
            _require((path.read_text() if path.exists() else '') == original,
                     'MCP configuration changed during upgrade; retry')
            if path.exists():
                with tempfile.NamedTemporaryFile(prefix=path.name + '.afxx-', suffix='.bak', dir=path.parent, delete=False) as saved:
                    backup = saved.name
                    saved.write(original.encode())
            with tempfile.NamedTemporaryFile(prefix='.afxx-mcp-', dir=path.parent, delete=False) as staged:
                temporary = Path(staged.name)
                staged.write(updated.encode())
            try:
                temporary.replace(path)
            finally:
                temporary.unlink(missing_ok=True)
        return {'agent': agent, 'config': str(path), 'command': command, 'args': args,
                'changed': updated != original, 'backup': backup, **details,
                'reconnect_required': True,
                'message': 'Reconnect the AFXX MCP server or restart the target agent to load the current package.'}
