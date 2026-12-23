import json
import sys
from pathlib import Path

import pytest
import tomlkit

from afxx import cli, common, integration, skills


def test_skills_upgrade_backups_and_removes_obsolete_files(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, 'home', lambda: tmp_path)
    skills.install()
    target = tmp_path/'.agents/skills/afx-issue-repair'
    (target/'SKILL.md').write_text('old')
    (target/'obsolete.txt').write_text('old resource')
    result = skills.install(upgrade=True, backup=True)
    entry = result['skills'][0]
    assert Path(entry['backup'], 'SKILL.md').read_text() == 'old'
    assert not (target/'obsolete.txt').exists()
    assert skills.contents(target) == skills.contents(skills.bundled_skills().joinpath('afx-issue-repair'))
    assert all(e['reused'] for e in skills.install(upgrade=True)['skills'])


def test_mcp_upgrade_preserves_settings(tmp_path, monkeypatch):
    monkeypatch.setenv('CODEX_HOME', str(tmp_path))
    path = tmp_path/'config.toml'
    original = '''# keep comment
model = "test"
[mcp_servers.afxx]
command = "/old/afxx"
args = ["mcp", "--config", "/custom/config.yaml"]
enabled = false
startup_timeout_sec = 90
[mcp_servers.afxx.env]
EXAMPLE = "keep"
[mcp_servers.other]
command = "other"
'''
    path.write_text(original)
    result = integration.upgrade_mcp()
    assert Path(result['backup']).read_text() == original
    doc = tomlkit.loads(path.read_text())
    assert '# keep comment' in path.read_text()
    server = doc['mcp_servers']['afxx']
    assert server['command'] == sys.executable
    assert server['args'] == ['-m','afxx.cli','mcp','--config','/custom/config.yaml']
    assert server['enabled'] is False and server['env']['EXAMPLE'] == 'keep'
    assert doc['mcp_servers']['other']['command'] == 'other'
    assert result['reconnect_required']
    assert not integration.upgrade_mcp()['changed']


def test_mcp_http_conflict(tmp_path, monkeypatch):
    monkeypatch.setenv('CODEX_HOME', str(tmp_path))
    p=tmp_path/'config.toml';p.write_text('[mcp_servers.afxx]\nurl="https://example.test"\n')
    with pytest.raises(common.WorkflowError, match='HTTP'):
        integration.upgrade_mcp()
    assert 'url=' in p.read_text()


