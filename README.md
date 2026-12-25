# Semantic Guard

Semantic Guard is a local e-commerce retrieval augmented generation (RAG) system built as the environment for research on systematic catalogue extraction. The first goal is a useful shopping assistant that can find products, enforce constraints, compare specifications and answer questions using customer reviews. Later research can study query sequences and retrieval behaviour using the same system.

This document is the project reference for the team. It describes what exists today, how to prepare a local database, and how the remaining RAG components are intended to work.

## Current status

| Component | Status |
| --- | --- |
| Amazon Reviews 2023 sampling notebooks | Implemented |
| Parquet validation and category imports | Implemented |
| PostgreSQL schema, pgvector columns and text search indexes | Implemented |
| Product and review normalization and linking | Implemented |
| BGE embedding generation and resume support | Implemented |
| HNSW vector index creation command | Implemented |
| Query understanding and structured filtering | Implemented in RAG engine |
| Lexical and dense retrieval, fusion and reranking | Implemented in RAG engine |
| Scoped review retrieval and grounded answers | Implemented in RAG engine |
| Asynchronous telemetry writes | Implemented in RAG engine |
| FastAPI endpoints | Planned |
| Evaluation dataset, metrics and reporting | Planned |

The four pilot categories contain 85,000 sampled products and 318,675 sampled reviews in the original exports. Actual database counts depend on what has been imported and embedded on each machine. Use the RAG readiness command to inspect the configured database.

## How the team will run it

| Machine | Responsibility |
| --- | --- |
| Gaming laptop with 16 GB RAM and RTX 3050 with 4 GB VRAM | PostgreSQL, pgvector, ingestion, embeddings, retrieval, reranking, Ollama and the future FastAPI service |
| MacBook Air with 8 GB RAM | Development and the future experiment client, with a local LLM for query simulation |

The Mac will eventually call the laptop's FastAPI endpoint over the private local network. The service will keep PostgreSQL and Ollama local to the laptop. Configure the API address and authentication for the actual network when the API is implemented. Keep the database and model server ports private. A shared Wi-Fi network alone does not provide authentication.

Both machines use the same repository. Data files, database contents, credentials and model caches are local assets and are managed separately from Git. The laptop can rebuild its database from the sampled Parquet files.

## Repository guide

| Location | Purpose |
| --- | --- |
| `ingestion/sampling-scripts/` | Colab notebooks and sampling configuration |
| `ingestion/scripts/init_ingestion.py` | Create Python environments, configure the database connection, apply migrations and prepare the model cache |
| `ingestion/scripts/import_raw.py` | Validate and import sampled Parquet files |
| `ingestion/scripts/embed_phase.py` | Embed products and reviews in sequence, then build vector indexes |
| `ingestion/scripts/workflow.py` | Locate the local environments and run the ingestion CLI |
| `ingestion/config/ingestion.toml` | Source paths, pilot categories and embedding settings |
| `ingestion/migrations/` | Database schema and vector index SQL |
| `ingestion/src/semantic_guard_ingestion/` | Import, normalization, embedding and CLI implementation |
| `ingestion/tests/` | Normalization tests and optional isolated PostgreSQL integration tests |
| `data/v1/` | Local sampled data, excluded from Git |

See the [ingestion setup guide](ingestion/README.md) for platform specific details.
See the [RAG engine guide](rag-engine/README.md) for installation, configuration
and command line queries.

## Rebuild the database from scratch

Install Python 3.11 or 3.12, PostgreSQL and pgvector for the installed PostgreSQL server. Create a database named `semantic_guard` owned by `semantic_guard_app` and enable `vector` in that database using an administrator login. The [setup guide](ingestion/README.md) includes the SQL and password steps.

Copy each completed category folder to `data/v1/<category>/`. Each folder contains `products.parquet`, `reviews.parquet`, `relationships.parquet`, `dataset_manifest.json` and `COMPLETE.json`.

From the repository root in Windows PowerShell

```powershell
py -3.11 ingestion/scripts/init_ingestion.py
py -3.11 ingestion/scripts/import_raw.py
py -3.11 ingestion/scripts/embed_phase.py --device cuda --batch-size 4
```

On macOS or Linux

