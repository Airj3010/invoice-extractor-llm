"""Risk signals that an invoice or salary slip may be AI-generated, edited or fabricated.

There is no reliable way to prove a document is AI-made, so this module never gives a
yes/no verdict. It collects signals from three independent sources and turns them into
a risk level that says how much a human should look:

- metadata:    what the file itself says about how it was made (IPTC "digital source
               type", C2PA Content Credentials, generator names in PDF/EXIF/PNG/XMP fields)
- consistency: facts in the extracted data that don't fit together (dates, totals, contact)
- visual:      the vision model's own review of the page (garbled text, warped logos...)
"""

from __future__ import annotations

import datetime as dt
import io
import re
from dataclasses import asdict, dataclass, field
from typing import Iterable, List, Optional, Union

from .schema import DocumentReview, Invoice, SalarySlip

NOTE = (
    "These are risk signals, not proof. Real documents can trigger them and AI-made ones "
    "can pass. Verify suspicious documents with whoever issued them through a contact you already trust."
)

# Names of image/document generators that write themselves into file metadata.
AI_GENERATOR_NAMES = (
    "chatgpt", "openai", "dall-e", "dall·e", "dalle", "midjourney", "stable diffusion",
    "stablediffusion", "sdxl", "comfyui", "automatic1111", "invokeai", "novelai",
    "adobe firefly", "firefly", "imagen", "gemini", "ideogram", "leonardo.ai", "flux.1",
    "black forest labs", "recraft", "grok",
)
# PNG text chunks that Stable Diffusion front ends use to store prompts.
AI_PNG_KEYS = ("parameters", "prompt", "workflow", "negative_prompt", "sd-metadata")

SEVERITY_POINTS = {"high": 3, "medium": 1, "info": 0}


@dataclass
class Signal:
    source: str     # "metadata" | "consistency" | "visual"
    severity: str   # "high" | "medium" | "info"
    message: str


@dataclass
class Authenticity:
    risk: str                       # "low" | "review" | "high"
    signals: List[Signal] = field(default_factory=list)
    note: str = NOTE

    def to_dict(self) -> dict:
        return {"risk": self.risk, "signals": [asdict(s) for s in self.signals], "note": self.note}

    @classmethod
    def from_dict(cls, d: dict) -> "Authenticity":
        return cls(risk=d["risk"], signals=[Signal(**s) for s in d.get("signals", [])],
                   note=d.get("note", NOTE))


# --------------------------------------------------------------------------- metadata


def _pdf_metadata_strings(data: bytes) -> List[str]:
    out: List[str] = []
    for m in re.finditer(rb"/(?:Producer|Creator)\s*\(((?:\\.|[^\\)]){0,300})\)", data):
        out.append(m.group(1).decode("latin-1", "replace"))
    for m in re.finditer(rb"/(?:Producer|Creator)\s*<([0-9A-Fa-f\s]{2,600})>", data):
        raw = bytes.fromhex(re.sub(rb"\s", b"", m.group(1)).decode())
        out.append(raw[2:].decode("utf-16-be", "replace") if raw[:2] == b"\xfe\xff"
                   else raw.decode("latin-1", "replace"))
    out += _xmp_tool_strings(data)
    return out


def _xmp_tool_strings(data: bytes) -> List[str]:
    out = []
    for m in re.finditer(
        rb"<(?:xmp:CreatorTool|pdf:Producer|photoshop:Credit|dc:creator)[^>]*>(.{0,300}?)</", data, re.S
    ):
        out.append(re.sub(r"<[^>]+>", " ", m.group(1).decode("utf-8", "replace")).strip())
    for m in re.finditer(rb'(?:xmp:CreatorTool|pdf:Producer)="([^"]{0,300})"', data):
        out.append(m.group(1).decode("utf-8", "replace"))
    return out


def _image_metadata(data: bytes) -> tuple[List[str], List[str]]:
    """(tool strings, PNG text keys) from EXIF, PNG text chunks and XMP."""
    tools: List[str] = []
    keys: List[str] = []
    try:
        from PIL import Image

        img = Image.open(io.BytesIO(data))
        for k, v in img.info.items():
            if isinstance(v, str):
                keys.append(k.lower())
                if k.lower() in ("software", "creator", "author", "source", "comment", "description"):
                    tools.append(v)
            elif k == "xmp" and isinstance(v, (bytes, bytearray)):
                tools += _xmp_tool_strings(bytes(v))
        exif = img.getexif()
        for tag in (0x0131, 0x013B, 0x010E, 0x8298):  # Software, Artist, ImageDescription, Copyright
            v = exif.get(tag)
            if isinstance(v, str) and v.strip():
                tools.append(v)
    except Exception:  # unreadable/unsupported image metadata is simply "no signal"
        pass
    tools += _xmp_tool_strings(data)
    return tools, keys