@pytest.mark.parametrize('group', ['skills', 'mcp'])
def test_upgrade_cli(group, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(Path, 'home', lambda: tmp_path)
    monkeypatch.setenv('CODEX_HOME', str(tmp_path/'codex'))
    monkeypatch.setattr(sys, 'argv', ['afxx', group, 'upgrade', '--agent', 'codex'])
    assert cli.cli() == 0
    result=json.loads(capsys.readouterr().out)
    assert result['ok'] and result['command'] == group+' upgrade'


@pytest.fixture
def agent_home(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, 'home', lambda: tmp_path)
    for key in ('CODEX_HOME', 'CLAUDE_CONFIG_DIR', 'OPENCODE_CONFIG', 'XDG_CONFIG_HOME', 'DSH_HOME'):
        monkeypatch.delenv(key, raising=False)
    return tmp_path


def test_claude_registration_preserves_user_and_project_state(agent_home):
    path = agent_home / '.claude.json'
    original = json.dumps({'account': {'id': 'keep'}, 'projects': {'/repo': {'mcpServers': {'other': {}}}},
                           'mcpServers': {'afxx': {'type': 'stdio', 'command': '/old/afxx',
                               'args': ['mcp', '--config', '/custom.yaml'], 'env': {'KEEP': 'yes'}},
                               'other': {'command': 'other'}}})
    path.write_text(original)
    result = integration.upgrade_mcp(agent='claude-code')
    data = json.loads(path.read_text())
    assert Path(result['backup']).read_text() == original
    assert data['account'] == {'id': 'keep'}
    assert data['projects'] == json.loads(original)['projects']
    assert data['mcpServers']['other'] == {'command': 'other'}
    assert data['mcpServers']['afxx']['env'] == {'KEEP': 'yes'}
    assert data['mcpServers']['afxx']['args'][-2:] == ['--config', '/custom.yaml']
    assert not integration.upgrade_mcp(agent='claude-code')['changed']


def test_claude_custom_home(agent_home, monkeypatch):
    monkeypatch.setenv('CLAUDE_CONFIG_DIR', str(agent_home / 'account'))
    result = integration.upgrade_mcp(agent='claude-code')
    assert result['config'] == str(agent_home / 'account/.claude.json')
    assert not (agent_home / '.claude.json').exists()


@pytest.mark.parametrize('format', ['v1', 'v2'])
def test_opencode_jsonc_preserves_comments_settings_and_args(agent_home, format):
    path = agent_home / '.config/opencode/opencode.jsonc'
    path.parent.mkdir(parents=True)
    settings = '''
      // tools remain disabled until the user enables them
      "afxx": {"type": "local", "command": ["/old/afxx", "mcp", "--config", "/custom.yaml"],
               "SWITCH": FLAG, "environment": {"TEXT": "// literal, } /* literal */"},},
      "other": {"type": "remote", "url": "https://example.test"},
    '''.replace('SWITCH', 'enabled' if format == 'v1' else 'disabled').replace('FLAG', 'false' if format == 'v1' else 'true')
    original = '{/*keep*/"model":"keep", "mcp": {' + (
        '"servers": {' + settings + '}, "timeout": {"call": 9000},' if format == 'v2' else settings) + '}}'
    path.write_text(original)
    result = integration.upgrade_mcp(agent='opencode')
    data, _ = integration.integration_json.parse(path.read_text())
    servers = data['mcp']['servers'] if format == 'v2' else data['mcp']
    assert '/*keep*/' in path.read_text() and '// tools remain' in path.read_text()
    assert servers['afxx']['environment']['TEXT'] == '// literal, } /* literal */'
    assert servers['afxx']['command'] == [sys.executable, '-m', 'afxx.cli', 'mcp', '--config', '/custom.yaml']
    assert servers['afxx'].get('enabled', False) is False
    assert servers['afxx'].get('disabled', True) is True
    assert servers['other']['url'] == 'https://example.test'
    assert data['model'] == 'keep'
    assert result['format'] == format
    assert not integration.upgrade_mcp(agent='opencode')['changed']


@pytest.mark.parametrize('version,format', [('1.18.31', 'v1'), ('2.0.0', 'v2')])
def test_opencode_new_config_detects_installed_major(agent_home, monkeypatch, version, format):
    import subprocess
    monkeypatch.setattr(integration.shutil, 'which', lambda _: '/fake/opencode')
    monkeypatch.setattr(integration.subprocess, 'run', lambda *a, **kw: subprocess.CompletedProcess(a, 0, version, ''))
    result = integration.upgrade_mcp(agent='opencode')
    assert result['format'] == format
    assert result['config'] == str(agent_home / '.config/opencode/opencode.json')


def test_opencode_explicit_path_format_and_ambiguous_files(agent_home, monkeypatch):
    root = agent_home / '.config/opencode'
    root.mkdir(parents=True)
    for suffix in ('json', 'jsonc'):
        (root / ('opencode.' + suffix)).write_text('{}')
    with pytest.raises(common.WorkflowError, match='Both'):
        integration.upgrade_mcp(agent='opencode')
    path = agent_home / 'custom.jsonc'
    monkeypatch.setenv('OPENCODE_CONFIG', str(path))
    monkeypatch.setattr(integration.shutil, 'which', lambda _: None)
    with pytest.raises(common.WorkflowError, match='format'):
        integration.upgrade_mcp(agent='opencode')
    assert not path.exists()
    assert integration.upgrade_mcp(agent='opencode', opencode_format='v2')['format'] == 'v2'
    assert all((root / ('opencode.' + suffix)).read_text() == '{}' for suffix in ('json', 'jsonc'))


def dsh_profile(home, name='web'):
    directory = home / '.dsh/profiles' / name
    directory.mkdir(parents=True)
    (directory / 'package.json').write_text('{"dsh":{"profile":{"bundles":[]}}}')
    return directory / 'cordis.patch.yml'


def test_deepseek_patch_preserves_tags_comments_and_existing_rows(agent_home):
    from ruamel.yaml import YAML
    path = dsh_profile(agent_home)
    original = '''# keep profile
- id: unrelated
  config:
    token: !!js process.env.EXAMPLE_TOKEN
- insert:
  - id: mcp-afxx
    name: '@deepseek-ai/dsh-mcp-client'
    disabled: true
    config:
      serverName: afxx
      transport: stdio
      command: /old/afxx
      args: [mcp, --config, /custom.yaml]
      toolCallTimeoutMs: 90000
'''
    path.write_text(original)
    result = integration.upgrade_mcp(agent='deepseek-harness')
    assert Path(result['backup']).read_text() == original
    text = path.read_text()
    assert '# keep profile' in text and '!!js process.env.EXAMPLE_TOKEN' in text
    document = YAML().load(text)
    row = document[1]['insert'][0]
    assert row['disabled'] is True
    assert row['config']['toolCallTimeoutMs'] == 90000
    assert row['config']['args'][-2:] == ['--config', '/custom.yaml']
    assert not integration.upgrade_mcp(agent='deepseek-harness')['changed']


def test_deepseek_new_named_profile_and_home_override(agent_home, monkeypatch):
    from ruamel.yaml import YAML
    with pytest.raises(common.WorkflowError, match='Initialize'):
        integration.upgrade_mcp(agent='deepseek-harness')
    path = dsh_profile(agent_home, 'work')
    monkeypatch.setenv('DSH_HOME', str(agent_home / '.dsh'))
    result = integration.upgrade_mcp(agent='deepseek-harness', profile='work')
    assert result['config'] == str(path) and result['profile'] == 'work'
    row = YAML().load(path.read_text())[0]['insert'][0]
    assert row['config']['command'] == sys.executable
    assert row['name'] == '@deepseek-ai/dsh-mcp-client'
    assert not integration.upgrade_mcp(agent='deepseek-harness', profile='work')['changed']


@pytest.mark.parametrize('agent,filename,content', [
    ('claude-code', '.claude.json', '{"mcpServers":{"afxx":{"type":"http","url":"https://example.test"}}}'),
    ('claude-code', '.claude.json', '{"mcpServers":{"afxx":{"args":["something-else"]}}}'),
    ('claude-code', '.claude.json', '{"mcpServers":[]}'),
    ('claude-code', '.claude.json', '{"mcpServers":{},"mcpServers":{}}'),
    ('claude-code', '.claude.json', '{broken'),
    ('opencode', '.config/opencode/opencode.json', '{"mcp":{"afxx":{"type":"remote","url":"https://example.test"}}}'),
    ('opencode', '.config/opencode/opencode.json', '{"mcp":{"servers":{"afxx":false}}}'),
])
def test_rejected_config_is_not_modified(agent_home, agent, filename, content):
    path = agent_home / filename
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    with pytest.raises(common.WorkflowError):
        integration.upgrade_mcp(agent=agent)
    assert path.read_text() == content
    assert not list(path.parent.glob('*.bak'))


@pytest.mark.parametrize('content', [
    'not-a-list',
    '[broken',
    '- id: mcp-afxx\n  name: other\n',
    '- id: manager\n  config:\n    servers:\n      afxx: {}\n',
    '- insert:\n  - id: remote\n    name: "@deepseek-ai/dsh-mcp-client"\n    config:\n      serverName: afxx\n      transport: streamable-http\n      url: https://example.test\n',
])
def test_deepseek_rejects_conflicts_and_malformed_patch(agent_home, content):
    path = dsh_profile(agent_home)
    path.write_text(content)
    with pytest.raises(common.WorkflowError):
        integration.upgrade_mcp(agent='deepseek-harness')
    assert path.read_text() == content


@pytest.mark.parametrize('agent,extra', [
    ('claude-code', []), ('opencode', ['--opencode-format', 'v1']),
    ('deepseek-harness', ['--profile', 'web']),
])
def test_new_agent_cli_without_workflow_config(agent_home, monkeypatch, capsys, agent, extra):
    if agent == 'deepseek-harness':
        dsh_profile(agent_home)
    monkeypatch.setattr(sys, 'argv', ['afxx', 'mcp', 'upgrade', '--agent', agent, *extra])
    assert cli.cli() == 0
    result = json.loads(capsys.readouterr().out)
    assert result['data']['agent'] == agent and result['data']['reconnect_required']


@pytest.mark.parametrize('options', [
    {'agent': 'codex', 'profile': 'web'}, {'agent': 'claude-code', 'opencode_format': 'v2'},
    {'agent': 'deepseek-harness', 'profile': '../outside'},
])
def test_agent_specific_options_rejected(agent_home, options):
    with pytest.raises(common.WorkflowError) as error:
        integration.upgrade_mcp(**options)
    assert error.value.code == 'INVALID_ARGUMENT'


@pytest.mark.parametrize('agent', integration.MCP_AGENTS)
def test_generated_registration_starts_shared_stdio_server(agent_home, agent):
    """Exercise the actual command consumed by each host, without any remote work."""
    import asyncio
    import os

    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    from ruamel.yaml import YAML

    if agent == 'deepseek-harness':
        dsh_profile(agent_home)
    options = {'opencode_format': 'v2'} if agent == 'opencode' else {}
    result = integration.upgrade_mcp(agent=agent, **options)
    text = Path(result['config']).read_text()
    if agent == 'codex':
        server = tomlkit.loads(text)['mcp_servers']['afxx']
    elif agent == 'claude-code':
        server = json.loads(text)['mcpServers']['afxx']
    elif agent == 'opencode':
        entry = json.loads(text)['mcp']['servers']['afxx']
        server = {'command': entry['command'][0], 'args': entry['command'][1:]}
    else:
        server = YAML().load(text)[0]['insert'][0]['config']

    async def check():
        params = StdioServerParameters(command=server['command'], args=server['args'],
                                      env=dict(os.environ, HOME=str(agent_home)))
        async with (stdio_client(params) as (reader, writer),
                    ClientSession(reader, writer) as session):
            await session.initialize()
            tools = await session.list_tools()
            assert {'afxx_help', 'afxx_operation_status', 'afxx_evidence_fetch'} <= {t.name for t in tools.tools}
            help_result = await session.call_tool('afxx_help', {'command': 'deploy'})
            assert not help_result.isError and '--workflow-id' in help_result.content[0].text
            error = await session.call_tool('afxx_run', {'command': 'issue list', 'config': str(agent_home / 'missing.yaml')})
            assert error.isError and error.structuredContent['ok'] is False
            assert error.structuredContent['error']['code'] == 'CONFIG_INVALID'
            assert 'CONFIG_INVALID' in error.content[0].text
    asyncio.run(check())
