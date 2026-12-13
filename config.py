"""Application configuration.  Secrets are read locally and never logged."""
from dataclasses import dataclass
from pathlib import Path
import os
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")

@dataclass(frozen=True)
class Settings:
    api_base: str = "https://api.clarivate.com/apis/wos-starter/v1"
    api_key: str = os.getenv("CLARIVATE_API_KEY", "").strip()
    database: str = os.getenv("WOS_DATABASE", "WOS").strip()
    organization_query: str = os.getenv("WOS_ORG_QUERY", '"Marathwada Mitra Mandals Coll Engn"').strip()
    request_interval_seconds: float = max(1.2, float(os.getenv("REQUEST_INTERVAL_SECONDS", "1.2")))
    # Hard ceiling for controlled validation; callers can lower it, never raise it.
    max_requests_per_run: int = min(50, max(1, int(os.getenv("MAX_REQUESTS_PER_RUN", "50"))))

settings = Settings()
