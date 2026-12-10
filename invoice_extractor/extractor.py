"""Extract structured data from invoice images / PDFs with Google Gemini (free tier)."""

from __future__ import annotations

import io
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional

from google import genai
from google.genai import types
from pydantic import ValidationError

from .schema import Invoice

# Free-tier model that reads images + PDFs and supports structured (JSON schema) output.
# Override with --model or the GEMINI_MODEL environment variable.
MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite")

IMAGE_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".heic": "image/heic",
    ".heif": "image/heif",
}
# Inline uploads must keep the whole request under ~20 MB; stay safely below it.
MAX_INLINE_BYTES = 15 * 1024 * 1024

SYSTEM_PROMPT = """You extract data from invoices into the given JSON schema.

- Copy values exactly as printed; do not invent anything. Use null for fields that are absent.
- Dates: convert to YYYY-MM-DD. If the day/month order is ambiguous, pick the most likely
  reading from context (currency, address country) and mention it in `notes`.
- Amounts: plain numbers without currency symbols or thousands separators.
- Currency: ISO 4217 code inferred from symbols or text.
- Include every line item, in order. Do not include subtotal/tax/total rows as line items.
- Put anything illegible, cut off or contradictory in `notes`."""

# Free tier has per-minute limits: retry 429s and transient server errors with backoff.
RETRY = types.HttpRetryOptions(
    attempts=5, initial_delay=2.0, max_delay=60.0, http_status_codes=[429, 500, 503]
)


class ExtractionError(RuntimeError):
    pass


def _inline_refs(schema: dict) -> dict:
    """Replace Pydantic's $ref/$defs with the definitions themselves (flat schema)."""
    defs = schema.get("$defs", {})

    def walk(node):
        if isinstance(node, dict):
            if "$ref" in node:
                return walk(defs[node["$ref"].split("/")[-1]])
            return {k: walk(v) for k, v in node.items() if k != "$defs"}
        if isinstance(node, list):
            return [walk(v) for v in node]
        return node

    return walk(schema)


INVOICE_SCHEMA = _inline_refs(Invoice.model_json_schema())


@dataclass
class ExtractionResult:
    invoice: Invoice
    warnings: List[str] = field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0


def load_dotenv(path: Path = Path(__file__).resolve().parent.parent / ".env") -> None:
    """Load KEY=value lines from the project's .env into os.environ (existing vars win)."""
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def make_client() -> genai.Client:
    """Client that reads GEMINI_API_KEY (or GOOGLE_API_KEY) from the environment or .env."""
    load_dotenv()
    if not (os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")):
        raise ExtractionError(
            "No API key found. Get a free key at https://aistudio.google.com/apikey and set "
            "GEMINI_API_KEY (see README)."
        )
    return genai.Client(http_options=types.HttpOptions(retry_options=RETRY))


def _shrink_image(data: bytes) -> tuple[bytes, str]:
    """Re-encode an oversized image as JPEG until it fits the inline size limit."""
    from PIL import Image

    img = Image.open(io.BytesIO(data)).convert("RGB")
    while True:
        for quality in (90, 80, 70):
            buf = io.BytesIO()
            img.save(buf, format="JPEG", quality=quality)
            if buf.tell() <= MAX_INLINE_BYTES:
                return buf.getvalue(), "image/jpeg"
        img = img.resize((img.width * 3 // 4, img.height * 3 // 4))


def build_part(path: Path) -> types.Part:
    """Turn a file on disk into an inline image or PDF part."""
    suffix = path.suffix.lower()
    data = path.read_bytes()

    if suffix == ".pdf":
        if len(data) > MAX_INLINE_BYTES:
            raise ExtractionError(f"{path.name} is over 15 MB; split or compress the PDF")
        return types.Part.from_bytes(data=data, mime_type="application/pdf")

    if suffix in IMAGE_TYPES:
        mime = IMAGE_TYPES[suffix]
        if len(data) > MAX_INLINE_BYTES:
            data, mime = _shrink_image(data)
        return types.Part.from_bytes(data=data, mime_type=mime)

    raise ExtractionError(f"Unsupported file type: {suffix} (use PDF, PNG, JPG, WEBP or HEIC)")


def validate(invoice: Invoice, tolerance: float = 0.02) -> List[str]:
    """Arithmetic sanity checks. Mismatches usually mean a misread digit."""
    warnings: List[str] = []

    for i, item in enumerate(invoice.line_items, 1):
        if None not in (item.quantity, item.unit_price, item.amount):
            expected = item.quantity * item.unit_price
            if abs(expected - item.amount) > max(tolerance, abs(expected) * 0.001):
                warnings.append(
                    f"Line {i} ({item.description!r}): {item.quantity} x {item.unit_price}"
                    f" = {expected:.2f}, but amount is {item.amount:.2f}"
                )

    amounts = [li.amount for li in invoice.line_items]
    if invoice.subtotal is not None and amounts and None not in amounts:
        s = sum(amounts)
        if abs(s - invoice.subtotal) > tolerance:
            warnings.append(f"Line items sum to {s:.2f}, but subtotal is {invoice.subtotal:.2f}")

    if invoice.total is not None and invoice.subtotal is not None:
        expected = (
            invoice.subtotal
            + (invoice.tax or 0)
            + (invoice.shipping or 0)
            - abs(invoice.discount or 0)
        )
        if abs(expected - invoice.total) > tolerance:
            warnings.append(
                f"subtotal + tax + shipping - discount = {expected:.2f}, "
                f"but total is {invoice.total:.2f}"
            )

    if not invoice.line_items:
        warnings.append("No line items found")
    if invoice.total is None:
        warnings.append("No total found")

    return warnings


def extract_invoice(
    path: str | Path,
    client: Optional[genai.Client] = None,
    model: str = MODEL,
) -> ExtractionResult:
    path = Path(path)
    client = client or make_client()

    response = client.models.generate_content(
        model=model,
        contents=[build_part(path), "Extract this invoice."],
        config=types.GenerateContentConfig(
            system_instruction=SYSTEM_PROMPT,
            temperature=0,
            response_mime_type="application/json",
            response_json_schema=INVOICE_SCHEMA,
        ),
    )

    feedback = getattr(response, "prompt_feedback", None)
    if feedback is not None and feedback.block_reason:
        raise ExtractionError(f"Gemini blocked {path.name}: {feedback.block_reason}")

    candidates = response.candidates or []
    reason = candidates[0].finish_reason if candidates else None
    if reason == types.FinishReason.MAX_TOKENS:
        raise ExtractionError("Output was cut off (max tokens); the invoice may be very long")
    if reason not in (None, types.FinishReason.STOP):
        raise ExtractionError(f"Gemini stopped early on {path.name}: {reason}")
    if not response.text:
        raise ExtractionError("Gemini returned no output")

    try:
        invoice = Invoice.model_validate_json(response.text)
    except ValidationError as e:
        raise ExtractionError(f"Output did not match the schema: {e}") from e

    usage = response.usage_metadata
    return ExtractionResult(
        invoice=invoice,
        warnings=validate(invoice),
        input_tokens=(usage.prompt_token_count or 0) if usage else 0,
        output_tokens=(usage.candidates_token_count or 0) if usage else 0,
    )
