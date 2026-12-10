# Invoice extractor (free, Google Gemini)

Turns invoice images and PDFs into validated, structured JSON using Google Gemini's
vision model on the **free tier** (`gemini-3.5-flash-lite` by default).

```
invoice.png / invoice.pdf ──► Gemini (vision + JSON schema) ──► Invoice (Pydantic) ──► arithmetic checks ──► JSON / CSV
```

> **Privacy note:** on the free tier, Google may use what you send to improve its
> products. Use sample or non-sensitive invoices, or switch to a paid key for real
> business documents.

## How it works

1. **Input** – PDFs and images (PNG, JPG, WEBP, HEIC) are sent inline. Images over 15 MB
   are re-encoded with Pillow to fit the request limit.
2. **Extraction** – the request sets `response_json_schema` from the schema in
   `invoice_extractor/schema.py`, so Gemini replies with JSON in exactly that shape; it
   is then validated into a typed `Invoice` object.
3. **Validation** – `validate()` checks `qty × unit_price = amount`, line items sum to
   the subtotal, and `subtotal + tax + shipping − discount = total`. A mismatch usually
   means a misread digit, so it's reported as a warning for human review.
4. **Rate limits** – the free tier allows a limited number of requests per minute and
   per day; 429 and 5xx errors are retried automatically with backoff.

## Setup

1. Get a free API key at <https://aistudio.google.com/apikey> (sign in with a Google
   account → **Create API key**). No credit card needed.
2. Install:

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
```

3. Put the key in a `.env` file in this folder (it's loaded automatically and is
   git-ignored):

```
GEMINI_API_KEY=your-key-here
```

Or set it in the terminal instead (current terminal only):

```powershell
$env:GEMINI_API_KEY = "your-key-here"
```

Or permanently (then open a new terminal):

```powershell
setx GEMINI_API_KEY "your-key-here"
```

## Usage

```powershell
.venv\Scripts\python make_sample.py                                 # creates samples/sample_invoice.png
.venv\Scripts\python -m invoice_extractor samples/sample_invoice.png
.venv\Scripts\python -m invoice_extractor samples/ --out results.json --csv line_items.csv
```

Compare the output for the sample to `samples/sample_invoice.expected.json`.

From Python:

```python
from invoice_extractor import extract_invoice

result = extract_invoice("invoice.pdf")
print(result.invoice.total, result.invoice.currency)
for w in result.warnings:
    print("check:", w)
```

## Choosing a model

`--model <id>` (or the `GEMINI_MODEL` environment variable) picks a different Gemini
model. Free-tier models change over time; check the list at
<https://aistudio.google.com/docs/pricing>. If you get a "model not found" error, the
default has probably been retired; pick a current free model that accepts images
and PDFs.

## Tests

```powershell
.venv\Scripts\python -m unittest -v
```

The tests run offline: they cover file handling, the arithmetic checks, and the request
shape (with a stubbed client), but not real model accuracy.
