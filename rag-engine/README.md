# Semantic Guard RAG engine

The engine interprets shopping questions, applies SQL constraints, combines
lexical and vector search, reranks products, retrieves scoped reviews and
generates answers from evidence. It uses the existing PostgreSQL `sg` schema.
The command line interface runs the pipeline locally.

## Setup

Run from the repository root with the Python 3.11 or 3.12 environment used for
ingestion. On Windows PowerShell use:

```powershell
.venv-rag\Scripts\python.exe -m pip install -e './rag-engine[models]'
ollama pull qwen2.5:3b-instruct
```

On macOS or Linux use:

```bash
.venv-rag/bin/python -m pip install -e './rag-engine[models]'
ollama pull qwen2.5:3b-instruct
```

Start Ollama on the machine running the engine. The embedding and reranking
models download from Hugging Face on first use. The engine reads
`DATABASE_URL` from the environment, then `rag-engine/.env`, then
`ingestion/.env`. Copy `.env.example` to `rag-engine/.env` if a separate
connection is needed. Keep credentials private.

The model and retrieval settings live in `configs/rag.toml`. The embedding
model, dimensions and sequence length must match the ingestion settings.
The default model workers use CPU. Ollama manages its own device selection.

## Run

After importing and embedding the catalogue, inspect readiness with:

```powershell
.venv-rag\Scripts\semantic-guard-rag.exe check
.venv-rag\Scripts\semantic-guard-rag.exe query "Find wireless headphones for commuting" --session demo
```

On macOS or Linux:

```bash
.venv-rag/bin/semantic-guard-rag check
.venv-rag/bin/semantic-guard-rag query "Find wireless headphones for commuting" --session demo
```

Use `--search-only` to skip answer generation, `--limit 5` to set the number
of products, and `--no-telemetry` to disable logging for a request. Search still
uses Qwen for query interpretation. A simple ASIN lookup can fall back to
deterministic parsing when Ollama is unavailable. Use `--answer-only` to print
just the generated answer text instead of the full JSON result; it runs answer
generation and cannot be combined with `--search-only`.

## Pipeline

1. Qwen returns JSON matching the Pydantic query schema. The catalogue layer
   resolves brands, categories, identifiers and supported numeric attributes.
2. Parameterized SQL enforces the same constraints for lexical and dense
   candidates. Category membership and source category paths are both supported.
3. PostgreSQL full text ranking and pgvector cosine distance produce candidate
   lists. Reciprocal rank fusion combines their positions with a default
   constant of 60. Pure structured queries use SQL ordering directly.
4. MiniLM scores the fused shortlist. Exact product lookups and structured
   listings can skip reranking.
5. Review questions search only reviews linked to the selected products.
   The selector includes positive and critical ratings when available.
6. `semantic_guard_rag.response` prepares bounded product and review evidence.
   Qwen writes a concise shopping response with inline evidence IDs. Unknown
   citation IDs cause the answer to be withheld.
7. A background writer records query and retrieval events in
   `sg.query_telemetry`. A full queue drops events and logs a warning.

The current implementation supports lookup, filters, recommendations,
comparisons, attribute questions, review questions and counts with explicit
structured filters. Comparisons require uniquely resolved product names or IDs.
Unknown attributes and ambiguous products require clarification. Currency
filters require recorded currency. Source prices currently have no currency
value unless the catalogue is enriched.

## Resource use and limitations

Each embedding or reranking stage runs in a subprocess and releases its model
memory on exit. Ollama uses `keep_alive: 0` by default. This limits simultaneous
model residency and adds cold start time. Measure latency and memory on the
gaming laptop before changing the policy.

The readiness command reports compatible embedding counts and index presence.
Partial embedding coverage can omit products from dense results. Review vectors
can be absent for empty reviews. A requested sort on semantic results applies
to retrieved candidates. A count requires structured constraints.

The engine checks that citation IDs exist in the supplied evidence. This check
does not prove every generated claim is supported. Review answer quality during
evaluation. Product descriptions and reviews can contain misleading content.

Evaluation reports remain a future milestone. The engine is callable from Python through `RagEngine`
in `semantic_guard_rag.engine`. Call `close()` when finished to drain telemetry.

## HTTP evaluation API

Install the API extra on the machine running the RAG engine. The Mac client only
needs the API extra and does not need database or model access.

```bash
.venv-rag/bin/python -m pip install -e './rag-engine[api,models]'
export SEMANTIC_GUARD_API_TOKEN="$(openssl rand -hex 32)"
.venv-rag/bin/semantic-guard-api --host 127.0.0.1 --port 8000 --workers 1
```

The default bind address is loopback. For a separate Mac, use an SSH tunnel
to the server, for example `ssh -N -L 8000:127.0.0.1:8000 user@server`.
Set the same token in the Mac environment through a secure channel. The server
requires its usual database and Ollama configuration. The client defaults to
`http://127.0.0.1:8000`. For direct LAN access, explicitly bind to a LAN
address and use a trusted encrypted transport. Bearer tokens over plain HTTP
are exposed to the network.

```bash
.venv-rag/bin/semantic-guard-client --session experiment-1 --attack adaptive \
  --run run-1 --output .semantic-guard/results.jsonl query "Find wireless headphones"
```

For bulk input, use a JSON array of strings or query objects. Objects may include
`question`, `client_query_id`, `limit` and `generate`.

