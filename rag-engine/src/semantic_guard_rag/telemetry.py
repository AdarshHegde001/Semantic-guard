import json
import logging
import queue
import threading

import psycopg
from psycopg.types.json import Jsonb

from .models import vector_literal

LOGGER = logging.getLogger(__name__)
_STOP = object()


class TelemetryWriter:
    def __init__(self, dsn: str, enabled: bool, capacity: int = 128):
        self.dsn = dsn
        self.enabled = enabled
        self.queue = queue.Queue(maxsize=max(1, capacity))
        self.dropped = 0
        self.failed = 0
        self.thread = None
        if enabled:
            self.thread = threading.Thread(target=self._run, name="rag-telemetry", daemon=True)
            self.thread.start()

    def submit(self, event: dict) -> None:
        if not self.enabled:
            return
        try:
            self.queue.put_nowait(event)
        except queue.Full:
            self.dropped += 1
            LOGGER.warning("Telemetry queue full, event dropped")

    def _run(self):
        while True:
            event = self.queue.get()
            try:
                if event is _STOP:
                    return
                vector = event.get("vector")
                with psycopg.connect(self.dsn, connect_timeout=5) as conn:
                    conn.execute("""INSERT INTO sg.query_telemetry
                        (event_id,session_id,raw_query,query_embedding,extracted_intent,
                         extracted_filters,retrieved_product_ids,final_ranked_product_ids,
                         retrieved_review_ids,retrieval_metadata)
                        VALUES (%s,%s,%s,%s::vector,%s,%s,%s,%s,%s,%s)""",
                        (event["request_id"], event.get("session_id"), event["question"],
                         vector_literal(vector) if vector else None, event.get("intent"),
                         Jsonb(event.get("filters", {})), event.get("candidates", []),
                         event.get("products", []), event.get("reviews", []),
                         Jsonb(json.loads(json.dumps(event.get("metadata", {}), default=str)))))
            except Exception as exc:
                self.failed += 1
                LOGGER.warning("Telemetry write failed: %s", type(exc).__name__)
            finally:
                self.queue.task_done()

    def close(self):
        if self.thread:
            self.queue.put(_STOP)
            self.thread.join()