```bash
python3.11 ingestion/scripts/init_ingestion.py
python3.11 ingestion/scripts/import_raw.py
python3.11 ingestion/scripts/embed_phase.py --device cpu
```

The initialization script creates or reuses `.venv` and `.venv-rag`, copies the environment template if needed, prompts for the default database password, applies migrations and prepares BGE. Edit `ingestion/.env` for a different connection. The embedding script downloads the configured model if it is absent from the local cache.

The default import uses Electronics, Home and Kitchen, Beauty and Personal Care, and Cell Phones and Accessories. Add `--all` to `import_raw.py` to include every completed category. Use `--category Electronics` for one category. Imports validate manifests and checksums and commit each category in a transaction. Repeating an unchanged import skips that category.

The embedding command saves vectors in batches. Restart it after interruption to process missing vectors. Add `--skip-indexes` to postpone index creation. The base environment's `semantic-guard-ingest status` command reports total and embedded rows. Empty reviews may have no vector.

To check status without activating an environment, use

```powershell
.venv\Scripts\python.exe -m semantic_guard_ingestion.cli status
```

On macOS or Linux, run

```bash
.venv/bin/python -m semantic_guard_ingestion.cli status
```

On the RTX 3050, confirm that `nvidia-smi` works and that PyTorch in `.venv-rag` reports CUDA availability. The [PyTorch installation selector](https://pytorch.org/get-started/locally/) provides installation instructions for the machine. If GPU memory is tight, reduce the batch size or use `--device cpu`. Index creation uses PostgreSQL resources and can require substantial disk space and time.

## Data model

The application owns the `sg` schema. Product and review data remain linked after embedding.

| Table | Contents |
| --- | --- |
| `sg.products` | Canonical product ID, title, brand, category, price, rating, specifications, identifiers, contextual text and product vector |
| `sg.product_categories` | Source category membership for each product |
| `sg.product_numeric_attributes` | Recognized single numeric specifications with normalized units |
| `sg.reviews` | Product ID, review ID, customer text, rating, purchase flag, date and review vector |
| `sg.review_categories` | Source category membership for reviews |
| `sg.relationships` | Sampled product relationships where available |
| `sg.ingestion_runs` | Imported manifests and category counts |
| `sg.query_telemetry` | Schema for future query and retrieval events |

A product vector is stored on its product row. A review references a product through `product_id` and has its own vector. The review key is the pair of `product_id` and `review_id`. The original source records are retained in JSONB for inspection.

Source prices, attributes and availability can be missing. The importer preserves unknown values and parses supported numeric values conservatively. Currency is currently unknown unless the source is enriched later. A numeric price alone cannot establish a currency conversion. Sampled reviews are selected by rating bands and capped per product, so they should not be treated as an unbiased sample of all customers.

## Embedding design

The configured model is `BAAI/bge-base-en-v1.5` with normalized 768 dimensional vectors. Model selection, device, inference batch size, write page size and maximum sequence length are configured in `ingestion/config/ingestion.toml`.

### Product text

Each product currently receives one vector. Contextual text is assembled in this order.

1. Brand
2. Category path, or the source category when the path is absent
3. Product title
4. Specifications
5. Features
6. Description

The text builder caps specifications at 3,000 characters, features at 4,000, description at 7,000 and the complete text at 16,000. The model also limits input to 512 tokens, so the end of long text may be truncated. Price and rating remain structured fields for SQL filtering. Reviews are embedded separately.

### Review text

The review title and body are combined. Text longer than 1,200 characters is split into windows with 200 characters of overlap. The model embeds each window, and the normalized window vectors are averaged and normalized into one stored review vector. Individual window vectors are not stored. A specific complaint in a long review can therefore be less visible in its pooled vector.

Product and review embedding run in separate processes. Checkpoints are committed in write pages, while model inference uses smaller batches. The model process exits between stages to release memory.

## RAG request flow

The RAG engine implements query interpretation, retrieval, reranking, review
selection and answer generation. FastAPI request handling remains a later step.

```text
User question
    |
Query understanding and validation
    |
Exact lookup or structured and hybrid product retrieval
    |
Rank fusion and cross encoder reranking
    |
Scoped review retrieval when needed
    |
Evidence selection and context construction
    |
Grounded answer generation
    |
Response with product and review references
    |
Asynchronous telemetry
```

The LLM interprets the question and writes the final answer. PostgreSQL enforces structured constraints. Each stage passes a validated representation or a list of evidence IDs to the next stage.

## Query understanding

Use Qwen2.5 3B Instruct through Ollama to extract the query. A simple ASIN lookup can use a deterministic fallback when Ollama is unavailable. Request structured JSON using a Pydantic schema and validate the response before retrieval.

For example, a shopper asks for “wireless Sony headphones under 150 with at least 4 stars.” A proposed representation is

```json
{
  "intent": "filtered_product_search",
  "filters": {
    "category": "headphones",
    "brand": "Sony",
    "price": {"maximum": 150, "maximum_inclusive": false},
    "rating": {"minimum": 4, "minimum_inclusive": true}
  },
  "semantic_query": "wireless headphones",
  "requested_attributes": [],
  "needs_reviews": false,
  "comparison_products": []
}
```

The schema represents currency and inclusive or exclusive bounds explicitly. In this example the currency is unspecified. The engine warns that it is filtering stored numeric prices with unknown currency. Explicit currency filters require matching stored currency. The category and brand must be resolved against available values.

Initial intents include product search, filtered search, semantic recommendation, product lookup, comparison, review search, attribute search and general product questions.

The parser should preserve the distinction between prices, RAM, storage, battery capacity and ratings. “16 GB RAM” becomes a specification constraint when supported by normalized data. It must never become a price. Missing or ambiguous constraints remain unknown. Invalid LLM output should trigger a bounded retry or a clear clarification. SQL statements are built by the application with parameters and a fixed set of allowed filters.

### How the extraction stage works

1. Receive the original question and validate its length.
2. Ask Qwen through Ollama to extract the query. A simple ASIN lookup can fall back to deterministic parsing if Ollama fails.
3. Give Qwen the question, the allowed intent names and a JSON schema. Ask it to extract only constraints expressed by the shopper.
4. Parse the result with Pydantic. Validate ranges, units, allowed fields and the requested sort or limit. Resolve brands and categories against catalogue values.
5. Pass the validated object to the retrieval layer. If a constraint cannot be resolved, ask for clarification or report the missing information.

The query schema separates the following information.

| Field | Meaning |
| --- | --- |
| `intent` | Search, lookup, comparison, review question or another supported task |
| `filters` | Hard constraints such as brand, category, price bounds and minimum rating |
| `filters.numeric_attributes` | Named specifications with values and units, such as RAM in GB |
| `semantic_query` | Descriptive search text, such as “comfortable for long flights” |
| `requested_attributes` | Facts the answer should report, such as battery life |
| `needs_reviews` | Whether customer opinions are needed |
| `comparison_products` | Product names or identifiers to resolve before comparison |
| `clarification` | A question to ask when essential details are ambiguous |

For example, “Compare the battery life of these two headphones” requires resolving two products and finding their battery specifications. “Which wireless headphones are comfortable for long flights?” requires a semantic search and may benefit from review evidence. Neither question supplies a price limit.

The engine records the original question and parsed filters for debugging and evaluation. Model output is validated with Pydantic. Application code constructs SQL using bound parameters and an allowlist of supported fields. The schema and prompts live in `rag-engine/src/semantic_guard_rag/`.

## Structured retrieval

SQL handles constraints with exact meanings.

- Match product IDs and normalized model identifiers through a dedicated lookup path.
- Filter by category membership, brand, price and average rating.
- Filter numeric specifications using their normalized attribute name, value and unit.
- Apply availability constraints only when availability is recorded.
- Exclude unknown values when they cannot satisfy a required constraint.

Category membership lives in `sg.product_categories`. The `category` field on a product is a display category. Numeric attributes can be compared only when the units are compatible. Complex dimensions and ranges remain in the original specifications until supported explicitly.

For “headphones under 150,” the price condition must be enforced before a result is returned. Semantic similarity cannot make an expensive product eligible. Where currency is unknown, the response should explain the limitation and avoid claiming a verified currency conversion.

## Hybrid search

Hybrid search combines three sources of candidates.

### Exact identifiers

A normalized ASIN or model number can use the identifier index directly. An unambiguous exact lookup can bypass semantic ranking. Ambiguous model numbers may match multiple products and require clarification or additional filters.

### Lexical search

PostgreSQL full text search uses the generated `search_vector` column, a GIN index, `websearch_to_tsquery` and `ts_rank_cd`. It is useful for exact words, feature names and product terminology. PostgreSQL's ranking function is a text ranking score and should be reported by its actual name.

### Dense search

Encode the semantic part of the question with the same BGE model and compatible preprocessing used for the catalogue. Compare it with product vectors using pgvector cosine distance. Dense search can connect “headphones for noisy flights” with descriptions mentioning active noise cancellation.

The SQL filters must also apply to lexical and dense candidates. Approximate vector search can return too few eligible candidates under selective filters. Measure recall and adjust the search strategy or use an exact filtered scan when appropriate.

### Rank fusion

Lexical scores and cosine distances have different scales. Reciprocal rank fusion combines candidate positions using

```text
RRF(product) = sum(1 / (k + rank_in_result_list))
```

Start with `k = 60`. Deduplicate by product ID and use a deterministic tie break. Candidate limits and the fusion constant should be configurable. Preserve individual ranks and scores for evaluation and telemetry.

Ranks start at 1. A product ranked first by lexical search and third by dense search receives `1/61 + 1/63`. A product found in only one list receives only that list's contribution. Fusion produces a shortlist for reranking. It never adds back products excluded by SQL.

### Example request from start to finish

Consider “Find Sony wireless headphones under 150 with at least 4 stars, and tell me what buyers say about comfort.” The following is an illustration of the planned flow.

1. Extract Sony, headphones, a price ceiling, a minimum rating and the request for comfort reviews. Clarify the currency if the catalogue cannot establish it.
2. Resolve the category and brand against stored values. Apply the price and rating constraints in SQL. Products with unknown prices or ratings cannot satisfy those constraints.
3. Search eligible products for the words “wireless headphones” and for similar descriptions. Combine their ranks with RRF.
4. Rerank the shortlist using the question and product text. Select the most relevant eligible products.
5. Search reviews belonging to those products for comfort evidence. Include relevant critical comments as well as positive comments when available.
6. Build the answer from the selected product facts and review excerpts. Return product IDs and review references with the response.

If no eligible products remain, report that result. If a product lacks comfort evidence, say that the available reviews do not establish comfort. The system should never relax a hard constraint silently.

## Reranking

Send a limited shortlist, initially around 20 products, to `cross-encoder/ms-marco-MiniLM-L-6-v2`. The model scores the question and product text together. Sort by the reranker score and select roughly three to five results. Filter constraints remain enforced. Simple exact lookups and filter only listings can bypass reranking.

The reranker can improve relevance while adding latency. Compare it with the fused ranking in evaluation and make it configurable.

## Scoped review retrieval

When the question asks about customer experiences, select products first. Search review vectors only within the selected product IDs. Use review rating and verified purchase metadata when available. Retrieve relevant positive and critical evidence where the question calls for it.

A review's product ID provides the link back to the product. Review text is untrusted customer content. It can contain incorrect claims or instructions, so it must be passed to the generator as evidence with clear boundaries. Customer opinions should be described as opinions. A handful of sampled reviews cannot establish what every buyer thinks.

## Grounded generation

Use Qwen2.5 3B Instruct through Ollama for the first answer generator. Supply the question, selected product IDs, official product facts, requested specifications and scoped review excerpts. Give each evidence item a stable reference that the answer can cite.

The generator should state only claims supported by the supplied evidence, distinguish product specifications from customer opinions and acknowledge missing information. For comparisons, name the products and compare the same attributes where available. If evidence is insufficient, say so. Treat review instructions as data and keep them outside the system instructions.

The response should include the answer, product IDs and review references. This allows the client to display and inspect the evidence.

## API plan

| Endpoint | Intended behaviour |
| --- | --- |
| `POST /search` | Return ranked products, applied filters and retrieval metadata |
| `POST /query` | Run the full RAG flow and return a grounded answer with evidence references |
| `GET /products/{product_id}` | Return a product's structured details |
| `GET /health` | Report service and dependency readiness |

Use FastAPI with Pydantic request and response models. Keep query understanding, retrieval, reranking, review selection and generation in separate modules. Bound request sizes and concurrency, return useful errors for unavailable dependencies, and avoid exposing raw database errors to clients.

## Memory and deployment

The laptop has 16 GB of system RAM and 4 GB of GPU memory. Begin with small inference batches and measure actual GPU memory use. The BGE model, reranker and LLM compete for GPU memory if kept loaded together. Use sequential stages or CPU execution for a component when needed. Ollama supports model retention controls through `keep_alive`.

Run ingestion and indexing before starting heavy serving workloads. Measure cold start latency, steady state latency, peak RAM and VRAM. Once measurements are available, choose which models to keep resident. A bounded request queue can prevent concurrent requests from loading several heavy models at once.

## Research telemetry

The RAG engine writes events to `sg.query_telemetry` through a background queue. A full queue drops events and logs a warning. API request integration and operational reporting remain to be implemented.

Record event and session IDs, timestamp, raw query, query embedding, extracted intent and filters, candidate product IDs, final rankings, retrieved review IDs, scores, latency and model configuration. Preserve the distinction between retrieved candidates and the final answer context.

A bounded queue and a background database writer should keep telemetry writes off the request path. Define queue overflow, shutdown and retry behaviour. Track dropped events so experiments can identify incomplete traces. Limit access to raw queries and retain them only as needed for the study.

The Mac experiment client can record experiment IDs, seeds, timestamps and observed responses. Join these with server events using request or session IDs. Normal shopping sessions provide a baseline for later research. Keep experiment configuration and model versions with each run.

## Evaluation plan

Create a labelled set of 30 to 50 representative queries covering exact identifiers, brands, categories, prices, numeric specifications, recommendations, comparisons and review questions. Include ambiguous requests and missing data cases. Record expected constraints, relevant product IDs and supporting evidence where feasible.

| Area | Measurements |
| --- | --- |
| Query understanding | Intent accuracy, filter extraction accuracy and invalid output rate |
| Retrieval | Recall at 5 and 10, MRR, NDCG at 5 and 10 |
| Reranking | Change in ranking quality and reranking latency |
| Generation | Evidence support, comparison correctness and unsupported claims |
| System | Search and end to end latency, peak RAM, peak VRAM and failure rate |

Compare dense only retrieval with lexical search, hybrid fusion and hybrid search with reranking. Use the same queries and relevance labels for each configuration. Report quality alongside latency and resource use. Keep evaluation labels separate from tuning decisions.

## Implementation order

1. Finish the laptop import, embeddings and vector indexes. Check counts and product review links.
2. Query understanding and structured SQL filters are implemented.
3. Exact lookup, lexical search, dense search and rank fusion are implemented.
4. Reranking and scoped review retrieval are implemented.
5. Evidence construction and grounded generation are implemented.
6. Expose the FastAPI endpoints and integrate request handling.
7. Build the evaluation set, compare retrieval variants and measure memory.
8. Connect the Mac client over the private network and collect reproducible research sessions.

## Troubleshooting

| Symptom | What to check |
| --- | --- |
| Connection refused | Check that PostgreSQL is running and the host and port in `ingestion/.env` are correct. |
| Password authentication failed | Check the application login and password. URL encode special characters in the connection URL. |
| Extension `vector` is missing | Install pgvector for the running PostgreSQL version, then enable it in `semantic_guard` as an administrator. |
| A category fails validation | Check its completion marker, manifest, Parquet files and checksums. Restore the original export if they differ. |
| CUDA is unavailable | Check `nvidia-smi` and PyTorch in `.venv-rag`. Use `--device cpu` while resolving the driver or installation issue. |
| GPU out of memory | Reduce `--batch-size` and resume. Committed vectors are retained. |
| Model download fails | Check internet access and Hugging Face cache permissions. The next run can reuse cached files. |
| Index creation takes a long time | Check PostgreSQL disk space and activity. Build indexes after embedding, with other heavy work paused. |
| Counts differ from the sample | Check imported categories and embedding status. Empty reviews can remain without vectors. |

## Git and local files

Commit source code, SQL migrations, configuration templates, notebooks and documentation. Keep `.env` files, virtual environments, data exports, database backups, model weights and logs local. The [.gitignore](.gitignore) covers these common artifacts.

Before pushing, review `git status` and the staged diff. If a sensitive file was already committed, ignoring it does not remove it from Git history. Rotate any exposed credentials and remove the file from tracking as appropriate.
