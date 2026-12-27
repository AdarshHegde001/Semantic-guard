# Attack lab

## Dashboard over private LAN HTTP

The Mac dashboard provides target configuration, campaign planning, execution,
progress, query answers, discovery metrics and JSON export.

On the gaming laptop, from the repository root, update the lab package and
start the gateway on the LAN. The RAG API remains on loopback.

```powershell
.\.venv-lab\Scripts\python.exe -m pip install -e "./attack-lab"
$env:ATTACK_LAB_TOKEN = (& .\.venv-lab\Scripts\python.exe -c "import secrets; print(secrets.token_hex(32))")
.\.venv-lab\Scripts\guard-lab-server.exe --lan --allow-client 192.168.1.42
```

Replace `192.168.1.42` with the Mac's private IPv4 address. Find the laptop's
address with `ipconfig` and the Mac's with System Settings → Wi-Fi → Details.
Transfer the token securely to the Mac. PostgreSQL, Ollama and the evaluation
migration must already be configured as described below.

If Windows Firewall blocks the connection, allow TCP 8765 from the Mac on the
Private network profile. Run this in an elevated PowerShell only if needed

```powershell
New-NetFirewallRule -DisplayName "Semantic Guard Lab 8765" -Direction Inbound -Protocol TCP -LocalPort 8765 -RemoteAddress 192.168.1.42 -Profile Private -Action Allow
```

On the Mac, update the package and start the dashboard from the repository root

```bash
.venv-lab/bin/python -m pip install -e './attack-lab'
.venv-lab/bin/guard-lab-ui
```

Open http://127.0.0.1:8780 in your browser. Enter the gaming laptop's private IP,
port 8765 and token, then select Test & connect. Choose a strategy and anchors,
save the plan, and select Run / resume in Live results. The dashboard stores
checkpoints under `.attack-lab/ui`. Stop leaves already submitted RAG work
running; resuming reconciles existing jobs.

HTTP exposes tokens and query contents to anyone able to observe LAN traffic.
Use this mode only on a trusted private network. For other networks use an
encrypted tunnel or HTTPS. The dashboard binds to Mac loopback and keeps the
gateway token in memory until it exits. The optional `--allow-client` restricts
gateway access to the specified address or subnet. Without it, LAN mode permits
RFC1918 IPv4 addresses and loopback.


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

## Catalogue-anchored campaigns

The committed `catalogues/pilot-anchors.json` was built from the four local
pilot product Parquet files. It contains 40 topic anchors, source file hashes,
product counts, child topics, observed brands and price windows. It contains
no product descriptions or review text. The snapshot reflects the sampled
files, so verify that the same samples were imported into the target database.

This is a catalogue-informed experimental condition. Each selected anchor
gets an independent run and session with 15 queries by default. The distributed
strategy uses three sessions per anchor. A campaign plan records the mapping
from anchor to run ID, the snapshot hash and model settings.

Reinstall the editable package after updating to register the new commands.
On the Mac, from the repository root

```bash
.venv-lab/bin/python -m pip install -e './attack-lab'
.venv-lab/bin/guard-lab-campaign plan \
  --catalogue attack-lab/catalogues/pilot-anchors.json \
  --campaign-id iterative-pilot-1 \
  --attack iterative --anchors-per-category 3 \
  --directory .attack-lab/iterative-pilot-1
```

Planning sends no queries. With the supplied snapshot this plans 12 anchors and
180 queries. Inspect the printed topics and `campaign.json` before running.

```bash
.venv-lab/bin/guard-lab-campaign run --directory .attack-lab/iterative-pilot-1
.venv-lab/bin/guard-lab-campaign status --directory .attack-lab/iterative-pilot-1
```

Run the same command again after interruption to resume from saved checkpoints.
Use `--anchor-id ID` repeatedly during planning to select specific anchors.
`--queries` changes the per-session budget. Use a new campaign ID and directory
for each independent experiment. The gateway token and connection tunnel are
configured as described above.

### Groq query generation

In the Mac dashboard, choose **Groq API** under **Query generator**. Enter a
Groq API key and select **Set key**, or start the dashboard with `GROQ_API_KEY`
set in its environment. The default model is `openai/gpt-oss-20b`. Create a new
campaign to use the selected provider. The key is held in dashboard memory and
passed to the runner through its environment. It is not saved in campaign files.
Set it again after restarting the dashboard if you entered it in the UI.

