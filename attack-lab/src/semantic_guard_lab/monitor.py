"""Read-only, server-local view of attack jobs and RAG evaluation records."""
import argparse
import json
import sqlite3
import sys
import time
from collections import Counter
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

import httpx


def read_db(path):
    db = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=3)
    db.row_factory = sqlite3.Row
    return db


def age_seconds(value, now=None):
    if not value:
        return None
    try:
        stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        return max(0, int(((now or datetime.now(timezone.utc)) - stamp).total_seconds()))
    except (ValueError, TypeError):
        return None


def read_ledger(path, run_id=None, prefix=None):
    with closing(read_db(path)) as db:
        sql, params = "SELECT run_id, manifest, created_at FROM runs", []
        if run_id:
            sql += " WHERE run_id=?"
            params = [run_id]
        elif prefix:
            sql += " WHERE substr(run_id,1,?)=?"
            params = [len(prefix), prefix]
        runs = []
        for row in db.execute(sql + " ORDER BY created_at DESC", params):
            manifest = json.loads(row["manifest"])
            jobs = [dict(j) for j in db.execute("""SELECT job_id, session_id, ordinal, status,
                detail, created_at, updated_at FROM jobs WHERE run_id=? ORDER BY ordinal,session_id""",
                (row["run_id"],))]
            runs.append({"run_id": row["run_id"], "attack": manifest.get("attack"),
                         "topic": (manifest.get("settings", {}).get("catalogue_anchor") or {}).get("topic"),
                         "sessions": manifest.get("sessions", 1),
                         "per_session": manifest.get("queries_per_session", 15), "jobs": jobs})
        return runs


def journal_status(path, job_ids):
    if not job_ids:
        return {}
    result = {}
    with closing(read_db(path)) as db:
        for start in range(0, len(job_ids), 500):
            chunk = job_ids[start:start + 500]
            marks = ",".join("?" for _ in chunk)
            for row in db.execute(f"""SELECT request_id,client_query_id,status,submitted_at,finished_at
                FROM requests WHERE client_query_id IN ({marks})""", chunk):
                result.setdefault(row["client_query_id"], []).append(dict(row))
    return result


def database_status(run_ids, config=None, limit=30, env_file=None):
    if env_file:
        from dotenv import load_dotenv
        load_dotenv(env_file)
    from semantic_guard_rag.config import database_url, load_config
    import psycopg
    from psycopg.rows import dict_row

    dsn = database_url(load_config(config))
    with psycopg.connect(dsn, connect_timeout=4, row_factory=dict_row) as conn:
        conn.execute("SET TRANSACTION READ ONLY")
        conn.execute("SET LOCAL statement_timeout = '5s'")
        rows = conn.execute("""SELECT s.run_id, q.session_id, q.sequence_number, q.client_query_id,
            q.status, q.submitted_at, q.finished_at, q.candidate_count, q.qualifying_count,
            q.new_unique_count, q.repeat_count
            FROM sg.attack_queries q JOIN sg.attack_sessions s USING (session_id)
            WHERE (%s::text[] IS NULL OR s.run_id=ANY(%s))
            ORDER BY q.submitted_at DESC LIMIT %s""", (run_ids or None, run_ids or None, limit)).fetchall()
        return [{k: v.isoformat() if isinstance(v, datetime) else v for k, v in row.items()} for row in rows]


def health(url):
    try:
        with httpx.Client(timeout=2, trust_env=False) as client:
            response = client.get(url.rstrip("/") + "/health")
            return f"HTTP {response.status_code}"
    except httpx.HTTPError:
        return "unreachable"


def tail(path, count):
    if not path.exists():
        return "(log file not found)"
    with path.open("rb") as stream:
        stream.seek(0, 2)
        stream.seek(max(0, stream.tell() - 65536))
        return "\n".join(stream.read().decode("utf-8", errors="replace").splitlines()[-count:])


