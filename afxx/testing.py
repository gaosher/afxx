"""Run repository-owned tests using the same source and environment contract as deploy."""
from typing import Literal, get_args

from afxx import build_resources, common, execution, source
from afxx.environment import runtime


TestModule = Literal[
    'all', 'mlir', 'att', 'autofuse_utils', 'optimize', 'codegen', 'common',
    'ascendc_api', 'framework', 'ascir', 'tools', 'backend', 'e2e',
    'v35_1', 'v35_2', 'v35_3',
]
TEST_MODULES = get_args(TestModule)
TEST_SUITES = ('all', 'ut', 'st')
UT_ONLY_MODULES = {'autofuse_utils'}
ST_ONLY_MODULES = {'ascir', 'tools', 'backend', 'e2e', 'v35_1', 'v35_2', 'v35_3'}


def suite_flags(c, module, suite):
    common.require_code(module in TEST_MODULES and suite in TEST_SUITES,
                        'INVALID_ARGUMENT', 'test requires a supported module and suite=all|ut|st')
    if module == 'mlir':
        common.require_code(c['build']['llvm_build_dir'] and c['build']['lld_bin'], 'INVALID_ARGUMENT',
                            'MLIR tests require build.llvm_build_dir and build.lld_bin')
        if suite == 'all':
            # Older source snapshots use the MLIR script's default suite selection.
            return []
    supported = []
    if module not in ST_ONLY_MODULES:
        supported.append('ut')
    if module not in UT_ONLY_MODULES:
        supported.append('st')
    common.require_code(suite == 'all' or suite in supported, 'INVALID_ARGUMENT',
                        f'test module={module} does not support suite={suite}; use all or {"|".join(supported)}')
    return ['-u' if option == 'ut' else '-s' for option in (supported if suite == 'all' else [suite])]


def execute(c, job, request):
    module, suite = request.get('module'), request.get('suite')
    flags = suite_flags(c, module, suite)
    common.phase(job, 'test_lock_wait')
    with (common.lock(runtime.venv_lock(c), shared=True), common.lock(source.lock_path(c)),
          common.lock(runtime.registry(c).with_suffix('.lock'), shared=True)):
        execution.record_environment(c, job)
        env = runtime.environment(c, mlir_toolchain=module == 'mlir')
        runtime.venv_preflight(c, env, job, 'deploy')
        common.phase(job, 'sync')
        directory, manifest = source.sync_source(c, job)
        script = directory / 'scripts/test/run_autofuse_test.sh'
        common.require_code(script.is_file() and script.resolve().is_relative_to(directory.resolve()),
                            'TEST_SCRIPT_MISSING', 'source must contain scripts/test/run_autofuse_test.sh')
        build = directory / 'build'
        common.require(not build.is_symlink(), 'build directory may not be a symlink')
        configured_jobs = c['build'].get('jobs')
        resources = (build_resources.detect() if configured_jobs is None else
                     {'jobs': configured_jobs, 'source': 'config', 'warnings': []})
        argv = ['bash', 'scripts/test/run_autofuse_test.sh', '-m', module, '-j', str(resources['jobs']), *flags]
        common.update_record(job / 'result.json', state='running', module=module, suite=suite,
                             command=argv, build_resources=resources,
                             source={'base_commit': manifest['base_commit'], 'snapshot_sha256': manifest['sha256']},
                             build_environment={k: env[k] for k in
                                 ('CC', 'CXX', 'LLVM_BUILD_DIR', 'LLD_BIN', 'ASCEND_HOME_PATH', 'ASCEND_INSTALL_PATH') if k in env},
                             log=str(job / 'job.log'))
        common.phase(job, 'test', build_resources=resources)
        try:
            completed = common.run(argv, cwd=directory, env=env, check=False)
            common.update_record(job / 'result.json', exit_code=completed.returncode)
            common.require_code(completed.returncode == 0, 'TEST_FAILED',
                                f'repository test script exited with {completed.returncode}')
        except Exception as error:
            common.update_record(job / 'result.json', state='failed', passed=False,
                                 error=str(error), error_code=getattr(error, 'code', 'TEST_FAILED'))
            raise
        common.update_record(job / 'result.json', state='success', passed=True, exit_code=0)
