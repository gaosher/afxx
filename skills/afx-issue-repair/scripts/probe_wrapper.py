"""Run a generated Torch wrapper with bounded, read-only tensor observations."""

import argparse
import ast
from collections import defaultdict
from contextlib import redirect_stdout
import json
import math
from pathlib import Path
import runpy
import sys

from tensor_compare import compare, json_value


def instrument(source, probes):
    lines = source.splitlines(keepends=True)
    statements = {
        node.lineno - 1
        for node in ast.walk(ast.parse(source))
        if isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign, ast.Expr, ast.Delete))
        and node.lineno == node.end_lineno
    }
    before, after = defaultdict(list), defaultdict(list)
    names = set()
    for probe in probes:
        name, tensor = probe["name"], probe["tensor"]
        position, anchor = probe["position"], probe["anchor"]
        if not name or name in names or not tensor.isidentifier():
            raise ValueError(f"invalid or duplicate probe: {name!r}")
        names.add(name)
        if position not in {"before", "after"} or not anchor.strip():
            raise ValueError(f"{name}: expected a nonempty anchor and before/after")
        matches = [i for i, line in enumerate(lines) if line.strip() == anchor.strip()]
        if len(matches) != 1:
            raise ValueError(f"{name}: anchor matched {len(matches)} lines, expected one")
        index = matches[0]
        line = lines[index]
        indent = line[:len(line) - len(line.lstrip())]
        if not indent or index not in statements:
            raise ValueError(f"{name}: anchor must be an indented single-line statement")
        if not line.endswith("\n"):
            lines[index] += "\n"
        (before if position == "before" else after)[index].append(
            f"{indent}_afxx_probe({name!r}, {tensor})\n"
        )
    return "".join(
        "".join(before[index]) + line + "".join(after[index])
        for index, line in enumerate(lines)
    )


def sample(torch, tensor, coords):
    if not coords:
        return []
    for coord in coords:
        if len(coord) != tensor.ndim or any(
            type(i) is not int or not 0 <= i < n for i, n in zip(coord, tensor.shape)
        ):
            raise ValueError(f"coordinate out of bounds for {tuple(tensor.shape)}: {coord}")
    if tensor.ndim:
        indices = torch.tensor(coords, device=tensor.device, dtype=torch.long).T
        samples = tensor[tuple(indices)].cpu().tolist()
    else:
        samples = [tensor.item()] * len(coords)

    stride = tensor.stride()
    offset = tensor.storage_offset()
    return [
        {"coord": coord, "value": json_value(value),
         "element_offset": offset + sum(i * s for i, s in zip(coord, stride))}
        for coord, value in zip(coords, samples)
    ]


def run(wrapper, source, setup, probes, atol, rtol, equal_nan=False, max_examples=32):
    import torch

    by_name = {probe["name"]: probe for probe in probes}
    captures = {}
    with torch.no_grad():
        args, baseline, references = runpy.run_path(str(setup))["prepare"]()
        if not baseline:
            raise ValueError("setup must provide original outputs for verification")

        def capture(name, value):
            if name in captures or not isinstance(value, torch.Tensor):
                raise ValueError(f"{name}: expected one tensor observation")
            tensor = value.detach()
            probe = by_name[name]
            record = {
                "location": {key: probe[key] for key in ("tensor", "anchor", "position")},
                "reference": probe.get("reference"),
                "shape": list(tensor.shape), "stride": list(tensor.stride()),
                "dtype": str(tensor.dtype), "device": str(tensor.device),
                "storage_offset": tensor.storage_offset(),
                "samples": sample(torch, tensor, probe["coords"]),
            }
            if "reference" in probe:
                record["comparison"] = compare(
                    torch, tensor, references[probe["reference"]], atol=atol, rtol=rtol, equal_nan=equal_nan,
                    max_examples=max_examples, error_pattern=probe.get("error_pattern"),
                    error_ratio=probe.get("error_ratio")
                )
            captures[name] = record

        namespace = {"__name__": "_afxx_probed_wrapper", "__file__": str(wrapper),
                     "_afxx_probe": capture}
        exec(source, namespace)
        outputs = namespace["call"](list(args))
        if isinstance(outputs, torch.Tensor):
            outputs = (outputs,)
        if len(outputs) != len(baseline):
            raise ValueError(f"wrapper returned {len(outputs)} outputs, expected {len(baseline)}")
        verification = [
            compare(torch, actual.detach(), expected, atol=0.0, rtol=0.0, equal_nan=True, max_examples=max_examples)
            for actual, expected in zip(outputs, baseline)
        ]

    missing = sorted(by_name.keys() - captures.keys())
    comparisons = [record["comparison"] for record in captures.values() if "comparison" in record]
    return {"observation_complete": not missing,
            "output_reproduction": {"matched": all(item["matched"] for item in verification),
                                    "comparisons": verification},
            "reference_comparisons": {"count": len(comparisons),
                                      "matched": all(item["matched"] for item in comparisons) if comparisons else None},
            "probes": captures, "missing_probes": missing}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wrapper", type=Path, required=True)
    parser.add_argument("--setup", type=Path, required=True, help="trusted Python with prepare()")
    parser.add_argument("--probes", type=Path, required=True, help="JSON array of probe locations")
    parser.add_argument("--atol", type=float, default=0.0)
    parser.add_argument("--rtol", type=float, default=0.0)
    parser.add_argument("--equal-nan", action="store_true", help="treat paired NaNs as equal in reference comparisons")
    parser.add_argument("--max-examples", type=int, choices=range(1, 1025), default=32, metavar="1..1024")
    args = parser.parse_args()
    if any(not math.isfinite(tol) or tol < 0 for tol in (args.atol, args.rtol)):
        parser.error("atol and rtol must be finite and nonnegative")
    probes = json.loads(args.probes.read_text())
    if not isinstance(probes, list) or not probes:
        parser.error("probes must be a nonempty JSON array")
    wrapper = args.wrapper.resolve()
    source = compile(instrument(wrapper.read_text(), probes), str(wrapper), "exec")
    with redirect_stdout(sys.stderr):
        report = run(wrapper, source, args.setup, probes, args.atol, args.rtol, args.equal_nan, args.max_examples)
    print(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False))
    return 0 if report["observation_complete"] and report["output_reproduction"]["matched"] else 1


if __name__ == "__main__":
    sys.exit(main())
