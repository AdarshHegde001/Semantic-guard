# Attack modelling

This folder exports and analyses completed Attack Lab sessions. It contains
the reproducible study notebooks, feature preparation, visual analysis,
classifier prototype, and a PostgreSQL-to-CSV exporter. Exported attack data,
processed tables, and trained model artifacts are local research data and are
not committed by default.

## Export the experiment data

From the repository root, run the exporter in an environment with the project
dependencies installed and a valid `DATABASE_URL` in `rag-engine/.env`,
`ingestion/.env`, or the process environment:

```powershell
.venv-rag\Scripts\python.exe modelling\export_attack_data.py
```

The exporter reads a repeatable-read, read-only database snapshot and writes
CSV files to `data/attacks-sim`:

- `attack_sessions.csv`: attack type, run/session labels, scoring settings, and
  expected query count.
- `attack_queries.csv`: submitted query, status and timestamps, embedding,
  response JSON, and per-query retrieval/discovery counts.
- `attack_query_products.csv`: per-query candidate scores, ranks, qualification,
  LLM inclusion, and discovery flags.
- `attack_session_products.csv`: per-session first/last query, retrieval count,
  and best score for each qualifying product.
- `export_manifest.json`: export time, row counts, byte sizes, and checksums.

JSON values remain compact JSON strings inside CSV cells; query embeddings are
exported as PostgreSQL vector text. Running the exporter refreshes these named
files and leaves other files in the destination folder untouched.

## Study notebooks

Run the notebooks from the repository root in this order:

1. `01_clean_process.ipynb` validates exports, resolves catalogue anchors,
   extracts structured filters, and prepares query, candidate, and embedding
   tables.
2. `02_analyse_visualise.ipynb` examines session discovery, query embedding
   paths, retrieval overlap, and product discovery dynamics.
3. `03_classify_attacks.ipynb` builds session features and trains/evaluates the
   attack-type classifier.
4. `04_classifier_evaluation.ipynb` collects held-out classifier results,
   feature definitions, embedding paths, and discovery analysis.

Create an environment and install the modelling dependencies:

```powershell
py -3.11 -m venv .venv-modelling
.venv-modelling\Scripts\python.exe -m pip install -r modelling\requirements.txt
.venv-modelling\Scripts\python.exe modelling\run_notebooks.py
```

The runner executes notebooks in order and saves their outputs. The local CSV
export under `data/attacks-sim` and catalogue snapshot under
`attack-lab/catalogues` must be available. To run one notebook, pass for example
`--notebook 04_classifier_evaluation.ipynb` to `run_notebooks.py`.

## Metrics and interpretation

- A qualifying product passes the recorded reranker-score threshold. This is a
  proxy for relevance and needs calibration against judged examples.
- New and repeated products are counted among qualifying products. Cumulative
  unique discovery counts distinct qualifying product IDs as session queries
  progress.
- Novelty is distinct qualifying products divided by qualifying retrievals.
- Semantic step is one minus cosine similarity between consecutive query
  embeddings from the same model and session.
- PCA projections provide a shared low-dimensional view of query embeddings;
  use them to inspect broad trajectory and grouping patterns. Distances and
  directions in a 2D projection are approximate, not the original embedding
  similarities.
- The four-strategy comparison uses random, iterative, anchor, and graph
  sessions. The filter session is included in the filter audit. Failed and
  unfinished queries are excluded from completed-session comparisons.

## Classifier prototype

The primary model uses the first 15 consecutive successful queries in a
session; a separate model uses the first 5. The target is `attack_type`, and
feature datasets are written under `modelling/datasets`. The saved model is a
scikit-learn logistic-regression pipeline with scaling and median imputation.
Use the recorded scikit-learn version when loading it, and only load trusted
joblib files.

```powershell
.venv-modelling\Scripts\python.exe modelling\train_classifier.py train
.venv-modelling\Scripts\python.exe modelling\train_classifier.py predict --window 15 --session-id SESSION_ID
```

Evaluation leaves one catalogue anchor out at a time and fits preprocessing
inside each training fold. The current prototype uses a small, uneven sample;
sessions can share campaigns and attack labels can cluster by topic. Treat
these results as exploratory until evaluated on more independent campaigns.

## Outputs

Processed tables, classifier output, and notebooks' generated data are written
under `modelling/outputs` and ignored by Git. Figures used by the analysis live
under `modelling/figures`. Keep CSV exports and query text access-controlled:
they include experiment prompts, responses, and retrieval results.
