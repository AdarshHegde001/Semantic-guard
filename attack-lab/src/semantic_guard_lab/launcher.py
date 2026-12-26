"""Launch the private RAG API and the checkpointed lab gateway together."""
import argparse
import os
import secrets
import socket
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

import httpx
import uvicorn

from .common import token
from .gateway import create_app
from .ledger import Ledger


@contextmanager
def instance_lock(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as stream:
        if os.name == "nt":
            import msvcrt
            stream.seek(0)
            if path.stat().st_size == 0:
                stream.write(b"0")
                stream.flush()
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            yield
        finally:
            if os.name == "nt":
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)


def main():
    parser = argparse.ArgumentParser(description="Start the RAG service and attack lab gateway")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--rag-port", type=int, default=18765)
    parser.add_argument("--state", type=Path, default=Path(".attack-lab"))
    parser.add_argument("--rag-workers", type=int, default=1)
    parser.add_argument("--concurrency", type=int, default=1)
    parser.add_argument("--config", type=Path)
    args = parser.parse_args()
    secret = token()
    if min(args.rag_workers, args.concurrency) < 1 or args.port == args.rag_port:
        parser.error("Use positive worker counts and distinct ports")
    state = args.state.resolve()
    state.mkdir(parents=True, exist_ok=True)
    journal = state / "rag-journal.sqlite3"
    internal = secrets.token_hex(32)
    upstream = f"http://127.0.0.1:{args.rag_port}"
    with instance_lock(state / "server.lock"):
        # Refuse an occupied upstream port to avoid connecting to another service.
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", args.rag_port))
        command = [sys.executable, "-m", "semantic_guard_rag.api", "--host", "127.0.0.1",
                   "--port", str(args.rag_port), "--workers", str(args.rag_workers),
                   "--journal", str(journal)]
        if args.config:
            command.extend(["--config", str(args.config.resolve())])
        env = {**os.environ, "SEMANTIC_GUARD_API_TOKEN": internal}
        process = subprocess.Popen(command, env=env)
        try:
            for _ in range(120):
                if process.poll() is not None:
                    raise RuntimeError("RAG API exited. Check configuration and run the evaluation migration.")
                try:
                    if httpx.get(upstream + "/health", timeout=1).status_code == 200:
                        break
                except httpx.HTTPError:
                    pass
                time.sleep(1)
            else:
                raise RuntimeError("RAG API did not become ready")
            app = create_app(Ledger(state / "lab.sqlite3"), upstream, internal, journal,
                             secret, args.concurrency)
            uvicorn.run(app, host=args.host, port=args.port)
        finally:
            process.terminate()
            try:
                process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


if __name__ == "__main__":
    main()
