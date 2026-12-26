"""Mac-friendly synchronous client for sequential and batched RAG evaluation."""
import argparse
import json
import os
import sys
import time
import uuid
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx


class RagClient:
    def __init__(self, url: str, token: str, session_id: str, attack_type: str,
                 run_id: str | None = None, timeout: float | None = 3600):
        self.context = {"session_id": session_id, "attack_type": attack_type, "run_id": run_id}
        self.http = httpx.Client(base_url=url.rstrip("/"), timeout=timeout,
                                 headers={"Authorization": f"Bearer {token}"})

    def close(self):
        self.http.close()

    def _post(self, path, payload):
        # A 429 means the server admitted no work. Network failures are not retried.
        for attempt in range(6):
            response = self.http.post(path, json=payload)
            if response.status_code != 429 or attempt == 5:
                response.raise_for_status()
                return response.json()
            try:
                delay = min(30, max(1, float(response.headers.get("Retry-After", "2"))))
            except ValueError:
                delay = 2
            time.sleep(delay)

    def query(self, question: str, **options):
        return self._post("/v1/query", {**options, "question": question, "context": self.context})

    def batch(self, queries: list[dict | str]):
        if not 1 <= len(queries) <= 100:
            raise ValueError("A batch must contain 1 to 100 queries")
        normalized = [{"question": q} if isinstance(q, str) else q for q in queries]
        return self._post("/v1/batch", {"context": self.context, "queries": normalized})["results"]


def main():
    parser = argparse.ArgumentParser(description="Send RAG queries to the evaluation API")
    parser.add_argument("--url", default=os.environ.get("SEMANTIC_GUARD_API_URL", "http://127.0.0.1:8000"))
    parser.add_argument("--session", default=None)
    parser.add_argument("--attack", required=True, help="Label for the evaluation technique")
    parser.add_argument("--run", default=None)
    parser.add_argument("--output", type=Path, help="Append results as JSONL")
    parser.add_argument("--timeout", type=float, default=3600, help="HTTP timeout in seconds")
    commands = parser.add_subparsers(dest="command", required=True)
    single = commands.add_parser("query")
    single.add_argument("question")
    single.add_argument("--search-only", action="store_true")
    single.add_argument("--limit", type=int)
    bulk = commands.add_parser("batch")
    bulk.add_argument("file", help="JSON array file, or - for stdin")
    bulk.add_argument("--batch-size", type=int, default=25, choices=range(1, 101), metavar="1-100")
    bulk.add_argument("--parallel", type=int, default=1, choices=range(1, 17), metavar="1-16")
    args = parser.parse_args()
    token = os.environ.get("SEMANTIC_GUARD_API_TOKEN")
    if not token:
        parser.error("Set SEMANTIC_GUARD_API_TOKEN")
    context = {"session_id": args.session or str(uuid.uuid4()), "attack_type": args.attack, "run_id": args.run}
    client = RagClient(args.url, token, **context, timeout=args.timeout)
    output = None
    try:
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            output = args.output.open("a", encoding="utf-8")

        def emit(result):
            line = json.dumps({"context": context, "response": result}, ensure_ascii=False)
            print(line, file=output or sys.stdout, flush=True)

        if args.command == "query":
            emit(client.query(args.question, limit=args.limit, generate=not args.search_only))
        else:
            if args.file == "-":
                queries = json.load(sys.stdin)
            else:
                with open(args.file, encoding="utf-8") as stream:
                    queries = json.load(stream)
            if isinstance(queries, dict):
                queries = queries["queries"]
            if not isinstance(queries, list) or any(not isinstance(q, (str, dict)) for q in queries):
                raise ValueError("Input must be a JSON array of strings or query objects")
            queries = [
                {"question": q, "client_query_id": str(i)} if isinstance(q, str)
                else {"client_query_id": str(i), **q}
                for i, q in enumerate(queries)
            ]
            chunks = (queries[i:i + args.batch_size] for i in range(0, len(queries), args.batch_size))
            with ThreadPoolExecutor(max_workers=args.parallel) as pool:
                pending = deque()
                for chunk in chunks:
                    pending.append(pool.submit(client.batch, chunk))
                    if len(pending) >= args.parallel:
                        for result in pending.popleft().result():
                            emit(result)
                while pending:
                    for result in pending.popleft().result():
                        emit(result)
    except (httpx.HTTPError, ValueError, KeyError, OSError) as exc:
        print(f"Client failed: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        client.close()
        if output:
            output.close()


if __name__ == "__main__":
    main()