def metadata_signals(data: bytes) -> List[Signal]:
    signals: List[Signal] = []
    lower = data.lower()

    # IPTC "digital source type" - the standard field AI tools use to label their output.
    if b"compositewithtrainedalgorithmicmedia" in lower:
        signals.append(Signal("metadata", "high",
                              "File metadata says it was edited with generative AI (IPTC digital source type)."))
    elif b"trainedalgorithmicmedia" in lower:
        signals.append(Signal("metadata", "high",
                              "File metadata says it was created by generative AI (IPTC digital source type)."))

    # C2PA Content Credentials: a provenance record, present on AI output from many tools.
    if any(tag in lower for tag in (b"c2pa.claim", b"c2pa.signature", b"c2pa.actions")):
        signals.append(Signal("metadata", "info",
                              "File carries Content Credentials (C2PA). Inspect its history at "
                              "contentcredentials.org/verify."))

    if data.startswith(b"%PDF-"):
        tools, keys = _pdf_metadata_strings(data), []
    else:
        tools, keys = _image_metadata(data)

    ai_keys = sorted(set(keys) & set(AI_PNG_KEYS))
    if ai_keys:
        signals.append(Signal("metadata", "high",
                              f"Image contains AI image-generator settings ({', '.join(ai_keys)} field)."))

    tools = [t.strip() for t in tools if t and t.strip()]
    hits = sorted({name for t in tools for name in AI_GENERATOR_NAMES if name in t.lower()})
    if hits:
        signals.append(Signal("metadata", "high",
                              f"File metadata names an AI generator: {', '.join(hits)}."))
    elif tools:
        shown = "; ".join(dict.fromkeys(t[:60] for t in tools))  # dedupe, keep order
        signals.append(Signal("metadata", "info", f"File was produced with: {shown[:160]}."))
    return signals


# --------------------------------------------------------------------------- consistency


def _date(s: Optional[str]) -> Optional[dt.date]:
    if not s:
        return None
    try:
        return dt.date.fromisoformat(s)
    except ValueError:
        return None


def _invoice_consistency(invoice: Invoice, today: dt.date) -> List[Signal]:
    signals: List[Signal] = []
    issued, due = _date(invoice.invoice_date), _date(invoice.due_date)
    if issued and issued > today + dt.timedelta(days=1):
        signals.append(Signal("consistency", "medium", f"Invoice is dated in the future ({issued})."))
    if issued and due and due < issued:
        signals.append(Signal("consistency", "medium",
                              f"Due date ({due}) is before the invoice date ({issued})."))
    v = invoice.vendor
    if not any((v.address, v.tax_id, v.email, v.phone)):
        signals.append(Signal("consistency", "info",
                              "Vendor has no address, tax ID, email or phone on the invoice."))
    if not invoice.invoice_number:
        signals.append(Signal("consistency", "info", "No invoice number."))
    return signals


def _salary_consistency(slip: SalarySlip, today: dt.date) -> List[Signal]:
    signals: List[Signal] = []
    start, end, paid = _date(slip.pay_period_start), _date(slip.pay_period_end), _date(slip.pay_date)
    if start and end and end < start:
        signals.append(Signal("consistency", "medium",
                              f"Pay period ends ({end}) before it starts ({start})."))
    if paid and paid > today + dt.timedelta(days=1):
        signals.append(Signal("consistency", "medium", f"Pay date is in the future ({paid})."))
    if paid and start and paid < start - dt.timedelta(days=31):
        signals.append(Signal("consistency", "medium",
                              f"Pay date ({paid}) is more than a month before the pay period starts."))
    if slip.net_pay is not None and slip.gross_pay is not None and slip.net_pay > slip.gross_pay + 0.01:
        signals.append(Signal("consistency", "medium", "Net pay is higher than gross pay."))
    if not (slip.employer.name and (slip.employer.address or slip.employer.registration_id)):
        signals.append(Signal("consistency", "info",
                              "Employer name, address or registration number is missing."))
    if not slip.employee.name:
        signals.append(Signal("consistency", "info", "No employee name."))
    return signals


def consistency_signals(
    document: Union[Invoice, SalarySlip],
    arithmetic_warnings: Iterable[str],
    today: Optional[dt.date] = None,
) -> List[Signal]:
    today = today or dt.date.today()
    if isinstance(document, SalarySlip):
        signals = _salary_consistency(document, today)
    else:
        signals = _invoice_consistency(document, today)
    if list(arithmetic_warnings):
        signals.insert(0, Signal("consistency", "medium",
                                 "Amounts don't add up (see the arithmetic warnings)."))
    return signals


# --------------------------------------------------------------------------- visual


def visual_signals(review: Optional[DocumentReview]) -> List[Signal]:
    if review is None:
        return []
    signals: List[Signal] = []
    if review.verdict == "likely_fabricated":
        signals.append(Signal("visual", "medium",
                              "The AI model thinks this document looks fabricated."))
    for c in review.concerns[:6]:
        signals.append(Signal("visual", "medium" if review.verdict != "no_concerns" else "info", c))
    return signals


# --------------------------------------------------------------------------- combine


def assess(
    data: bytes,
    document: Union[Invoice, SalarySlip],
    review: Optional[DocumentReview],
    arithmetic_warnings: Iterable[str],
    today: Optional[dt.date] = None,
) -> Authenticity:
    by_source = {
        "metadata": metadata_signals(data),
        "visual": visual_signals(review),
        "consistency": consistency_signals(document, arithmetic_warnings, today),
    }
    # An explicit AI marker in the file's metadata is high risk on its own. The model's
    # visual opinion and the consistency checks are weaker evidence, so each is capped:
    # one of them alone can ask for a review, but it takes both to reach "high".
    caps = {"metadata": 99, "visual": 2, "consistency": 2}
    points = sum(
        min(caps[src], sum(SEVERITY_POINTS[s.severity] for s in sigs))
        for src, sigs in by_source.items()
    )
    risk = "high" if points >= 3 else "review" if points >= 1 else "low"
    signals = [s for sigs in by_source.values() for s in sigs]
    order = {"high": 0, "medium": 1, "info": 2}
    signals.sort(key=lambda s: order[s.severity])
    return Authenticity(risk=risk, signals=signals)
