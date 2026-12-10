"""Bounded tensor diagnostics; these statistics do not replace platform acceptance."""
import argparse
import json
import math
import re


def json_value(value):
    if isinstance(value, complex):
        return [json_value(value.real), json_value(value.imag)]
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    return value


def logical_chunk(torch, tensor, start, end):
    if tensor.ndim == 0:
        return tensor.unsqueeze(0)
    indices = torch.arange(start, end, device=tensor.device)
    return tensor[torch.unravel_index(indices, tensor.shape)]


def coordinate(index, shape):
    result = []
    for size in reversed(shape):
        result.append(index % size)
        index //= size
    return list(reversed(result))


def ratio_matches(hint, ratio):
    match = re.fullmatch(r'(<=|<|>=|>|=)?(\d+(?:\.\d+)?)(%)?', str(hint))
    if not match:
        raise ValueError('error_ratio must be a ratio or percentage, optionally prefixed by <, <=, >, >= or =')
    operator, number, percent = match.groups()
    value = float(number) / (100 if percent else 1)
    if not 0 <= value <= 1:
        raise ValueError('error_ratio must be between 0 and 1 (or 0% and 100%)')
    return {'<': ratio < value, '<=': ratio <= value, '>': ratio > value,
            '>=': ratio >= value, '=': math.isclose(ratio, value, abs_tol=1e-12)}[operator or '=']


def equality(torch, left, right, atol, rtol, equal_nan):
    return (torch.isclose(left, right, atol=atol, rtol=rtol, equal_nan=equal_nan)
            if left.is_floating_point() or left.is_complex() else left == right)


