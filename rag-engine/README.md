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

FastAPI, request authentication for LAN access, and evaluation reports are
future milestones. The engine is callable from Python through `RagEngine`
in `semantic_guard_rag.engine`. Call `close()` when finished to drain telemetry.
