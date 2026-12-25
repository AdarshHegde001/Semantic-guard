"""Shared paths for the local ingestion commands."""
import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
INGESTION = ROOT / "ingestion"


def environment_python(name: str) -> Path:
    directory = ROOT / name
    return directory / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def run_cli(environment: str, *arguments: str) -> None:
    python = environment_python(environment)
    if not python.is_file():
        raise SystemExit("Environment missing. Run ingestion/scripts/init_ingestion.py first.")
    subprocess.run([str(python), "-m", "semantic_guard_ingestion.cli", *arguments],
                   cwd=ROOT, check=True)
