# Attack modelling data

## Export attack-study tables

From the repository root, run:

```powershell
.\.venv-rag\Scripts\python.exe modelling\export_attack_data.py
```

The exporter reads the configured PostgreSQL database using the existing
`DATABASE_URL` from `rag-engine/.env` or `ingestion/.env`. It takes a
repeatable-read, read-only snapshot and writes CSVs under `data/attacks-sim`:

- `attack_sessions.csv`: attack type, run/session labels, scoring configuration,
  and expected query count.
- `attack_queries.csv`: submitted query text, status/timestamps, query embedding,
  response JSON, and per-query retrieval/discovery counts.
- `attack_query_products.csv`: candidate scores/ranks, threshold qualification,
  final rank, LLM inclusion, and discovery flags for each query/product pair.
- `attack_session_products.csv`: per-session first/last query, retrieval count,
  and best score for each qualifying product.
- `export_manifest.json`: export timestamp, row counts, file sizes, and SHA-256
  checksums for the four CSV files.

JSON/JSONB values are serialized as compact JSON inside their CSV cells, and
query embeddings are exported as PostgreSQL vector text. All table exports come
from the same database snapshot. Running the command again refreshes these
named output files without removing other files from the destination folder.
