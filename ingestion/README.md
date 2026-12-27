# Ingestion: build the local catalogue database

This folder contains the setup and import scripts that turn sampled Amazon
Reviews 2023 Parquet files into the PostgreSQL catalogue used by the RAG
engine. It also provides resumable product and review embedding jobs.

## Requirements and data layout

Use Python 3.11 or 3.12, PostgreSQL with `pgvector`, and the Parquet exports
from the [sampling notebooks](sampling-scripts/README.md). Place the four
configured category folders under `data/v1/`:

```text
data/v1/
  Beauty_and_Personal_Care/
  Cell_Phones_and_Accessories/
  Electronics/
  Home_and_Kitchen/
```

Each completed category folder contains `COMPLETE.json`,
`dataset_manifest.json`, `products.parquet`, `reviews.parquet`, and
`relationships.parquet`. Data is local and excluded from Git. To use another
location, set `source_root` in `config/ingestion.toml` or pass
`--source-root` to the import script.

Create the application role and database as a PostgreSQL administrator if they
do not already exist. Enter the password interactively in `psql`.

```sql
CREATE ROLE semantic_guard_app LOGIN;
```

```text
\password semantic_guard_app
```

```sql
CREATE DATABASE semantic_guard OWNER semantic_guard_app;
```

Connect to `semantic_guard` as an administrator and enable the extension:

```sql
CREATE EXTENSION IF NOT EXISTS vector;
```

The application role needs permission to create and manage the `sg` schema.
Keep the database password private.

## Initialize

Run from the repository root. On Windows:

```powershell
py -3.11 ingestion/scripts/init_ingestion.py
```

On macOS or Linux:

```bash
python3.11 ingestion/scripts/init_ingestion.py
```

The script creates or reuses `.venv` for database work and `.venv-rag` for
embedding models, prepares `ingestion/.env` when needed, and applies database
migrations. Use `--skip-model-download` to defer downloading the embedding
model. An existing `.env` is preserved. `DATABASE_URL` in the environment takes
precedence over values from env files. URL-encode special characters in the
password.

## Import sampled categories

From the repository root, import the four configured categories:

```powershell
py -3.11 ingestion/scripts/import_raw.py
```

Import a single category with `--category Electronics`; use `--all` to import
every completed category under the source root. Imports validate manifests,
normalize searchable fields, connect reviews to products, record category
membership, and create text and structured-filter indexes. Re-running skips an
unchanged manifest. Use `--force` only when intentionally reloading it.

## Generate embeddings and vector indexes

On the Windows Server with a CUDA-enabled PyTorch installation:

```powershell
py -3.11 ingestion/scripts/embed_phase.py --device cuda --batch-size 4
```

For CPU-only systems:

```powershell
py -3.11 ingestion/scripts/embed_phase.py --device cpu
```

The phase embeds products, releases the model, embeds reviews, then builds the
pgvector HNSW indexes and prints status. The BGE Base model produces normalized
768-dimensional vectors. Settings are in `config/ingestion.toml`. To check
CUDA in the embedding environment:

```powershell
.venv-rag\Scripts\python.exe -c "import torch; print(torch.cuda.is_available())"
```

Start with batch size 4 on a 4 GB GPU. If CUDA runs out of memory, rerun with a
smaller batch or `--device cpu`. Committed batches are reused after
interruption, so rerunning continues with missing vectors. Use `--skip-indexes`
to defer index creation; then activate `.venv` and run:

```powershell
.venv\Scripts\semantic-guard-ingest.exe indexes
```

Index creation can take time and needs free disk space for database files and
transaction logs.

## Check status

```powershell
.venv\Scripts\semantic-guard-ingest.exe status
```

Status reports imported category counts and total versus embedded product and
review rows. Empty reviews may not have vectors. To embed one kind separately,
use `semantic-guard-ingest embed --kind products` or
`semantic-guard-ingest embed --kind reviews` from the model environment.

## What this folder owns

The ingestion package manages the `sg` schema, import manifests, product and
review records, category memberships, numeric attributes, relationships,
embeddings, and search indexes. Query-time retrieval and answer generation are
implemented in [`rag-engine`](../rag-engine/README.md).
