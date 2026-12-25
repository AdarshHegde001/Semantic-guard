"""Prepare local environments, configuration, database schema and model cache."""
import argparse
import getpass
import os
import subprocess
import sys
import venv
from urllib.parse import quote

from workflow import INGESTION, ROOT, environment_python, run_cli


def configure_env() -> None:
    target = INGESTION / ".env"
    if not target.exists():
        template = (INGESTION / ".env.example").read_text(encoding="utf-8")
        with target.open("x", encoding="utf-8") as stream:
            stream.write(template)
        if os.name != "nt":
            target.chmod(0o600)
        print("Created ingestion/.env")
    content = target.read_text(encoding="utf-8")
    if os.environ.get("DATABASE_URL"):
        print("Using DATABASE_URL from the environment")
    elif "CHANGE_ME" in content:
        if not sys.stdin.isatty():
            raise SystemExit("Edit ingestion/.env with your database URL and rerun setup.")
        password = getpass.getpass("PostgreSQL password for semantic_guard_app: ")
        if not password:
            raise SystemExit("Password cannot be empty. Edit ingestion/.env if using another login.")
        target.write_text(content.replace("CHANGE_ME", quote(password, safe="")), encoding="utf-8")
    print("Database configuration ready")


def ensure_environment(name: str, extra: str = "") -> None:
    python = environment_python(name)
    if not python.is_file():
        print(f"Creating {name}", flush=True)
        venv.EnvBuilder(with_pip=True).create(ROOT / name)
    package = str(INGESTION) + (f"[{extra}]" if extra else "")
    print(f"Installing dependencies in {name}", flush=True)
    subprocess.run([str(python), "-m", "pip", "install", "-e", package],
                   cwd=ROOT, check=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--skip-model-download", action="store_true",
                        help="Download the model on the first embedding run instead")
    args = parser.parse_args()
    if sys.version_info < (3, 11):
        raise SystemExit("Use Python 3.11 or newer. Python 3.11 or 3.12 is recommended.")
    configure_env()
    ensure_environment(".venv")
    ensure_environment(".venv-rag", "embeddings")
    print("Applying database migrations", flush=True)
    run_cli(".venv", "migrate")
    if not args.skip_model_download:
        print("Preparing the embedding model cache", flush=True)
        run_cli(".venv-rag", "prepare-model")
    print("Setup complete. Import raw data, then run embed_phase.py.")


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as exc:
        raise SystemExit(f"Setup stopped because a command failed (exit {exc.returncode}). Fix the error and rerun.") from exc
