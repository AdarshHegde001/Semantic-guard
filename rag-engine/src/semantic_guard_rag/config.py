import os
import tomllib
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG = ROOT / "configs" / "rag.toml"


def load_config(path: Path | None = None) -> dict:
    load_dotenv(ROOT / ".env")
    load_dotenv(ROOT.parent / "ingestion" / ".env")
    with (path or DEFAULT_CONFIG).open("rb") as stream:
        return tomllib.load(stream)


def database_url(config: dict) -> str:
    value = os.environ.get(config["database"]["url_env"])
    if not value:
        raise RuntimeError("Set DATABASE_URL in rag-engine/.env or ingestion/.env.")
    return value
