"""Process many invoices concurrently, with a cap on parallel model calls and caching."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, List, Optional

from google import genai
from google.genai import errors as genai_errors

from .cache import ResultStore, cache_key
from .extractor import (
    ExtractionError,
    ExtractionResult,
    default_model,
    extract_invoice_bytes_async,
)


@dataclass
class FileOutcome:
    path: Path
    result: Optional[ExtractionResult] = None
    error: Optional[str] = None


async def extract_many(
    paths: Iterable[Path],
    client: genai.Client,
    model: Optional[str] = None,
    concurrency: int = 4,
    store: Optional[ResultStore] = None,
    on_done: Optional[Callable[[FileOutcome], None]] = None,
    close_client: bool = False,
) -> List[FileOutcome]:
    """Extract every file, at most `concurrency` model calls at a time.

    Results come back in input order. Failures are captured per file instead of
    aborting the batch.
    """
    model = model or default_model()
    sem = asyncio.Semaphore(max(1, concurrency))

    async def one(path: Path) -> FileOutcome:
        outcome = FileOutcome(path=path)
        try:
            data = await asyncio.to_thread(path.read_bytes)
            key = cache_key(data, model)
            cached = store.get(key) if store else None
            if cached:
                outcome.result = cached
            else:
                async with sem:
                    outcome.result = await extract_invoice_bytes_async(
                        data, path.name, client, model
                    )
                if store:
                    store.put(key, outcome.result)
        except (ExtractionError, genai_errors.APIError, OSError) as e:
            outcome.error = str(e)
        if on_done:
            on_done(outcome)
        return outcome

    try:
        return list(await asyncio.gather(*(one(Path(p)) for p in paths)))
    finally:
        if close_client:
            # Close HTTP sessions while the event loop is still running
            # (avoids "Event loop is closed" errors at exit).
            await client.aio.aclose()
