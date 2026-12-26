import json
import sqlite3
from contextlib import closing
from pathlib import Path

from .common import canonical, digest, job_id


class Conflict(ValueError):
    pass


class Ledger:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self.connect()) as db, db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS runs (
                    run_id TEXT PRIMARY KEY, manifest TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
                );
                CREATE TABLE IF NOT EXISTS jobs (
                    job_id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES runs(run_id),
                    session_id TEXT NOT NULL, ordinal INTEGER NOT NULL,
                    payload TEXT NOT NULL, status TEXT NOT NULL,
                    response TEXT, detail TEXT,
                    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
                    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
                    UNIQUE(run_id, session_id, ordinal)
                );
            """)

    def connect(self):
        db = sqlite3.connect(self.path, timeout=30)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        return db

    def register(self, manifest):
        run = manifest["run_id"]
        body = canonical(manifest)
        with closing(self.connect()) as db, db:
            db.execute("INSERT OR IGNORE INTO runs(run_id,manifest) VALUES (?,?)", (run, body))
            saved = db.execute("SELECT manifest FROM runs WHERE run_id=?", (run,)).fetchone()[0]
            if saved != body:
                raise Conflict("Run ID already has a different manifest")
        return manifest

    def manifest(self, run):
        with closing(self.connect()) as db:
            row = db.execute("SELECT manifest FROM runs WHERE run_id=?", (run,)).fetchone()
            return json.loads(row[0]) if row else None

    def enqueue(self, run, session, ordinal, payload):
        jid = job_id(run, session, ordinal)
        body = canonical(payload)
        with closing(self.connect()) as db, db:
            db.execute("INSERT OR IGNORE INTO jobs(job_id,run_id,session_id,ordinal,payload,status) "
                       "VALUES (?,?,?,?,?,'queued')", (jid, run, session, ordinal, body))
            row = db.execute("SELECT * FROM jobs WHERE job_id=?", (jid,)).fetchone()
            if row["payload"] != body:
                raise Conflict("Job already exists with different query or options")
            return self.decode(row)

    @staticmethod
    def decode(row):
        if row is None:
            return None
        result = dict(row)
        for key in ("payload", "response"):
            if result[key] is not None:
                result[key] = json.loads(result[key])
        return result

    def get(self, jid):
        with closing(self.connect()) as db:
            return self.decode(db.execute("SELECT * FROM jobs WHERE job_id=?", (jid,)).fetchone())

    def list_status(self, run):
        with closing(self.connect()) as db:
            return [dict(row) for row in db.execute(
                "SELECT job_id,session_id,ordinal,status,detail,created_at,updated_at FROM jobs "
                "WHERE run_id=? ORDER BY session_id,ordinal", (run,))]

    def by_status(self, status):
        with closing(self.connect()) as db:
            return [row[0] for row in db.execute("SELECT job_id FROM jobs WHERE status=? ORDER BY created_at, rowid", (status,))]

    def transition(self, jid, old, new, response=None, detail=None):
        with closing(self.connect()) as db, db:
            cur = db.execute("""UPDATE jobs SET status=?,response=?,detail=?,
                updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE job_id=? AND status=?""",
                (new, canonical(response) if response is not None else None, detail, jid, old))
            return cur.rowcount == 1
