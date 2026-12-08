"""Central settings. Everything comes from .env (never hard-code secrets)."""
import os
import re
from datetime import date
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")


def _path(name: str, default: str) -> Path:
    v = os.getenv(name, default).strip().strip('"').strip("'")
    v = re.sub(r"^\.+(?=[A-Za-z]:[\\/])", "", v)      # '.C:\...' typo -> 'C:\...'
    p = Path(v).expanduser()
    return p if p.is_absolute() else (ROOT / p).resolve()


EXPORTS_DIR = _path("EXPORTS_DIR", "../freight-forwarder/exports")
COMPANY_DIR = _path("COMPANY_DIR", "../freight-forwarder/company_files")
DATA_DIR = _path("DATA_DIR", "data")          # local only, gitignored (raw + masked DBs, OCR cache)
VAULT_DIR = _path("VAULT_DIR", "vault")       # token vault + key, gitignored

RAW_DB = DATA_DIR / "raw.db"        # original text: staff-only, never read by the AI pipeline
MASKED_DB = DATA_DIR / "masked.db"  # what the AI pipeline is allowed to use
VAULT_DB = VAULT_DIR / "vault.db"
VAULT_KEY_FILE = VAULT_DIR / "vault.key"

TESSERACT_CMD = os.getenv("TESSERACT_CMD", "")  # e.g. C:\Program Files\Tesseract-OCR\tesseract.exe
OCR_LANG = os.getenv("OCR_LANG", "eng")
OCR_DPI = int(os.getenv("OCR_DPI", "300"))

# Scenario "today" (README: 20 November 2026)
TODAY = date.fromisoformat(os.getenv("SCENARIO_TODAY", "2026-11-20"))
DEFAULT_YEAR = TODAY.year

INTERNAL_DOMAIN = os.getenv("INTERNAL_DOMAIN", "selatbestari.example")

for d in (DATA_DIR, VAULT_DIR):
    d.mkdir(parents=True, exist_ok=True)
