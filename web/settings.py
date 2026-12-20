"""Web app settings, read from environment variables (or .env)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field

from invoice_extractor.extractor import default_model, load_dotenv


def _int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    return int(raw) if raw not in (None, "") else default


@dataclass(frozen=True)
class Settings:
    # Largest upload accepted, in MB.
    max_file_mb: int = 10
    # Gemini calls running at once across all visitors (keeps under API rate limits).
    max_concurrent: int = 4
    # Uploads one visitor (IP address) may make per hour. 0 = unlimited.
    per_ip_per_hour: int = 20
    # Gemini calls per day across the whole site; protects your bill. 0 = unlimited.
    daily_cap: int = 300
    # Hours extracted results are kept for repeat uploads of the same file. 0 = off.
    cache_ttl_hours: int = 24
    # How many proxies sit in front of the app (to find the visitor's real IP).
    trusted_proxy_hops: int = 0
    # Seconds to wait for one extraction before giving up.
    timeout_seconds: int = 120
    # Where the SQLite cache / usage counter lives.
    data_dir: str = ".data"
    model: str = field(default_factory=default_model)

    @property
    def max_file_bytes(self) -> int:
        return self.max_file_mb * 1024 * 1024

    @classmethod
    def from_env(cls) -> "Settings":
        load_dotenv()
        return cls(
            max_file_mb=_int("MAX_FILE_MB", cls.max_file_mb),
            max_concurrent=_int("MAX_CONCURRENT", cls.max_concurrent),
            per_ip_per_hour=_int("RATE_LIMIT_PER_HOUR", cls.per_ip_per_hour),
            daily_cap=_int("DAILY_CALL_CAP", cls.daily_cap),
            cache_ttl_hours=_int("CACHE_TTL_HOURS", cls.cache_ttl_hours),
            trusted_proxy_hops=_int("TRUSTED_PROXY_HOPS", cls.trusted_proxy_hops),
            timeout_seconds=_int("EXTRACT_TIMEOUT_SECONDS", cls.timeout_seconds),
            data_dir=os.environ.get("DATA_DIR", cls.data_dir),
            model=default_model(),
        )
