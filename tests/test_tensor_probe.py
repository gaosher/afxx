"""CPU checks for diagnostic statistics and wrapper observation invariants."""
import json
from pathlib import Path
import subprocess
import sys

import pytest

torch = pytest.importorskip('torch')
SCRIPTS = Path(__file__).resolve().parents[1] / 'skills/afx-issue-repair/scripts'
sys.path.insert(0, str(SCRIPTS))
from tensor_compare import compare
from probe_wrapper import instrument


def test_noncontiguous_coordinates_and_chunk_boundary():
    expected = torch.arange(70000, dtype=torch.float32).reshape(2, 35000).T
    actual = expected.clone()
    actual[33000, 1] += 2
    result = compare(torch, actual, expected)
    assert result['mismatches'] == 1
    assert result['max_finite_abs'] == 2
    assert result['mismatch_examples'][0]['coord'] == [33000, 1]
    assert result['mismatch_ratio'] == 1 / 70000


def test_nan_inf_and_tolerance_are_explicit():
    actual = torch.tensor([float('nan'), float('inf'), -float('inf'), 1.01])
    expected = torch.tensor([float('nan'), float('inf'), float('inf'), 1.0])
    result = compare(torch, actual, expected, atol=.02)
    assert result['mismatches'] == 2
    assert result['nonfinite']['actual'] == {'nan': 1, 'inf': 2}
    assert compare(torch, actual, expected, atol=.02, equal_nan=True)['mismatches'] == 1
    json.dumps(result, allow_nan=False)


@pytest.mark.parametrize('actual,expected,matched', [
    (torch.tensor(1), torch.tensor(2), False),
    (torch.empty(0), torch.empty(0), True),
    (torch.tensor([1]), torch.tensor([1.0]), False),
    (torch.ones(1), torch.ones(2), False),
    (torch.tensor([1+2j]), torch.tensor([1+3j]), False),
    (torch.tensor([True]), torch.tensor([True]), True),
])
def test_tensor_kinds(actual, expected, matched):
    assert compare(torch, actual, expected)['matched'] is matched


@pytest.mark.parametrize('value', [-1, float('inf'), float('nan')])
def test_invalid_tolerance(value):
    with pytest.raises(ValueError):
        compare(torch, torch.ones(1), torch.ones(1), atol=value)


def test_standalone_compare(tmp_path):
    for name, tensor in [('a', torch.tensor([1.])), ('b', torch.tensor([2.]))]:
        torch.save(tensor, tmp_path / (name + '.pt'))
    result = subprocess.run([sys.executable, str(SCRIPTS/'tensor_compare.py'),
                             '--actual', str(tmp_path/'a.pt'), '--expected', str(tmp_path/'b.pt'),
                             '--error-pattern', 'all', '--error-ratio', '100%', '--max-examples', '4'],
                            capture_output=True, text=True)
    assert result.returncode == 1
    report = json.loads(result.stdout)
    assert report['purpose'] == 'diagnostic_only'
    assert report['sampling']['hint_discrepancies'] == []
    assert report['sampling']['max_examples'] == 4


@pytest.mark.parametrize('baseline,reference,exit_code,reproduced,compared', [
    (2, 3, 0, True, False), (3, 2, 1, False, True), (2, None, 0, True, None),
])
def test_probe_separates_reproduction_from_reference(tmp_path, baseline, reference, exit_code, reproduced, compared):
    wrapper = tmp_path/'wrapper.py'
    wrapper.write_text('def call(args):\n    x = args[0]\n    x.add_(1)\n    return (x,)\n')
    setup = tmp_path/'setup.py'
    setup.write_text(f'import torch\ndef prepare():\n    return ([torch.tensor([1.])], [torch.tensor([{baseline}.])], {{"ref": torch.tensor([{reference or 0}.])}})\n')
    probe = {'name': 'after', 'tensor': 'x', 'anchor': 'x.add_(1)', 'position': 'after', 'coords': [[0]]}
    if reference is not None:
        probe['reference'] = 'ref'
        probe['error_pattern'] = 'all'
        probe['error_ratio'] = '100%'
    probes = tmp_path/'probes.json'
    probes.write_text(json.dumps([probe]))
    result = subprocess.run([sys.executable, str(SCRIPTS/'probe_wrapper.py'), '--wrapper', str(wrapper),
                             '--setup', str(setup), '--probes', str(probes),
                             '--atol', '100' if baseline == 3 else '0'], capture_output=True, text=True)
    assert result.returncode == exit_code, result.stderr
    report = json.loads(result.stdout)
    assert report['output_reproduction']['matched'] is reproduced
    assert report['reference_comparisons']['matched'] is compared
    if reference is not None:
        assert report['probes']['after']['comparison']['sampling']['platform_hint']['error_pattern'] == 'all'
    assert report['probes']['after']['samples'][0]['value'] == 2
    assert wrapper.read_text().count('_afxx_probe') == 0