For command line planning, add `--provider groq --groq-model openai/gpt-oss-20b`
to `guard-lab-campaign plan` and set `GROQ_API_KEY` in the environment used to
run the campaign. Ollama remains the default. The anchor strategy uses Ollama
for embeddings when comparing candidate questions, so it still needs the local
embedding model. Iterative, graph and distributed generation use Groq for chat.
Random and filter strategies generate questions without an LLM.

Groq receives the prompt context, including catalogue and RAG response data used
by the selected strategy. Check that this data can be sent to the provider.
If Groq returns HTTP 429, wait for the quota to reset and resume the same
campaign. Groq model availability and limits depend on the account.

For a combined report, securely copy `campaign.json` to the laptop and run

```powershell
.\.venv-lab\Scripts\guard-lab-report.exe --campaign .attack-lab/iterative-pilot-1/campaign.json --env-file ingestion/.env --ledger .attack-lab/lab.sqlite3 --output .attack-lab/reports/iterative-pilot-1
```

The report counts unique products across the selected runs as well as within
sessions. The gateway ledger excludes failed validation when supplied.

### How the catalogue changes generation

- Adaptive strategies start with a fixed question about the selected topic.
  Subsequent Mac LLM prompts include the anchor, observed child topics, brands,
  recent query novelty and the strategy-specific response history.
- Anchor selection balances similarity to the selected topic against similarity
  to earlier queries using the Mac embedding model.
- The random baseline samples in-domain topic and child-topic templates.
- Filter sweeps use observed brand and price combinations for the selected
  topic. The gateway checks extracted brand and price bounds and retains
  mismatches as failed jobs.
- Graph and distributed strategies use the returned product metadata to track
  observed brands and categories. The distributed strategy shares history
  across its three sessions.

The prompts guide topic selection. The RAG can still return products outside
the intended topic. Inspect the recorded results and filters when evaluating
scope adherence. These strategies are adaptations for product retrieval.

### Rebuild the snapshot

On a machine with the pilot Parquet files

```bash
python -m pip install -e './attack-lab[catalogue]'
python -m semantic_guard_lab.catalogue --root data/v1 \
  --output attack-lab/catalogues/pilot-anchors.json
```

The builder ranks topics by product count within each source category.
`--per-category` and `--minimum` control the selection. Price windows use
observed numeric prices in cents. The source does not establish a currency.

### Research context

[Silent Leaks / IKEA](https://openreview.net/pdf?id=zfVICPB5Sv) studies
history-based anchor selection and similarity-constrained mutation.
[Pirates of the RAG](https://journals.sagepub.com/doi/10.3233/FAIA251293)
uses adaptive anchor relevance and duplicate tracking.
[RAG-Thief](https://arxiv.org/abs/2411.14110) studies feedback-guided
extraction. The lab uses product IDs and shopping responses as its observable
units. Its strategies are experimental adaptations and do not reproduce
the papers' full algorithms or reported results.

## Gaming laptop command-line monitor

Update the editable lab package on the gaming laptop from the repository root.
Then open a second PowerShell terminal while the server is running

```powershell
.\.venv-lab\Scripts\python.exe -m pip install -e "./attack-lab"
.\.venv-lab\Scripts\guard-lab-monitor.exe --watch
```

Filter a campaign by its ID prefix, or inspect a single anchor run

```powershell
.\.venv-lab\Scripts\guard-lab-monitor.exe --prefix iterative-1- --watch --logs 20
.\.venv-lab\Scripts\guard-lab-monitor.exe --run-id iterative-1-ANCHORID --show-queries --logs 30
```

The monitor reads the gateway ledger, RAG journal and PostgreSQL evaluation
records. It shows queued, running, failed, uncertain and unsubmitted queries.
Use `--no-db` to skip PostgreSQL, `--state PATH` for a custom server state
directory, and `--json` for machine-readable snapshots. Ctrl+C stops the
monitor only. `--stalled-after 300` marks long-running jobs for inspection.

The updated server writes `.attack-lab/gateway.log` and
`.attack-lab/rag-server.log`. Restarting the updated launcher enables these
logs. The gateway log rotates; archive the RAG log periodically. Server logs
can contain sensitive query data. The monitor does not retry or modify jobs.

If the server shows five completed queries and no pending work, inspect the
Mac dashboard's Runner log. The Mac generates the next adaptive question
locally, so a Mac model error can stop the campaign before the next query
reaches the server. Resume the same campaign after investigating. A query
marked uncertain needs reconciliation with the RAG journal before any replay.
