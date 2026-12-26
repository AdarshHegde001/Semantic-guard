"""Launch the private RAG API and the checkpointed lab gateway together."""
import argparse
import ipaddress
import logging.config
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


def configure_gateway_logging(state):
    logging.config.dictConfig({
        "version": 1, "disable_existing_loggers": False,
        "formatters": {"standard": {"format": "%(asctime)s %(levelname)s %(name)s %(message)s"}},
        "handlers": {
            "console": {"class": "logging.StreamHandler", "formatter": "standard"},
            "file": {"class": "logging.handlers.RotatingFileHandler", "formatter": "standard",
                     "filename": str(state / "gateway.log"), "maxBytes": 5_000_000,
                     "backupCount": 3, "encoding": "utf-8"}},
        "root": {"handlers": ["console", "file"], "level": "WARNING"},
        "loggers": {name: {"handlers": [], "level": "INFO", "propagate": True}
                    for name in ("uvicorn", "uvicorn.error", "uvicorn.access", "semantic_guard_lab")}
    })


def main():
    parser = argparse.ArgumentParser(description="Start the RAG service and attack lab gateway")
    binding = parser.add_mutually_exclusive_group()
    binding.add_argument("--host", help="Gateway bind address (default 127.0.0.1)")
    binding.add_argument("--lan", action="store_true", help="Expose gateway on private LAN interfaces")
    parser.add_argument("--allow-client", action="append", default=[],
                        help="Allowed LAN client IP or CIDR; repeat to add more")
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
    if args.allow_client and not args.lan:
        parser.error("--allow-client requires --lan")
    networks = None
    if args.lan:
        try:
            networks = ["127.0.0.0/8", *[str(ipaddress.ip_network(n, strict=False)) for n in args.allow_client]]
        except ValueError as exc:
            parser.error(str(exc))
        if not args.allow_client:
            networks.extend(["10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"])
        print("LAN HTTP enabled. Bearer tokens and queries are unencrypted. Use a trusted network.", flush=True)
    state = args.state.resolve()
    state.mkdir(parents=True, exist_ok=True)
    journal = state / "rag-journal.sqlite3"
    internal = secrets.token_hex(32)
    upstream = f"http://127.0.0.1:{args.rag_port}"
    with instance_lock(state / "server.lock"):
        configure_gateway_logging(state)
        # Refuse an occupied upstream port to avoid connecting to another service.
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", args.rag_port))
        command = [sys.executable, "-m", "semantic_guard_rag.api", "--host", "127.0.0.1",
                   "--port", str(args.rag_port), "--workers", str(args.rag_workers),
                   "--journal", str(journal)]
        if args.config:
            command.extend(["--config", str(args.config.resolve())])
        env = {**os.environ, "SEMANTIC_GUARD_API_TOKEN": internal, "PYTHONUNBUFFERED": "1"}
        rag_log = (state / "rag-server.log").open("ab", buffering=0)
        try:
            process = subprocess.Popen(command, env=env, stdout=rag_log, stderr=subprocess.STDOUT)
        except BaseException:
            rag_log.close()
            raise
        print(f"RAG log: {state / 'rag-server.log'}", flush=True)
        print(f"Gateway log: {state / 'gateway.log'}", flush=True)
        try:
            for _ in range(120):
                if process.poll() is not None:
                    raise RuntimeError(f"RAG API exited. Check {state / 'rag-server.log'} and the evaluation migration.")
                try:
                    if httpx.get(upstream + "/health", timeout=1, trust_env=False).status_code == 200:
                        break
                except httpx.HTTPError:
                    pass
                time.sleep(1)
            else:
                raise RuntimeError("RAG API did not become ready")
            from semantic_guard_rag.config import database_url, load_config
            dsn = database_url(load_config(args.config))
            app = create_app(Ledger(state / "lab.sqlite3"), upstream, internal, journal,
                             secret, args.concurrency, allowed_networks=networks, evaluation_dsn=dsn)
            uvicorn.run(app, host="0.0.0.0" if args.lan else (args.host or "127.0.0.1"),
                        port=args.port, proxy_headers=False, log_config=None)
        finally:
            process.terminate()
            try:
                process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
            rag_log.close()


if __name__ == "__main__":
    main()
