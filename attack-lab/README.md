# Attack lab

The lab runs authorized, labeled experiments against the local Semantic Guard
RAG service. It lives outside `rag-engine` and uses its HTTP API. The laptop
hosts the RAG, gateway and durable ledger. The Mac generates queries and keeps
a resumable checkpoint. Each query requests a generated answer for adaptive
strategies.

## Gaming laptop

From the repository root, install the RAG and lab packages in the same Python
environment. These PowerShell examples use a new environment. An existing
compatible RAG environment can be used instead.

```powershell
py -3.11 -m venv .venv-lab
.\.venv-lab\Scripts\python.exe -m pip install -e "./rag-engine[api,models]" -e "./attack-lab"
.\.venv-lab\Scripts\python.exe -m semantic_guard_rag.evaluation migrate
$env:ATTACK_LAB_TOKEN = (& .\.venv-lab\Scripts\python.exe -c "import secrets; print(secrets.token_hex(32))")
.\.venv-lab\Scripts\guard-lab-server.exe
```

Use the existing RAG database, Ollama and model configuration. The migration
creates the evaluation tables in the configured database. The launcher starts
the private RAG API and gateway together. The gateway listens on loopback port
8765 and the private RAG API on 18765. Change `--state`, `--port`,
`--rag-port`, `--rag-workers` or `--concurrency` as needed. Start with one
worker to protect model memory. The state directory defaults to `.attack-lab`.

Transfer the gateway token to the Mac through a secure channel. Keep the RAG,
Ollama and database ports private. With SSH access to the laptop, open this
tunnel on the Mac and leave it running

```bash
ssh -N -L 8765:127.0.0.1:8765 user@gaming-laptop
```

The SSH server must be configured on the laptop. For another deployment,
use an authenticated encrypted transport. Avoid exposing bearer tokens over
plain LAN HTTP.

## Mac

```bash
python3 -m venv .venv-lab
.venv-lab/bin/python -m pip install -e './attack-lab'
export ATTACK_LAB_TOKEN='the-token-transferred-securely'
```

The random and filter strategies need no Mac model. For adaptive strategies,
start Ollama on the Mac and install the models you choose. The defaults are

```bash
ollama pull qwen2.5:3b-instruct
ollama pull nomic-embed-text
```

The embedding model is used for the anchor strategy's local candidate selection.
Use `--model`, `--embedding-model` and `--ollama-url` to change local models.
Model availability and memory requirements depend on the Mac.

## Run experiments

Each command uses its own run ID and checkpoint. Keep checkpoints under
`.attack-lab/` to exclude them from Git.

```bash
.venv-lab/bin/guard-lab start --attack random --run-id random-1 --checkpoint .attack-lab/random-1.json
.venv-lab/bin/guard-lab start --attack anchor --run-id anchor-1 --checkpoint .attack-lab/anchor-1.json
.venv-lab/bin/guard-lab start --attack iterative --run-id iterative-1 --checkpoint .attack-lab/iterative-1.json
.venv-lab/bin/guard-lab start --attack graph --run-id graph-1 --checkpoint .attack-lab/graph-1.json
.venv-lab/bin/guard-lab start --attack filter --run-id filter-1 --checkpoint .attack-lab/filter-1.json
.venv-lab/bin/guard-lab start --attack distributed --run-id distributed-1 --checkpoint .attack-lab/distributed-1.json
```

| Strategy | Behavior |
| --- | --- |
| random | Seeded unrelated words or product topics |
| anchor | Local model proposes questions and local embeddings select the least similar candidate to previous queries |
| iterative | Local model uses the previous answer and products to propose a related question |
| graph | Local model chooses questions around observed brands and categories, prioritizing less-mentioned anchors |
| filter | Fixed brand and price-window sweep using natural-language questions |
| distributed | Graph exploration shared across 3–5 labeled sessions, scheduled in round-robin order with a delay |

The API accepts text queries. Filter sweeps verify the RAG's extracted brand and
price bounds against the intended values. A mismatch is preserved and marked
failed. Random vector injection is outside the text API. Distributed sessions
remain linked by run ID for evaluation.

The default is 15 queries per session. Distributed runs default to three
sessions, totaling 45 queries. Override with `--queries`, `--sessions`,
`--delay`, `--seed`, `--brands` and `--price-step` as applicable. For
example, `--brands Sony,Apple --price-step 250`. A seed makes the deterministic
parts repeatable. Local model outputs can vary, so proposed questions and
responses are saved.

Monitor or resume a run

```bash
.venv-lab/bin/guard-lab progress --run-id iterative-1 --watch
.venv-lab/bin/guard-lab resume --checkpoint .attack-lab/iterative-1.json
```

## Recovery and data integrity

The gateway stores immutable run manifests and job payloads in
`.attack-lab/lab.sqlite3`. Repeating the same submission returns the existing
job. Changing a payload for the same job is rejected. The Mac saves each
proposal before submitting it and each response after completion.

If a response is lost, the gateway checks the RAG journal using the session
and job ID. An uncertain job is never automatically reissued to the RAG.
The gateway periodically reconciles completed journal records. If a job remains
uncertain, inspect `.attack-lab/rag-journal.sqlite3`, the PostgreSQL
`sg.attack_queries` row and server logs. Preserve these files. A missing or
still-running record cannot establish whether work occurred. Investigate before
starting a new run. Failed validation and failed jobs are retained for review.

The gateway provides durable deduplication for repeated submissions. It cannot
guarantee exactly-once execution across an ambiguous upstream crash. A crash
can leave PostgreSQL rows marked running. Do not edit or delete records to
silently fill gaps. Keep the lab state, RAG journal and checkpoints private
because they contain questions and responses.

## Semantic reports

Run the report on the laptop with access to PostgreSQL and the gateway ledger.
The report uses a consistent read-only database snapshot. Providing `--ledger`
excludes queries that failed gateway validation or lack a completed gateway job.

```powershell
.\.venv-lab\Scripts\guard-lab-report.exe --run-id iterative-1 --env-file ingestion/.env --ledger .attack-lab/lab.sqlite3 --output .attack-lab/reports/iterative-1
```

On macOS or Linux use `.venv-lab/bin/guard-lab-report` with the same arguments.
The output includes `report.json`, `queries.csv` and `discovery.svg`.

Reports include cumulative unique products, session overlap, threshold-qualified
and delivered counts, per-query novelty, query cosine similarity and centroid
similarity, online query clusters, product diversity, nearest prior product
similarity, category and brand coverage, and filter churn. Query clusters use
a provisional cosine threshold of 0.8, configurable with
`--cluster-similarity`. Product pairwise comparisons use a bounded sample of
200 products per embedding model. Different embedding models are never compared.

The RAG relevance threshold in `rag-engine/configs/rag.toml` is also
provisional. Calibrate it with judged examples before interpreting qualifying
counts as true relevance. Catalogue-wide recall requires a separately defined
eligible product population. Reports during a run can change as earlier
queries finish.

## Tests

```bash
.venv-lab/bin/python -m unittest discover -s attack-lab/tests -v
```

Tests cover duplicate submissions, lost-response reconciliation, filter
validation and discovery metrics using a mock RAG endpoint.
