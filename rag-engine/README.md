# RAG engine

This folder implements the local e-commerce RAG pipeline and its authenticated
HTTP API. It reads catalogue data and embeddings from the PostgreSQL `sg`
schema created by [`ingestion`](../ingestion/README.md). The Server runs the
engine; the Client can use its HTTP API without direct database or model access.

## Setup

From the repository root, install the package and its embedding/reranking
dependencies in the model environment. On Windows:

```powershell
.venv-rag\Scripts\python.exe -m pip install -e "./rag-engine[models]"
ollama pull qwen2.5:3b-instruct
```

On macOS or Linux:

```bash
.venv-rag/bin/python -m pip install -e './rag-engine[models]'
ollama pull qwen2.5:3b-instruct
```

Start Ollama on the Server. The engine reads `DATABASE_URL` from the process
environment, `rag-engine/.env`, or `ingestion/.env` (in that order). Keep
credentials in an untracked env file. RAG model and retrieval settings are in
[`configs/rag.toml`](configs/rag.toml); ingestion and query embedding settings
must remain compatible.

## Run the local CLI

Check database, model, embedding, and index readiness, then issue a query:

```powershell
.venv-rag\Scripts\semantic-guard-rag.exe check
.venv-rag\Scripts\semantic-guard-rag.exe query "Find wireless headphones for commuting" --session demo
```

Use `--answer-only` to print generated answer text, `--search-only` to skip
generation, `--limit 5` to cap returned products, and `--no-telemetry` to
disable request telemetry. `--answer-only` cannot be combined with
`--search-only`.

## Retrieval and answer flow

1. Query understanding produces a validated intent, filters, and semantic query.
2. Structured SQL constraints are applied while lexical and vector search find
   candidates in PostgreSQL.
3. Reciprocal rank fusion combines search positions; a cross-encoder reranks
   the shortlist when the query type needs it.
4. Review questions retrieve reviews scoped to selected products.
5. The response layer sends a bounded set of product details and relevant
   reviews to Ollama for a grounded shopping answer.
6. Query and retrieval telemetry is written asynchronously to
   `sg.query_telemetry` when enabled.

Supported query types include catalogue search, structured filters,
recommendations, comparisons, product attributes, reviews, and counts with
explicit structured filters. Product names used in comparisons must resolve
unambiguously. Results depend on facts present in the local catalogue; source
prices may have no currency value unless enriched.

## HTTP API for the Client

Install the API dependencies on the Server:

```powershell
.venv-rag\Scripts\python.exe -m pip install -e "./rag-engine[api,models]"
$env:SEMANTIC_GUARD_API_TOKEN = (py -c "import secrets; print(secrets.token_hex(32))")
.venv-rag\Scripts\semantic-guard-api.exe --host 127.0.0.1 --port 8000 --workers 1
```

The API defaults to loopback. Keep it there and use an encrypted tunnel for a
remote Client, or explicitly configure a protected deployment. Do not send a
bearer token over untrusted plain HTTP. The Client needs the API package and
the same token, but does not need database credentials or model files.

The API provides `GET /health`, `POST /v1/query`, and `POST /v1/batch`; the
interactive schema is available at `/docs`. Query and batch calls require
`Authorization: Bearer <token>` and an experiment context with session and
attack labels. Batch input accepts 1–100 query objects and preserves input
order. The request body limit is 8 MiB. Start with one worker: concurrent
requests can compete for RAM and Ollama capacity.

The Server keeps a local SQLite API journal under `.semantic-guard/` by
default, in addition to PostgreSQL evaluation telemetry. Protect these files
and exported responses as sensitive experiment data. The Client CLI supports
single and batch requests and writes JSONL output; see
`semantic-guard-client --help` for flags.

## Attack evaluation records

The API can save per-query embeddings, candidate scores, selected products,
answer evidence, and discovery counts to PostgreSQL. The evaluation migration
and checks can be run on the Server:

```powershell
.venv-rag\Scripts\python.exe -m semantic_guard_rag.evaluation migrate
.venv-rag\Scripts\python.exe -m semantic_guard_rag.evaluation check
```

Tables include `sg.attack_sessions`, `sg.attack_queries`,
`sg.attack_query_products`, and `sg.attack_session_products`. A query's
`new_unique_count + repeat_count` equals its qualifying product count. The
qualifying threshold is provisional until calibrated against judged examples;
do not treat it as a validated relevance label. Parallel requests can reserve
sequence numbers in a different order from submitted input. Failed and
unfinished queries should be excluded from completed-session analysis.

## Resource and evidence limits

Embedding, reranking, and generation share CPU, RAM, and GPU resources. Model
stages release memory between subprocesses, while Ollama manages its own device
selection. Start with one API worker and measure before increasing concurrency.
Partial vector coverage can reduce dense retrieval results. Generated answers
can still contain unsupported claims even when their evidence references are
valid, so evaluate answer quality and inspect source product/review text.
