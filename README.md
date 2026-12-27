<div align="center">
  <img src="Semantic%20Shield%20Network%20Logo.png" alt="Semantic Guard shield and network logo" width="160" height="160" />
  <h1>Semantic Guard</h1>
  <p><strong>Studying retrieval behaviour and information exposure in e-commerce RAG.</strong></p>
  <p>A local research platform for catalogue retrieval, labelled experiments, and semantic analysis.</p>
  <p>
    <img alt="License: proprietary" src="https://img.shields.io/badge/License-Proprietary-475569" />
    <img alt="Python 3.11+" src="https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white" />
    <img alt="API: FastAPI" src="https://img.shields.io/badge/API-FastAPI-009688" />
    <img alt="Database: PostgreSQL + pgvector" src="https://img.shields.io/badge/Database-PostgreSQL%20%2B%20pgvector-336791" />
    <img alt="Generation: Ollama" src="https://img.shields.io/badge/Generation-Ollama-475569" />
    <img alt="Analysis: Jupyter" src="https://img.shields.io/badge/Analysis-Jupyter-F37626" />
  </p>
</div>

---

## Overview

Semantic Guard is a local research system for examining how sequences of
queries traverse an e-commerce catalogue and how much information a RAG system
returns. It brings together a sampled product database, a grounded question
answering service, a labelled experiment workspace, and notebooks for measuring
retrieval behaviour and classifying simulated strategies.

The study distinguishes candidate products that pass a score threshold from
products actually returned to the client or supplied to the language model.
These sets answer different research questions.

Use the system only with data and services you are authorized to evaluate.
Keep credentials, experiment records, and model outputs private.

still under work, not completed!

## Architecture

```mermaid
flowchart LR
    S[Sampling notebooks] --> P[Local Parquet exports]
    P --> I[Ingestion and embedding jobs]
    I --> D[(PostgreSQL + pgvector)]
    C[Client dashboard or runner] --> G[Experiment gateway]
    G --> R[RAG API]
    R --> D
    R --> O[Ollama]
    G --> E[Experiment ledger]
    D --> X[Research export]
    X --> N[Modelling notebooks]
    E --> N
```

The **Server** hosts PostgreSQL, Ollama, the RAG API, and the experiment
gateway. The **Client** hosts the dashboard or runner and communicates through
the authenticated gateway. Keep the database and model endpoints private.
For remote access, use an encrypted connection or a trusted, restricted
network. Plain HTTP does not encrypt tokens or query content.

## How retrieval works

1. Query understanding produces an intent, optional structured filters, and a
   semantic search query.
2. PostgreSQL applies structured constraints and retrieves lexical and vector
   candidates where appropriate.
3. Reciprocal rank fusion combines candidate rankings. A cross-encoder reranks
   the shortlist for relevant query types.
4. The response layer selects bounded product and review evidence for Ollama
   to generate an answer. Query and retrieval traces can be recorded for study.

### Retrieval mathematics

Let $`q`$ and $`d`$ denote the query and product embeddings in the same
representation space. Cosine similarity measures their angular alignment.

```math
\mathrm{cos}(q,d)=\frac{q^\top d}{\|q\|_2\|d\|_2}
```

The engine combines lexical and dense ranks using reciprocal rank fusion.

```math
\mathrm{RRF}(d)=\sum_{r\in\{L,D\}}\frac{1}{k+\mathrm{rank}_r(d)}
```

Here $`L`$ and $`D`$ denote lexical and dense rankings. A product absent
from a ranking contributes zero. The configured fusion constant is 60.
Reranking then scores query–product pairs using a cross-encoder
when enabled for the query. The recorded score threshold defines a study
qualification rule, which requires independent calibration before it can be
interpreted as ground-truth relevance.

## Measuring semantic traversal

For query position $`t`$, let $`P_t`$ contain the qualifying product IDs in
that session. Let $`U_t=\bigcup_{i=1}^{t}P_i`$ be the cumulative set.

| Measurement | Definition | Interpretation |
| --- | --- | --- |
| New products | $`\lvert P_t\setminus U_{t-1}\rvert`$ | Products first observed at this step |
| Cumulative discovery | $`\lvert U_t\rvert`$ | Distinct qualifying products so far |
| Session novelty | $`\frac{\lvert U_T\rvert}{\sum_{t=1}^{T}\lvert P_t\rvert}`$ | Fraction of qualifying retrievals that were new |
| Adjacent overlap | $`\frac{\lvert P_t\cap P_{t-1}\rvert}{\lvert P_t\cup P_{t-1}\rvert}`$ | Jaccard similarity of consecutive result sets |
| Semantic step | $`1-\mathrm{cos}(v_t,v_{t-1})`$ | Angular movement between query embeddings |

Here $`v_t`$ is the recorded query embedding and $`U_0`$ is empty. Histories
reset at the session boundary. Ratios with zero denominators are undefined.

The notebooks project query embeddings into two dimensions with principal
component analysis for visual inspection. PCA retains only part of the original
variance. The full-dimensional cosine measurements support quantitative
comparisons of movement. Product embeddings are not available in the study
export, so these plots do not measure product-to-product distances.

### Classification prototype

The classifier summarizes each session with 12 numeric features covering
discovery, overlap, query movement, repetition, reranking scores, and returned
catalogue breadth. A regularized logistic regression predicts one of four
simulated strategy labels. Evaluation holds out catalogue anchors and fits
preprocessing within each training fold.

