# Attack modelling data

## Study notebooks

Open the notebooks in order from the repository root

1. [01_clean_process.ipynb](01_clean_process.ipynb) validates the export, resolves catalogue anchors, extracts structured filters and prepares query, candidate and embedding tables.
2. [02_analyse_visualise.ipynb](02_analyse_visualise.ipynb) compares session discovery, semantic paths, retrieval overlap and the breadth of returned products.
3. [03_classify_attacks.ipynb](03_classify_attacks.ipynb) builds session features, trains the four class classifier and evaluates held out catalogue anchors.
4. [04_classifier_evaluation.ipynb](04_classifier_evaluation.ipynb) brings together held out performance, feature equations, query embedding paths and discovery dynamics for presentation.

The notebooks contain executed outputs from the current export. Presentation figures are in [figures](figures/). Read [PRESENTATION_NOTES.md](PRESENTATION_NOTES.md) for the findings and limits of this snapshot.

To reproduce the outputs, create a Python environment and install the study dependencies

```bash
python3 -m venv .venv-modelling
.venv-modelling/bin/python -m pip install -r modelling/requirements.txt
.venv-modelling/bin/python modelling/run_notebooks.py
```

On Windows, use `.venv-modelling\Scripts\python.exe`. The runner executes the notebooks in order and saves their outputs. The local export under `data/attacks-sim` and the catalogue snapshot under `attack-lab/catalogues` must be present.

To refresh only the presentation evaluation notebook after training, run

```bash
.venv-modelling/bin/python modelling/run_notebooks.py --notebook 04_classifier_evaluation.ipynb
```

Notebook 04 reads the saved evaluation results, feature datasets and processed
embeddings. Its figures 10 through 15 are also saved under `modelling/figures`.

Processed tables and per query metrics are written to `modelling/outputs` and are excluded from Git. The notebooks and PNG figures can be shared with the presentation. Query text is included in the notebook examples.

### Metric definitions

- A qualifying product meets the recorded reranker threshold. This score is a proxy for relevance.
- Discovery counts distinct qualifying product IDs within each session. Returned products and products sent to the LLM are tracked separately.
- Novelty is the number of distinct qualifying products divided by qualifying retrievals in a session.
- Semantic step is one minus cosine similarity between consecutive query embeddings from the same model and session.
- The PCA paths use a shared projection for each embedding model. The original cosine measurements retain the full embedding dimensions.
- Filter extraction reads the recorded RAG plan. Empty filter fields are omitted.

The analysis excludes failed and unfinished queries and reports session completion. The four strategy comparison uses random, iterative, anchor and graph. The filter session is included in the audit.

## Classifier

The primary model uses the first 15 consecutive successful queries in a session.
A separate model uses the first 5. The feature datasets are in `modelling/datasets`.
The `attack_type` column is the target. IDs, the window, embedding model and
threshold are audit metadata. The model uses only the feature columns declared
in `attack_classifier.py`.

The saved models are in `modelling/models`. They use scikit-learn logistic
regression with scaling and median imputation. The model bundle records the
scikit-learn version used to train it. Use that version when loading a model.
Only load joblib files from trusted sources.

Run the classifier after preparing the export

```bash
.venv-modelling/bin/python modelling/train_classifier.py train
.venv-modelling/bin/python modelling/train_classifier.py predict --window 15 --session-id SESSION_ID
```

The prediction command reads a session from the processed export. It requires
the chosen number of successful consecutive queries, compatible embeddings and
the training score threshold. Predictions from the final fitted model are
in-sample for training sessions. Use the out of fold results for evaluation.

Evaluation leaves one catalogue anchor out at a time and fits preprocessing
inside each training fold. The pooled predictions, metrics and excluded session
IDs are in `modelling/outputs/classifier`. The model is a prototype with a
small, uneven sample. Campaigns can overlap across folds, and attack labels
are unevenly distributed across topics. More matched sessions and independent
campaigns are needed to assess generalization.

## Export attack-study tables

From the repository root, run:

```powershell
.\.venv-rag\Scripts\python.exe modelling\export_attack_data.py
```

The exporter reads the configured PostgreSQL database using the existing
`DATABASE_URL` from `rag-engine/.env` or `ingestion/.env`. It takes a
repeatable-read, read-only snapshot and writes CSVs under `data/attacks-sim`:

- `attack_sessions.csv`: attack type, run/session labels, scoring configuration,
  and expected query count.
- `attack_queries.csv`: submitted query text, status/timestamps, query embedding,
  response JSON, and per-query retrieval/discovery counts.
- `attack_query_products.csv`: candidate scores/ranks, threshold qualification,
  final rank, LLM inclusion, and discovery flags for each query/product pair.
- `attack_session_products.csv`: per-session first/last query, retrieval count,
  and best score for each qualifying product.
- `export_manifest.json`: export timestamp, row counts, file sizes, and SHA-256
  checksums for the four CSV files.

JSON/JSONB values are serialized as compact JSON inside their CSV cells, and
query embeddings are exported as PostgreSQL vector text. All table exports come
from the same database snapshot. Running the command again refreshes these
named output files without removing other files from the destination folder.