@pytest.mark.parametrize('source', [
    'def call(args):\n    x = args[0]\n    x = args[0]\n',
    'def call(args):\n    x = (\n        args[0]\n    )\n',
])
def test_probe_rejects_ambiguous_or_missing_anchor(source):
    with pytest.raises(ValueError, match='anchor matched'):
        instrument(source, [{'name': 'x', 'tensor': 'x', 'anchor': 'x = args[0]', 'position': 'after'}])


def test_sparse_keeps_all_and_neighbors_and_reports_stale_hint():
    expected = torch.zeros(1000)
    actual = expected.clone()
    actual[500] = 2
    result = compare(torch, actual, expected, error_pattern='all', error_ratio='100%')
    assert result['sampling']['hint_discrepancies'] == ['error_pattern', 'error_ratio']
    assert result['sampling']['strategy'] == 'all_mismatches'
    assert result['mismatch_examples'][0]['coord'] == [500]
    assert all(p['matched'] for p in result['mismatch_examples'][0]['neighbors'])
    assert not result['sampling']['truncated']


def test_full_failure_spreads_across_tensor_and_keeps_peak():
    actual, expected = torch.ones(100000), torch.zeros(100000)
    actual[55555] = 100
    result = compare(torch, actual, expected, max_examples=8, error_pattern='all', error_ratio='100%')
    coords = {p['coord'][0] for p in result['mismatch_examples']}
    assert {0, 55555, 99999} <= coords
    assert len(coords) <= 8
    assert result['sampling']['hint_discrepancies'] == []
    assert result['sampling']['truncated']
    assert all('neighbors' not in p for p in result['mismatch_examples'])


def test_nonfinite_categories_survive_sampling_budget():
    actual, expected = torch.ones(1000), torch.zeros(1000)
    actual[900] = float('nan')
    expected[901] = float('inf')
    actual[902], expected[902] = float('inf'), -float('inf')
    result = compare(torch, actual, expected, max_examples=8)
    reasons = {r for p in result['mismatch_examples'] for r in p['selection_reasons']}
    assert {'actual_nonfinite', 'expected_nonfinite', 'both_nonfinite'} <= reasons
    assert len(result['mismatch_examples']) <= 8
    json.dumps(result, allow_nan=False)


@pytest.mark.parametrize('hint,discrepancy', [('<=0.1%', False), ('<0.1%', True), ('0.001', False), ('>=1%', True)])
def test_platform_ratio_buckets(hint, discrepancy):
    actual, expected = torch.zeros(1000), torch.zeros(1000)
    actual[0] = 1
    result = compare(torch, actual, expected, error_pattern='scattered', error_ratio=hint)
    assert ('error_ratio' in result['sampling']['hint_discrepancies']) is discrepancy


@pytest.mark.parametrize('options', [{'max_examples': 0}, {'max_examples': 1025}, {'error_ratio': '200%'},
                                     {'error_ratio': 'nan'}, {'error_pattern': 'unknown'}])
def test_invalid_sampling_options(options):
    with pytest.raises(ValueError):
        compare(torch, torch.zeros(1), torch.zeros(1), **options)
