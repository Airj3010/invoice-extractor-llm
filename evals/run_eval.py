"""Measure extraction accuracy against invoices and salary slips with known answers.

For every document in the folder (PDF/PNG/JPG/...), put the correct answers next
to it as `<same name>.expected.json`. Only the fields you list are scored, e.g.:

    {
      "invoice_number": "NPS-2026-0147",
      "invoice_date": "2026-11-18",
      "currency": "USD",
      "vendor": "Northwind Pixel Studio",
      "total": 5799.55,
      "line_items": [{"description": "Hosting setup", "quantity": 1, "amount": 150.0}]
    }

Usage:
    python -m evals.run_eval samples/            # scores every case in the folder
    python -m evals.run_eval my_cases/ --report eval_report.json
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, List, Tuple

from invoice_extractor.batch import extract_many
from invoice_extractor.cache import ResultStore
from invoice_extractor.extractor import (
    SUPPORTED_EXTENSIONS,
    ExtractionError,
    ExtractionResult,
    default_model,
    make_client,
)

MONEY_TOLERANCE = 0.011


def norm_text(v: Any) -> str:
    return re.sub(r"\s+", " ", str(v)).strip().casefold() if v is not None else ""


def same(expected: Any, actual: Any) -> bool:
    if isinstance(expected, (int, float)) and not isinstance(expected, bool):
        return isinstance(actual, (int, float)) and abs(expected - actual) <= MONEY_TOLERANCE
    if expected is None:
        return actual is None
    return norm_text(expected) == norm_text(actual)


PARTY_KEYS = ("vendor", "customer", "employer", "employee")
LIST_KEYS = ("line_items", "earnings", "deductions")


def score_case(expected: Dict[str, Any], result: ExtractionResult) -> List[Tuple[str, bool, Any, Any]]:
    """Returns (field, correct, expected, actual) for every field in `expected`.

    `document_type` is optional in the expected file and defaults to "invoice". Party
    fields (vendor, customer, employer, employee) may be given as a plain name string.
    """
    got = result.document.model_dump() if result.document else {}
    checks: List[Tuple[str, bool, Any, Any]] = []
    exp_type = expected.get("document_type", "invoice")
    checks.append(("document_type", exp_type == result.document_type, exp_type, result.document_type))

    for key, exp in expected.items():
        if key == "document_type":
            continue
        if key in PARTY_KEYS:
            exp_party = exp if isinstance(exp, dict) else {"name": exp}
            for sub, sub_exp in exp_party.items():
                act = (got.get(key) or {}).get(sub)
                checks.append((f"{key}.{sub}", same(sub_exp, act), sub_exp, act))
        elif key in LIST_KEYS:
            act_items = got.get(key) or []
            checks.append((f"{key}.count", len(exp) == len(act_items), len(exp), len(act_items)))
            for i, exp_item in enumerate(exp):
                act_item = act_items[i] if i < len(act_items) else {}
                for sub, sub_exp in exp_item.items():
                    act = act_item.get(sub)
                    checks.append((f"{key}.{sub}", same(sub_exp, act), sub_exp, act))
        else:
            act = got.get(key)
            checks.append((key, same(exp, act), exp, act))
    return checks


def find_cases(folder: Path) -> List[Tuple[Path, Path]]:
    cases = []
    for f in sorted(folder.iterdir()):
        if f.suffix.lower() in SUPPORTED_EXTENSIONS:
            exp = f.with_name(f.stem + ".expected.json")
            if exp.is_file():
                cases.append((f, exp))
    return cases


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("folder", type=Path)
    ap.add_argument("--model", default=default_model())
    ap.add_argument("--concurrency", type=int, default=2)
    ap.add_argument("--use-cache", action="store_true",
                    help="Reuse earlier results (fast, free) instead of calling the model again")
    ap.add_argument("--report", type=Path, help="Write per-field details to this JSON file")
    args = ap.parse_args(argv)

    cases = find_cases(args.folder)
    if not cases:
        print(f"No cases found in {args.folder} (need <file> + <file>.expected.json).", file=sys.stderr)
        return 1

    try:
        client = make_client()
    except ExtractionError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1

    store = ResultStore(Path(".cache") / "results.sqlite", ttl_seconds=30 * 24 * 3600) if args.use_cache else None
    outcomes = asyncio.run(extract_many([f for f, _ in cases], client, model=args.model,
                                        concurrency=args.concurrency, store=store,
                                        close_client=True))

    per_field = defaultdict(lambda: [0, 0])  # field -> [correct, total]
    report = []
    perfect = failed = 0
    print(f"Model: {args.model}\n")
    for (file, exp_path), outcome in zip(cases, outcomes):
        expected = json.loads(exp_path.read_text(encoding="utf-8"))
        if outcome.error:
            failed += 1
            print(f"FAIL   {file.name}: {outcome.error}")
            report.append({"file": file.name, "error": outcome.error})
            continue
        checks = score_case(expected, outcome.result)
        for name, ok, _, _ in checks:
            per_field[name][0] += ok
            per_field[name][1] += 1
        wrong = [(n, e, a) for n, ok, e, a in checks if not ok]
        perfect += not wrong
        status = "OK  " if not wrong else "MISS "
        print(f"{status}  {file.name}: {len(checks) - len(wrong)}/{len(checks)} fields correct")
        for n, e, a in wrong:
            print(f"         {n}: expected {e!r}, got {a!r}")
        report.append({"file": file.name, "checks": [
            {"field": n, "correct": ok, "expected": e, "actual": a} for n, ok, e, a in checks]})

    total_ok = sum(c for c, _ in per_field.values())
    total = sum(t for _, t in per_field.values())
    print("\nField accuracy")
    for name, (c, t) in sorted(per_field.items()):
        print(f"  {name:<24} {c:>4}/{t:<4} {c / t:6.1%}")
    print(f"\nDocuments fully correct: {perfect}/{len(cases)}"
          + (f"  (failed to process: {failed})" if failed else ""))
    if total:
        print(f"Overall field accuracy: {total_ok}/{total} = {total_ok / total:.1%}")

    if args.report:
        args.report.write_text(json.dumps({"model": args.model, "cases": report}, indent=2, default=str))
        print(f"Wrote {args.report}")
    if store:
        store.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
