"""CLI: python -m invoice_extractor <files or folders> [--out results.json] [--csv items.csv]"""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import sys
from pathlib import Path

from .batch import FileOutcome, extract_many
from .cache import ResultStore
from .extractor import (
    AI_NOTICE,
    SUPPORTED_EXTENSIONS,
    ExtractionError,
    default_model,
    extracted_by,
    make_client,
)

DEFAULT_CACHE = Path(".cache") / "results.sqlite"


def collect(paths: list[str]) -> list[Path]:
    files: list[Path] = []
    for p in map(Path, paths):
        if p.is_dir():
            files += sorted(f for f in p.iterdir() if f.suffix.lower() in SUPPORTED_EXTENSIONS)
        else:
            files.append(p)
    return files


def report(o: FileOutcome) -> None:
    print(f"-> {o.path.name}", file=sys.stderr)
    if o.error:
        print(f"   ERROR: {o.error}", file=sys.stderr)
        return
    r = o.result
    for w in r.warnings:
        print(f"   WARNING: {w}", file=sys.stderr)
    if r.authenticity and r.authenticity.risk != "low":
        label = {"review": "NEEDS REVIEW", "high": "HIGH RISK"}[r.authenticity.risk]
        print(f"   AUTHENTICITY: {label}", file=sys.stderr)
        for sig in r.authenticity.signals:
            if sig.severity != "info":
                print(f"     - {sig.message}", file=sys.stderr)
    src = "cache" if r.cached else f"tokens {r.input_tokens}/{r.output_tokens}"
    print(
        f"   {r.invoice.invoice_number} | {r.invoice.vendor.name} | "
        f"{r.invoice.total} {r.invoice.currency or ''} | "
        f"{len(r.invoice.line_items)} items | {src}",
        file=sys.stderr,
    )


def safe_cell(v):
    """Spreadsheet apps run cells starting with = + - @ as formulas; neutralise them."""
    if isinstance(v, str) and v[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + v
    return v


def write_csv(path: str, outcomes: list[FileOutcome]) -> None:
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["file", "invoice_number", "vendor", "invoice_date", "currency",
                    "description", "quantity", "unit_price", "amount",
                    "authenticity_risk", "extracted_by"])
        for o in outcomes:
            if not o.result:
                continue
            inv = o.result.invoice
            for li in inv.line_items:
                w.writerow([safe_cell(v) for v in (
                    str(o.path), inv.invoice_number, inv.vendor.name, inv.invoice_date,
                    inv.currency, li.description, li.quantity, li.unit_price, li.amount,
                    o.result.authenticity.risk if o.result.authenticity else "",
                    "AI")])


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="invoice_extractor", description=__doc__)
    ap.add_argument("inputs", nargs="+", help="Invoice files (PDF/PNG/JPG/...) or folders")
    ap.add_argument("--out", help="Write all results to this JSON file")
    ap.add_argument("--csv", help="Write a flat line-item CSV to this file")
    ap.add_argument("--model", default=default_model(), help="Gemini model ID")
    ap.add_argument("--concurrency", type=int, default=4,
                    help="Invoices processed in parallel (lower it if you hit rate limits)")
    ap.add_argument("--no-cache", action="store_true",
                    help="Always call the model, even for files processed before")
    args = ap.parse_args(argv)

    files = collect(args.inputs)
    if not files:
        print("No supported files found.", file=sys.stderr)
        return 1

    try:
        client = make_client()
    except ExtractionError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1

    store = None if args.no_cache else ResultStore(DEFAULT_CACHE, ttl_seconds=30 * 24 * 3600)
    try:
        outcomes = asyncio.run(
            extract_many(files, client, model=args.model, concurrency=args.concurrency,
                         store=store, on_done=report, close_client=True)
        )
    finally:
        if store:
            store.close()

    results = [
        {"file": str(o.path), "error": o.error} if o.error else
        {"file": str(o.path), "invoice": o.result.invoice.model_dump(),
         "warnings": o.result.warnings,
         "authenticity": o.result.authenticity.to_dict() if o.result.authenticity else None,
         "extracted_by": extracted_by(o.result.model)}
        for o in outcomes
    ]
    payload = json.dumps({"notice": AI_NOTICE, "results": results}, indent=2, ensure_ascii=False)
    if args.out:
        Path(args.out).write_text(payload, encoding="utf-8")
        print(f"Wrote {args.out}", file=sys.stderr)
    else:
        print(payload)

    if args.csv:
        write_csv(args.csv, outcomes)
        print(f"Wrote {args.csv}", file=sys.stderr)

    failures = sum(1 for o in outcomes if o.error)
    print(f"Done: {len(outcomes) - failures} ok, {failures} failed", file=sys.stderr)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
