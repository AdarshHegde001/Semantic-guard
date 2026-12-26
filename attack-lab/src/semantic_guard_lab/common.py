import hashlib
import json
import os
import uuid
from pathlib import Path

NAMESPACE = uuid.UUID("de90af4e-88d8-4c72-89ae-9847ef1d5ad0")


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def job_id(run_id, session, ordinal):
    return str(uuid.uuid5(NAMESPACE, canonical([run_id, session, ordinal])))


def atomic_json(path: Path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    with temp.open("w", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temp, path)


def token():
    value = os.environ.get("ATTACK_LAB_TOKEN")
    if not value:
        raise RuntimeError("Set ATTACK_LAB_TOKEN to the gateway bearer token")
    return value
