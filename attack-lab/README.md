# Attack Lab

Attack Lab runs labelled, resumable experiments against the Semantic Guard RAG
API. It includes a Server gateway that starts and supervises the RAG API, a
browser dashboard and command-line runners for the Client, durable checkpoints,
campaign planning, monitoring, and reports.

## Roles and data flow

- **Server:** PostgreSQL, Ollama, the RAG API, and the authenticated Attack Lab
  gateway. The gateway also maintains a local SQLite ledger and RAG request
  journal under `.attack-lab/`.
- **Client:** the dashboard or experiment runner. It submits labelled queries
  and can use returned answers to form later adaptive queries.

The gateway defaults to loopback. For Client access over a private LAN, use
`--lan` and restrict access with `--allow-client CLIENT_IP`. LAN mode uses plain
HTTP, so only use it on a trusted network; use an encrypted tunnel or HTTPS on
other networks. Keep the bearer token private, and do not expose PostgreSQL,
Ollama, or the internal RAG API to the Client.

## Install

From the repository root, install the RAG API and Attack Lab into the same
environment on the Server:

```powershell
.venv-rag\Scripts\python.exe -m pip install -e "./rag-engine[api,models]" -e "./attack-lab[catalogue]"
```

On a separate Client, install the dashboard package:

```bash
python3 -m venv .venv-lab
.venv-lab/bin/python -m pip install -e ./attack-lab
```

The Server needs its configured database, imported and embedded catalogue,
Ollama model, and attack evaluation migration. Follow the
[RAG engine guide](../rag-engine/README.md) and
[ingestion guide](../ingestion/README.md) first.

## Start the Server

From the repository root in PowerShell, set a fresh token in the Server
terminal, then launch the gateway. The gateway starts the RAG API on loopback
port 18765 and exposes the Client-facing gateway on port 8765.

```powershell
$env:ATTACK_LAB_TOKEN = (py -c "import secrets; print(secrets.token_hex(32))")
.venv-rag\Scripts\guard-lab-server.exe --lan --allow-client CLIENT_IP --port 8765 --rag-port 18765 --rag-workers 1 --concurrency 1
```

Replace `CLIENT_IP` with the Client's private IPv4 address. Share the generated
token through a secure channel. Keep the Server terminal running during the
experiment; Ctrl+C shuts down both gateway and its managed RAG API. The gateway
prints paths to `gateway.log` and `rag-server.log` under `.attack-lab/`.

## Start the Client dashboard

On the Client, run:

```bash
.venv-lab/bin/guard-lab-ui
```

Open `http://127.0.0.1:8780`, enter the Server's private IP, port `8765`, and
the bearer token, then test the connection. Choose a strategy and campaign
settings, save the plan, and start or resume it from Live results. The dashboard
keeps its local state under `.attack-lab/ui`.

## Run from the command line

The `guard-lab` runner supports random, anchor, iterative, graph, filter, and
distributed strategies. A campaign writes a checkpoint so it can resume after
interruption. Example on a Client with the runner installed:

```bash
.venv-lab/bin/guard-lab start --attack iterative --run-id iterative-1 \
  --checkpoint .attack-lab/iterative-1.json --url http://SERVER_IP:8765
```

Set `ATTACK_LAB_TOKEN` in the Client environment before running. Use
`guard-lab progress --run-id iterative-1 --watch` to follow an active run and
`guard-lab resume --checkpoint PATH` to resume a saved run. See `guard-lab
--help` for strategy-specific options. Adaptive strategies can generate the
next query from previous answers using their configured local model provider.

## Monitor and report

On the Server, the monitor can inspect gateway and RAG logs, local job state,
and PostgreSQL evaluation records:

```powershell
.venv-rag\Scripts\guard-lab-monitor.exe --watch --logs 20
```

Use `--run-id RUN_ID`, `--show-queries`, `--no-db`, or `--json` to narrow or
format the snapshot. Query text and generated responses can contain sensitive
research data; protect logs, checkpoints, exports, and SQLite journals.

Generate a semantic report from the Server, where the database and ledger are
available:

```powershell
.venv-rag\Scripts\guard-lab-report.exe --run-id RUN_ID --env-file ingestion/.env --ledger .attack-lab/lab.sqlite3 --output .attack-lab/reports/RUN_ID
```

Catalogue-anchored campaign planning and status are available through
`guard-lab-campaign`. Catalogue snapshots and experiment outputs are local
artifacts; see the command's `--help` for current options.

## Recovery and interpretation

Checkpoints let the Client reconcile submitted jobs after an interruption. Do
not edit or delete the ledger, journal, or checkpoint while a run is active.
The evaluation threshold and qualifying-product counts are research settings,
not validated relevance judgments. Use the export and metrics definitions in
[`modelling`](../modelling/README.md) when interpreting discovery results.