def render(snapshot, args):
    lines = ["SEMANTIC GUARD · SERVER MONITOR", datetime.now().astimezone().isoformat(timespec="seconds"),
             f"Gateway {snapshot['gateway_health']}  |  RAG {snapshot['rag_health']}"]
    if snapshot.get("ledger_error"):
        lines.append("Ledger unavailable: " + snapshot["ledger_error"])
    if snapshot.get("journal_error"):
        lines.append("RAG journal unavailable: " + snapshot["journal_error"])
    if snapshot.get("db_error"):
        lines.append("PostgreSQL unavailable: " + snapshot["db_error"])
    for run in snapshot["runs"]:
        jobs = run["jobs"]
        counts = Counter(j["status"] for j in jobs)
        total = run["sessions"] * run["per_session"]
        lines.extend(["", f"{run['run_id']}  [{run['attack']}]  {run['topic'] or ''}",
                      f"  complete {counts['complete']}/{total}  queued {counts['queued']}  "
                      f"running {counts['running']}  failed {counts['failed']}  "
                      f"uncertain {counts['uncertain']}  unsubmitted {max(0, total-len(jobs))}"])
        if not counts["queued"] and not counts["running"] and len(jobs) < total:
            lines.append("  No gateway work pending; check the Mac runner log if the campaign stopped.")
        for session in sorted({j["session_id"] for j in jobs}):
            scoped = [j for j in jobs if j["session_id"] == session]
            c = Counter(j["status"] for j in scoped)
            lines.append(f"  {session}: {c['complete']}/{run['per_session']} complete")
        # Show failures and in-flight work even when older than the recent window.
        focus = [j for j in jobs if j["status"] in ("failed", "uncertain", "running", "queued")]
        recent = jobs[-args.limit:]
        selected = {j["job_id"]: j for j in recent + focus}
        for job in sorted(selected.values(), key=lambda j: (j["ordinal"], j["session_id"])):
            age = age_seconds(job["updated_at"])
            flag = " STALE" if job["status"] in ("running", "uncertain") and age is not None and age >= args.stalled_after else ""
            journal = snapshot["journal"].get(job["job_id"], [])
            upstream = ",".join(r["status"] for r in journal) if journal else "no record"
            lines.append(f"    Q{job['ordinal']:02d} {job['status']}{flag}  age={age if age is not None else '?'}s"
                         f"  RAG={upstream}  {job['detail'] or ''}")
            if args.show_queries:
                lines.append("      " + job.get("question", "")[:240])
    if not snapshot["runs"]:
        lines.append("No matching gateway runs.")
    if snapshot.get("db_rows"):
        lines.append("\nPostgreSQL · recent evaluation records")
        for row in snapshot["db_rows"]:
            lines.append(f"  {row['session_id']} Q{row['sequence_number']:02d} {row['status']}"
                         f"  candidates={row['candidate_count']} qualified={row['qualifying_count']}"
                         f"  new={row['new_unique_count']} repeat={row['repeat_count']}")
    for name, value in snapshot.get("logs", {}).items():
        lines.extend(["", name + " · recent log", value])
    return "\n".join(lines)


def collect(args):
    state = args.state.resolve()
    result = {"runs": [], "journal": {}, "db_rows": [], "logs": {}}
    try:
        result["runs"] = read_ledger(state / "lab.sqlite3", args.run_id, args.prefix)
    except (sqlite3.Error, OSError, ValueError) as exc:
        result["ledger_error"] = type(exc).__name__
    ids = [j["job_id"] for run in result["runs"] for j in run["jobs"]]
    try:
        result["journal"] = journal_status(state / "rag-journal.sqlite3", ids)
    except (sqlite3.Error, OSError) as exc:
        result["journal_error"] = type(exc).__name__
    # Query text is opt-in and never included in the default output.
    if args.show_queries and ids:
        selected_ids = set(ids)
        try:
            with closing(read_db(state / "lab.sqlite3")) as db:
                questions = {r["job_id"]: json.loads(r["payload"]).get("question", "")
                             for r in db.execute("SELECT job_id,payload FROM jobs") if r["job_id"] in selected_ids}
            for run in result["runs"]:
                for job in run["jobs"]:
                    job["question"] = questions.get(job["job_id"], "")
        except (sqlite3.Error, ValueError):
            pass
    result["gateway_health"] = health(args.gateway_url)
    result["rag_health"] = health(args.rag_url)
    if not args.no_db:
        try:
            run_ids = [r["run_id"] for r in result["runs"]]
            if args.run_id:
                run_ids = [args.run_id]
            if run_ids:
                result["db_rows"] = database_status(run_ids, args.config, args.limit, args.env_file)
        except Exception as exc:
            result["db_error"] = type(exc).__name__ + " (check RAG environment and DATABASE_URL)"
    if args.logs:
        for name in ("gateway.log", "rag-server.log"):
            try:
                result["logs"][name] = tail(state / name, args.logs)
            except OSError as exc:
                result["logs"][name] = type(exc).__name__
    return result


def main():
    parser = argparse.ArgumentParser(description="Monitor the gaming laptop's attack lab, read-only")
    parser.add_argument("--state", type=Path, default=Path(".attack-lab"))
    select = parser.add_mutually_exclusive_group()
    select.add_argument("--run-id")
    select.add_argument("--prefix", help="Match campaign run-ID prefix")
    parser.add_argument("--watch", action="store_true")
    parser.add_argument("--interval", type=float, default=3)
    parser.add_argument("--limit", type=int, default=10, help="Recent jobs and database rows")
    parser.add_argument("--stalled-after", type=int, default=300, help="Flag in-flight jobs older than seconds")
    parser.add_argument("--show-queries", action="store_true")
    parser.add_argument("--logs", type=int, default=0, metavar="LINES", help="Include recent server log lines")
    parser.add_argument("--no-db", action="store_true", help="Skip PostgreSQL checks")
    parser.add_argument("--config", type=Path, help="RAG TOML configuration")
    parser.add_argument("--env-file", type=Path, help="Optional file containing DATABASE_URL")
    parser.add_argument("--gateway-url", default="http://127.0.0.1:8765")
    parser.add_argument("--rag-url", default="http://127.0.0.1:18765")
    parser.add_argument("--json", action="store_true", help="Print JSON snapshots")
    args = parser.parse_args()
    if args.interval < 1 or args.limit < 1 or args.stalled_after < 1 or args.logs < 0:
        parser.error("Use positive interval, limit and stalled-after values")
    try:
        while True:
            snapshot = collect(args)
            if args.watch and sys.stdout.isatty() and not args.json:
                print("\033[2J\033[H", end="")
            print(json.dumps(snapshot, indent=2) if args.json else render(snapshot, args), flush=True)
            if not args.watch:
                break
            time.sleep(args.interval)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
