# Invoice & salary slip extractor (Google Gemini vision)

Turns **invoices and salary slips** (images or PDFs) into validated, structured data using
Google Gemini's vision model (`gemini-3.5-flash-lite` by default). The document type is
detected automatically. Use it as a **website** (upload files, download CSV/JSON) or as a
**command-line tool** for whole folders.

```
upload / folder ──► file-type check ──► cache lookup ──► Gemini (vision + JSON schema)
                                              │                     │
                                              ▼                     ▼
                                       cached result        Invoice (Pydantic) ──► arithmetic checks ──► JSON / CSV
```

## Features

- **Two document types** – invoices (vendor, customer, line items, tax, total) and salary
  slips (employer, employee, pay period, earnings, deductions, gross and net pay). Anything
  else is rejected with a clear message. National ID and bank account numbers on payslips
  are deliberately never extracted, and the website never caches salary slip results.

- **Structured output** – Gemini must reply in the JSON schema from
  `invoice_extractor/schema.py`; replies are validated into a typed `Invoice`.
- **Arithmetic checks** – invoices: line items vs. subtotal, and subtotal + tax + shipping
  − discount vs. total. Salary slips: earnings vs. gross pay, deductions vs. total
  deductions, and gross − deductions vs. net pay.
- **Fake / AI-made invoice check** – every result gets a risk level (low / needs review /
  high) built from three independent signals: the file's metadata (IPTC "AI-generated"
  markers, C2PA Content Credentials, AI generator names in PDF/EXIF/PNG/XMP fields), facts
  that don't fit together (impossible dates, totals that don't add up), and the vision
  model's own review of the page. These are warning signs, not proof: no tool can reliably
  prove an image was made by AI. `samples/sample_invoice_ai_tagged.png` demonstrates a
  flagged file.
- **"Extracted by AI" label** – every result, JSON download and CSV row says it was
  extracted by AI (and which model), so nobody mistakes it for verified data.
- **Parallel processing** – several invoices at once, with a cap on concurrent model
  calls and automatic retry with backoff on rate limits.
- **Caching by file fingerprint** – the same file is never processed twice (SHA-256 of
  the content + model + schema version).
- **Web app safeguards** – per-visitor hourly limit, a global daily cap on model calls
  (protects your bill), upload size limits, file types checked by content not name,
  uploads never stored, strict security headers, CSV formula-injection protection.
- **Accuracy evaluation** – score the extractor field by field against invoices with
  known answers.

## Setup

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
```

Get a Gemini API key at <https://aistudio.google.com/apikey> and put it in a `.env`
file in this folder (git-ignored, loaded automatically):

```
GEMINI_API_KEY=your-key-here
```

> **Free tier:** Google may use what you send on the free tier to improve its
> products, and rate limits are low. Fine for testing with sample invoices; use a
> paid key for real documents or a public site (see `DEPLOY.md`).

## Run the website locally

```powershell
.venv\Scripts\python -m uvicorn web.app:app --reload
```

Open <http://127.0.0.1:8000>, drop in invoices, then download the results as CSV or
JSON. Settings (limits, cache, model) are environment variables, listed in `DEPLOY.md`.

## Command line

```powershell
.venv\Scripts\python make_sample.py                                 # creates samples/sample_invoice.png
.venv\Scripts\python -m invoice_extractor samples/sample_invoice.png
.venv\Scripts\python -m invoice_extractor "C:\path\to\invoices" --out results.json --csv line_items.csv
```

Options: `--concurrency N` (default 4; lower it if you hit rate limits), `--no-cache`,
`--model <id>`.

From Python:

```python
from invoice_extractor import extract_invoice

result = extract_invoice("invoice.pdf")
print(result.invoice.total, result.invoice.currency)
for w in result.warnings:
    print("check:", w)
```

## Measuring accuracy

Put invoices in a folder, each with a `<name>.expected.json` holding the correct
values for the fields you want scored (see `samples/` for an example), then:

```powershell
.venv\Scripts\python -m evals.run_eval samples/
```

It prints which fields were wrong per invoice and accuracy per field. A set of 20–50
real invoices gives a meaningful number.

## Deploying

See [DEPLOY.md](DEPLOY.md): Docker image, hosting on Render, required settings, and
what to do before opening the site to the public.

## Tests

```powershell
.venv\Scripts\python -m unittest -v
```

Offline: file handling, arithmetic checks, caching, rate limiting, the web API (with a
stubbed model), and request shape. Real model accuracy is measured by `evals/`.

## Project layout

```
invoice_extractor/   core library + CLI (schema, extractor, cache, batch)
web/                 FastAPI app and static front end
evals/               accuracy evaluation
samples/             a generated test invoice with its correct answers
Dockerfile, DEPLOY.md
```
