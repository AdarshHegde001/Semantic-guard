# Build the Semantic Guard database and embeddings

This guide starts with the sampled Amazon Reviews 2023 Parquet files and a
local PostgreSQL server. The four pilot categories are configured in
`config/ingestion.toml`. Importing all completed categories is also supported.

## 1. Prepare the machine

Install Python 3.11 or 3.12, PostgreSQL and pgvector for that PostgreSQL server.
The application database needs the `vector` extension enabled. Use an
administrator connection for the following commands if the database and login
do not exist yet.

```sql
CREATE ROLE semantic_guard_app LOGIN;
```

In psql, set the password interactively with `\password semantic_guard_app`.
Then create the database.

```sql
CREATE DATABASE semantic_guard OWNER semantic_guard_app;
```

Connect to `semantic_guard` as the administrator and enable the extension.

```sql
CREATE EXTENSION IF NOT EXISTS vector;
SELECT extname, extversion FROM pg_extension WHERE extname = 'vector';
```

The setup script uses the existing database and login. If they already exist,
skip their creation. The application login must be able to create the `sg`
schema and its tables. The extension must be on the server and enabled in this
database.

Place the sampled files in the repository using this layout.

```text
data/v1/
  Electronics/
    COMPLETE.json
    dataset_manifest.json
    products.parquet
    reviews.parquet
    relationships.parquet
  Home_and_Kitchen/
    ...
```

Copy the other completed category folders the same way. The data directory is
excluded from Git. For another location, pass `--source-root /path/to/v1` to
`import_raw.py`, or edit `source_root` in `config/ingestion.toml`.

## 2. Initialize

Run from the repository root.

Windows PowerShell

```powershell
py -3.11 ingestion/scripts/init_ingestion.py
```

macOS or Linux

```bash
python3.11 ingestion/scripts/init_ingestion.py
```

The script creates or reuses `.venv` for database imports and `.venv-rag`
for embeddings. It installs the corresponding Python dependencies, creates
`ingestion/.env` from the example if missing, and prompts for the default
application password when the placeholder is present. It applies the schema
migration and prepares the BGE model cache. An existing configured `.env` is
preserved. An exported `DATABASE_URL` takes precedence over the file.

For a different host or login, edit `ingestion/.env` before running setup.
The URL password must be percent encoded. Keep the file private. Setup needs
internet access for dependencies and the model. To defer the model download,
add `--skip-model-download`. The embedding command will download it when needed.

## 3. Import the raw data

Windows PowerShell

```powershell
py -3.11 ingestion/scripts/import_raw.py
```

macOS or Linux

```bash
python3.11 ingestion/scripts/import_raw.py
```

This imports the four configured pilot categories. Add `--all` to import every
completed category, or use `--category Electronics` to import one. Each category
is validated against its manifest and imported in a transaction. Rerunning
skips unchanged manifests. A failed category can be retried. Use `--force`
when intentionally reloading an unchanged manifest.

The import preserves source records, normalizes searchable fields, links reviews
to products and records category membership. It also builds the full text and
structured filter indexes. No model is needed for this step.

## 4. Generate embeddings and vector indexes

Windows PowerShell

```powershell
py -3.11 ingestion/scripts/embed_phase.py --device cuda --batch-size 4
```

macOS or Linux with CPU

```bash
python3.11 ingestion/scripts/embed_phase.py --device cpu
```

The runner embeds products, releases the model process, embeds reviews, then
builds the pgvector HNSW indexes and prints status. BGE Base is downloaded
from Hugging Face if missing from the local cache. Normalized vectors have
768 dimensions. The model name and batch settings are in
`config/ingestion.toml`.

For the RTX 3050, CUDA needs a compatible NVIDIA driver and a CUDA enabled
PyTorch installation in `.venv-rag`. Run `nvidia-smi` to inspect the GPU.
Use the [PyTorch installation selector](https://pytorch.org/get-started/locally/)
for your operating system and CUDA setup if the default installation lacks
CUDA support. Check availability in PowerShell with

```powershell
.venv-rag\Scripts\python.exe -c "import torch; print(torch.cuda.is_available())"
```

Start with batch size 4 on the 4 GB GPU. If memory is exhausted, rerun with
`--batch-size 2` or `--device cpu`. Saved vectors are reused on restart.
The default device is CPU. Use `--skip-indexes` to defer index creation.

Indexes can take substantial time and disk space. They are built in a
transaction and can block writes. Keep enough free space for the database,
indexes and PostgreSQL transaction logs. If you deferred indexes, activate the
base environment and run `semantic-guard-ingest indexes`.

## 5. Check progress and resume

Activate the base environment using `.venv\Scripts\Activate.ps1` on Windows
or `source .venv/bin/activate` on macOS/Linux, then run

```text
semantic-guard-ingest status
```

The status shows category import counts and total and embedded row counts.
Empty reviews may have no vector. Interrupting the embedding job leaves
committed batches intact. Rerun `embed_phase.py` to continue. For individual
steps, use `semantic-guard-ingest embed --kind products` or
`semantic-guard-ingest embed --kind reviews` from the model environment.

## Storage and scope

The `sg` schema contains products, reviews, category memberships, numeric
attributes, relationships, import manifests and a telemetry table. Each review
references its product. Product and review embeddings are stored on their
respective rows. Long review chunks are pooled into one review vector.

Query understanding, hybrid retrieval, reranking, answer generation, API
endpoints and asynchronous telemetry writes are later milestones.