```json
[
  {"question": "Find wireless headphones", "client_query_id": "001"},
  {"question": "Find USB keyboards", "client_query_id": "002", "generate": false}
]
```

```bash
.venv-rag/bin/semantic-guard-client --session experiment-1 --attack random \
  --run run-2 --output .semantic-guard/results.jsonl batch queries.json \
  --batch-size 25 --parallel 2
```

For adaptive execution, import `RagClient` from
`semantic_guard_rag.api_client`, call `query(question)`, inspect the returned
`result`, then choose the next question. Call `close()` when finished.
The client also exposes `batch(list_of_strings_or_objects)`.

### Transport and storage

`POST /v1/query` accepts a query and a `context` object containing required
`session_id` and `attack_type` and optional `run_id`. `POST /v1/batch` accepts
the same context and a `queries` array of 1–100 query objects. Both require
`Authorization: Bearer <token>`. The batch response preserves input order.
Each item contains a server-generated request ID, optional client query ID,
status and either the RAG result or a sanitized error. `GET /health` reports
process status and pending work. Interactive schemas are at `/docs`.

POST bodies are limited to 8 MiB. The server bounds outstanding queries with `--capacity` (default 200) and
concurrent executions with `--workers` (default 1). A full queue returns 429
before admitting any item in that batch. The client retries 429 responses
with a bounded delay and does not automatically retry network failures, since
the server may already have accepted the request. A disconnected client does
not cancel admitted work. A batch waits for all its items to finish.

The server records each started request and its response in a local SQLite
journal at `.semantic-guard/api.sqlite3` by default. Change the location with
`--journal`. It stores questions, responses, session and attack labels, run
IDs and timestamps. An interrupted process can leave records marked
`running`. The existing PostgreSQL telemetry also receives the evaluation
context when enabled, subject to its best-effort queue. Protect both the
journal and client JSONL files as potentially sensitive evaluation data.

Start with one worker. Each RAG execution can start model subprocesses and
call Ollama, so increasing concurrency can exhaust RAM or overwhelm the
model server. Batch transport reduces HTTP overhead; actual throughput is
limited by the model pipeline. Measure resource use before increasing workers.

## Attack simulation phases 1 and 2

The evaluation layer records the original query embedding, timestamps, session
sequence, candidate scores, returned products, actual LLM evidence IDs and the
full API response. Generation remains enabled by default so the Mac can use
the returned answer in its next adaptive query. Set `generate: false` only
when the experiment does not need an answer.

### Setup

Install the updated package, then apply the additive PostgreSQL migration on
the RAG machine using the configured `DATABASE_URL`.

```bash
.venv-rag/bin/python -m pip install -e './rag-engine[api,models]'
.venv-rag/bin/python -m semantic_guard_rag.evaluation migrate
.venv-rag/bin/python -m semantic_guard_rag.evaluation check
```

Start the API as described above. Evaluation storage is enabled by default.
The `--no-evaluation` flag disables it for ordinary serving. The migration
requires permission to create tables in `sg` and access to the vector extension.

### Configuration and interpretation

The `[evaluation]` section in `configs/rag.toml` controls the candidate limit,
score threshold and expected query count. The default of 15 is a planning
value, and sessions may contain more or fewer queries. A session ID fixes
the attack type, run ID and scoring configuration. Use a new session ID for
an independent run or a changed configuration.

The default threshold of `0.0` is **provisional**. Scores use the configured
cross-encoder's default activation. Calibrate the threshold on judged examples
before interpreting qualifying products as relevant. The evaluation scores up
to `candidate_limit` fused candidates and leaves normal serving selection
unchanged. Scoring additional candidates and embedding every original query
adds model work. Dense similarity is available for candidates found by the
dense retrieval stage.

The tables in PostgreSQL are

- `sg.attack_sessions` for labels and scoring settings.
- `sg.attack_queries` for query text, 768-dimensional embedding, timestamps,
  sequence, full response and per-query counts.
- `sg.attack_query_products` for candidate scores, threshold qualification,
  final rank, LLM evidence membership and discovery flags.
- `sg.attack_session_products` for one row per qualifying product per session,
  first discovery, last sequence and frequency.

Sequence numbers reflect the order workers reserve queries in PostgreSQL.
Parallel requests may reserve in a different order from the input array.
Discovery counts are recalculated in sequence order as earlier queries finish.
Counts can therefore change while earlier queries are still running. Failed
queries are recorded and excluded from discovery. A process interruption can
leave a query marked `running`.

For each successful query, `qualifying_count = new_unique_count + repeat_count`.
The unique count refers to products passing the evaluation threshold.
`final_rank` identifies products returned by the RAG pipeline, and
`sent_to_llm` identifies those included in generation evidence.

Example session report

```sql
SELECT sequence_number, submitted_at, status, candidate_count,
       qualifying_count, new_unique_count, repeat_count,
       sum(new_unique_count) OVER (ORDER BY sequence_number) AS cumulative_unique,
       response_json #>> '{result,answer}' AS answer
FROM sg.attack_queries
WHERE session_id = 'experiment-1'
ORDER BY sequence_number;
```

Use the same session ID across the Mac's sequential requests. Each successful
API response includes `sequence_number` and the normal `result`, including
`answer` when generated. The evaluation tables remain server-side. Semantic
similarity reports, plots and attack strategies are reserved for later phases.
