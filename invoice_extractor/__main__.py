"""CLI: python -m invoice_extractor <files or folders> [--out results.json] [--csv items.csv]"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path

from google.genai import errors as genai_errors

from .extractor import IMAGE_TYPES, MODEL, ExtractionError, extract_invoice, make_client

SUPPORTED = set(IMAGE_TYPES) | {".pdf"}


def collect(paths: list[str]) -> list[Path]:
    files: list[Path] = []
    for p in map(Path, paths):
        if p.is_dir():
            files += sorted(f for f in p.iterdir() if f.suffix.lower() in SUPPORTED)
        else:
            files.append(p)
    return files


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="invoice_extractor", description=__doc__)
    ap.add_argument("inputs", nargs="+", help="Invoice files (PDF/PNG/JPG/...) or folders")
    ap.add_argument("--out", help="Write all results to this JSON file")
    ap.add_argument("--csv", help="Write a flat line-item CSV to this file")
    ap.add_argument("--model", default=MODEL, help=f"Gemini model ID (default: {MODEL})")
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
    results, failures = [], 0

    for f in files:
        print(f"-> {f.name}", file=sys.stderr)
        try:
            r = extract_invoice(f, client=client, model=args.model)
        except (ExtractionError, genai_errors.APIError, OSError) as e:
            failures += 1
            print(f"   ERROR: {e}", file=sys.stderr)
            results.append({"file": str(f), "error": str(e)})
            continue

        for w in r.warnings:
            print(f"   WARNING: {w}", file=sys.stderr)
        print(
            f"   {r.invoice.invoice_number} | {r.invoice.vendor.name} | "
            f"{r.invoice.total} {r.invoice.currency or ''} | "
            f"{len(r.invoice.line_items)} items | tokens {r.input_tokens}/{r.output_tokens}",
            file=sys.stderr,
        )
        results.append(
            {"file": str(f), "invoice": r.invoice.model_dump(), "warnings": r.warnings}
        )

    payload = json.dumps(results, indent=2, ensure_ascii=False)
    if args.out:
        Path(args.out).write_text(payload, encoding="utf-8")
        print(f"Wrote {args.out}", file=sys.stderr)
    else:
        print(payload)

    if args.csv:
        with open(args.csv, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["file", "invoice_number", "vendor", "invoice_date", "currency",
                        "description", "quantity", "unit_price", "amount"])
            for r in results:
                inv = r.get("invoice")
                if not inv:
                    continue
                for li in inv["line_items"]:
                    w.writerow([r["file"], inv["invoice_number"], inv["vendor"]["name"],
                                inv["invoice_date"], inv["currency"], li["description"],
                                li["quantity"], li["unit_price"], li["amount"]])
        print(f"Wrote {args.csv}", file=sys.stderr)

    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