def compare(torch, actual, expected, *, atol=0.0, rtol=0.0, equal_nan=False,
            max_examples=32, error_pattern=None, error_ratio=None):
    if type(max_examples) is not int or not 1 <= max_examples <= 1024:
        raise ValueError("max_examples must be between 1 and 1024")
    if error_pattern not in (None, "all", "scattered"):
        raise ValueError("error_pattern must be all or scattered")
    if error_ratio is not None:
        ratio_matches(error_ratio, 0)
    if any(not math.isfinite(value) or value < 0 for value in (atol, rtol)):
        raise ValueError('atol and rtol must be finite and nonnegative')
    if not isinstance(actual, torch.Tensor) or not isinstance(expected, torch.Tensor):
        raise ValueError('expected two tensors')
    report = {
        'purpose': 'diagnostic_only',
        'rule': {'floating': 'torch.isclose', 'integer': 'exact',
                 'atol': atol, 'rtol': rtol, 'equal_nan': equal_nan},
        'actual': {'shape': list(actual.shape), 'dtype': str(actual.dtype), 'device': str(actual.device)},
        'expected': {'shape': list(expected.shape), 'dtype': str(expected.dtype), 'device': str(expected.device)},
    }
    if actual.shape != expected.shape or actual.dtype != expected.dtype:
        return dict(report, matched=False, reason='shape_or_dtype_mismatch')

    mismatches, max_abs = 0, None
    first_indices, special = [], {}
    maximum_index, maximum_error = None, -1
    counts = {side: {'nan': 0, 'inf': 0} for side in ('actual', 'expected')}
    for start in range(0, actual.numel(), 65536):
        end = min(start + 65536, actual.numel())
        left = logical_chunk(torch, actual.detach(), start, end).cpu()
        right = logical_chunk(torch, expected.detach(), start, end).cpu()
        equal = equality(torch, left, right, atol, rtol, equal_nan)
        if left.is_floating_point() or left.is_complex():
            for side, value in (('actual', left), ('expected', right)):
                counts[side]['nan'] += int(torch.isnan(value).sum())
                counts[side]['inf'] += int(torch.isinf(value).sum())
            left_finite, right_finite = torch.isfinite(left), torch.isfinite(right)
            for category, mask in (
                ('actual_nonfinite', ~left_finite & right_finite),
                ('expected_nonfinite', left_finite & ~right_finite),
                ('both_nonfinite', ~left_finite & ~right_finite),
            ):
                positions = torch.nonzero(mask & ~equal).flatten()
                if category not in special and positions.numel():
                    special[category] = start + int(positions[0])
            finite = left_finite & right_finite
            if finite.any():
                dtype = torch.complex128 if left.is_complex() else torch.float64
                error = (left[finite].to(dtype) - right[finite].to(dtype)).abs().max().item()
                max_abs = max(max_abs or 0, error)
                failing = torch.nonzero(finite & ~equal).flatten()
                if failing.numel():
                    errors = (left[failing].to(dtype) - right[failing].to(dtype)).abs()
                    peak = int(errors.argmax())
                    if errors[peak].item() > maximum_error:
                        maximum_error = errors[peak].item()
                        maximum_index = start + int(failing[peak])
        else:
            equal = left == right
        mismatches += int((~equal).sum())
        if len(first_indices) < max_examples:
            first_indices.extend(start + i for i in torch.nonzero(~equal).flatten()[:max_examples-len(first_indices)].tolist())

    ratio = mismatches / actual.numel() if actual.numel() else 0.0
    pattern = 'none' if not mismatches else 'all' if mismatches == actual.numel() else 'scattered'
    discrepancies = []
    if error_pattern is not None and error_pattern != pattern:
        discrepancies.append('error_pattern')
    if error_ratio is not None and not ratio_matches(error_ratio, ratio):
        discrepancies.append('error_ratio')
    # Always use measured distribution, including when platform hints are stale.
    if mismatches <= max_examples:
        selected = list(first_indices)
        strategy = 'all_mismatches'
    else:
        selected = list(dict.fromkeys([*special.values(), *([maximum_index] if maximum_index is not None else [])]))[:max_examples]
        remaining = max_examples - len(selected)
        ranks = {round(i * (mismatches - 1) / (remaining - 1)) for i in range(remaining)} if remaining > 1 else ({0} if remaining else set())
        seen = 0
        for start in range(0, actual.numel(), 65536):
            end = min(start + 65536, actual.numel())
            left = logical_chunk(torch, actual.detach(), start, end).cpu()
            right = logical_chunk(torch, expected.detach(), start, end).cpu()
            failures = torch.nonzero(~equality(torch, left, right, atol, rtol, equal_nan)).flatten()
            for rank in sorted(ranks):
                if seen <= rank < seen + failures.numel():
                    index = start + int(failures[rank - seen])
                    if index not in selected and len(selected) < max_examples:
                        selected.append(index)
            seen += failures.numel()
        strategy = 'spread_and_extremes' if pattern == 'all' else 'spread_and_boundaries'

    def point(index):
        coord = coordinate(index, actual.shape)
        left, right = actual.detach()[tuple(coord)].cpu(), expected.detach()[tuple(coord)].cpu()
        return {'coord': coord, 'actual': json_value(left.item()), 'expected': json_value(right.item()),
                'matched': bool(equality(torch, left, right, atol, rtol, equal_nan))}

    examples = []
    for index in sorted(selected):
        example = point(index)
        example['selection_reasons'] = [name for name, position in special.items() if position == index]
        if index == maximum_index:
            example['selection_reasons'].append('max_finite_abs')
        if not example['selection_reasons']:
            example['selection_reasons'] = ['all_mismatches' if mismatches <= max_examples else 'spread']
        if pattern == 'scattered':
            example['neighbors'] = [point(i) for i in (index - 1, index + 1) if 0 <= i < actual.numel()]
        examples.append(example)
    sampling = {'strategy': strategy, 'max_examples': max_examples, 'actual_pattern': pattern,
                'platform_hint': {'error_pattern': error_pattern, 'error_ratio': error_ratio},
                'hint_discrepancies': discrepancies, 'truncated': mismatches > len(examples),
                'neighbor_order': 'logical_row_major'}

    return dict(report, matched=mismatches == 0, elements=actual.numel(), mismatches=mismatches,
                mismatch_ratio=mismatches / actual.numel() if actual.numel() else 0.0,
                max_finite_abs=json_value(max_abs), nonfinite=counts, sampling=sampling, mismatch_examples=examples)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--actual', required=True, help='torch.save tensor file')
    parser.add_argument('--expected', required=True, help='torch.save reference tensor file')
    parser.add_argument('--atol', type=float, default=0.0)
    parser.add_argument('--rtol', type=float, default=0.0)
    parser.add_argument('--equal-nan', action='store_true')
    parser.add_argument('--max-examples', type=int, default=32)
    parser.add_argument('--error-pattern', choices=['all', 'scattered'])
    parser.add_argument('--error-ratio', help='platform ratio, e.g. 100%, <=0.1%, or 0.01')
    args = parser.parse_args()
    import torch
    report = compare(torch, torch.load(args.actual, map_location='cpu', weights_only=True),
                     torch.load(args.expected, map_location='cpu', weights_only=True),
                     atol=args.atol, rtol=args.rtol, equal_nan=args.equal_nan,
                     max_examples=args.max_examples, error_pattern=args.error_pattern, error_ratio=args.error_ratio)
    print(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False))
    return 0 if report['matched'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