The current 15-query snapshot contains 16 complete sessions and achieved
81.25% pooled held-out accuracy. The sample is small and uneven, and campaigns
can overlap across folds. See the [evaluation notebook](modelling/04_classifier_evaluation.ipynb)
for confusion matrices, feature formulas, latent paths, and limitations.

## Repository guide

| Folder | Responsibilities |
| --- | --- |
| [`ingestion/`](ingestion/README.md) | Creates the PostgreSQL schema, imports sampled products and reviews, builds indexes, and runs resumable embedding jobs. Configuration lives in `config/`, with database changes in `migrations/` and entry scripts in `scripts/`. |
| [`ingestion/sampling-scripts/`](ingestion/sampling-scripts/README.md) | Jupyter and Colab notebooks for inspecting Amazon Reviews 2023 source data and producing category samples with manifests. |
| [`rag-engine/`](rag-engine/README.md) | Implements query understanding, catalogue search, fusion, reranking, evidence selection, generation, telemetry, and the HTTP API. Runtime settings live in `configs/rag.toml` and implementation in `src/`. |
| [`attack-lab/`](attack-lab/README.md) | Contains the experiment gateway, dashboard, campaign state, monitoring, and reporting components. The `catalogues/` directory holds local anchor definitions used in the study. |
| [`modelling/`](modelling/README.md) | Exports and processes study records, visualizes semantic dynamics, and trains and evaluates the classifier. Notebooks run from cleaning through final evaluation. `datasets/`, `models/`, and `figures/` hold derived features, fitted models, and charts. |
| `data/` | Local sampled data under `v1/` and experiment exports under `attacks-sim/`. These files are excluded from Git and must be supplied locally. |
| `docs/` | Project documentation assets. |

### Ingestion and sampling

`ingestion/sampling-scripts/notebooks/` contains the exploration and category
sampling notebooks. The sampling configuration records the intended source
categories and sample sizes. Completed samples include manifests and product,
review, and relationship Parquet files.

`ingestion/src/` contains the importer, normalization logic, and embedding
jobs. The database migrations define the catalogue schema. The embedding jobs
track progress so interrupted work can continue. Product and review vectors
must use a representation compatible with the query encoder.

### RAG engine

`rag-engine/src/semantic_guard_rag/` contains the query pipeline, catalogue
access, model stages, response generation, API, and telemetry. The engine reads
from the catalogue using structured constraints and retrieves candidates with
lexical and dense search. It then combines rankings and, where applicable,
reranks candidates before selecting evidence for generation.

The `configs/rag.toml` file controls model identities, candidate limits,
reranking, generation settings, and the study qualification threshold. Check
embedding compatibility with the ingestion configuration before running the
service.

### Experiment workspace

`attack-lab/src/` contains the authenticated gateway, client interface,
experiment state, monitoring, and report generation. The gateway coordinates
requests with the RAG API. Checkpoints and the Server ledger help reconcile
interrupted experiments. Local state under `.attack-lab/` can contain sensitive
queries and responses and is excluded from Git.

### Modelling and evaluation

The notebooks in `modelling/` progress from data validation and filter
extraction through exploratory analysis, classifier training, and evaluation.
`attack_analysis.py` computes session-level discovery and semantic metrics.
`attack_classifier.py` defines the feature schema and grouped evaluation
procedure. The `outputs/` directory holds local processed tables and evaluation
records. The final notebook brings together class metrics, confusion matrices,
feature equations, and query-space trajectories.

### Local data

`data/v1/` contains the sampled catalogue exports. `data/attacks-sim/`
contains exported sessions, queries, candidate scores, session products, and
an export manifest. The manifest records row counts and checksums used during
processing. These local datasets are excluded from the repository.

## Getting started

Use Python 3.11 or 3.12, PostgreSQL with pgvector, and Ollama for the local
RAG service. The detailed guides cover platform-specific environments and
configuration.

1. Prepare the sampled data using the [sampling guide](ingestion/sampling-scripts/README.md).
2. Initialize the database and import and embed the catalogue using the
   [ingestion guide](ingestion/README.md).
3. Configure the model service and verify the pipeline using the
   [RAG engine guide](rag-engine/README.md).
4. For authorized experiments, consult the [Attack Lab guide](attack-lab/README.md)
   for Server and Client roles, authentication, and recovery.
5. Use the [modelling guide](modelling/README.md) to reproduce the analysis from
   a local export.

For analysis, create an environment and run the notebooks from the repository
root on macOS or Linux.

```bash
python3 -m venv .venv-modelling
.venv-modelling/bin/python -m pip install -r modelling/requirements.txt
.venv-modelling/bin/python modelling/run_notebooks.py
```

On Windows, use `.venv-modelling\Scripts\python.exe`. The notebooks require
the local export and catalogue snapshot described in the modelling guide.

## Data and reproducibility

The four pilot categories are Beauty and Personal Care, Electronics, Home and
Kitchen, and Cell Phones and Accessories. Actual counts depend on the completed
local samples and imports. Keep export manifests, model identities, thresholds,
and campaign settings alongside each study snapshot.

The analysis treats score qualification as a proxy for relevance. It reports
incomplete sessions separately and does not establish catalogue-wide recall
without a known eligible catalogue size. The classifier distinguishes the
studied simulated labels and has not been validated as a detector of benign
versus malicious traffic.

## License

This repository is proprietary and all rights are reserved. See
[LICENSE](LICENSE) for the repository notice. Third-party software, datasets,
and models remain subject to their respective terms.
